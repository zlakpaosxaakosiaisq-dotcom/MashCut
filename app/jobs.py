from __future__ import annotations

import logging
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from . import downloader, remix
from .utils import CancelledError, dumps, loads, new_id, now_iso, remove_tree, safe_unlink

LOG = logging.getLogger("mashcut")


class JobManager:
    def __init__(self, ctx):
        self.ctx = ctx
        self.executor = ThreadPoolExecutor(max_workers=ctx.workers, thread_name_prefix="mashcut-job")
        self.lock = threading.RLock()
        self.cancel_events: dict[str, threading.Event] = {}
        self.procs: dict[str, subprocess.Popen] = {}
        self._closed = False

    # ---------- lifecycle ----------
    def recover(self) -> None:
        db = self.ctx.db
        running = db.query("SELECT * FROM jobs WHERE status='running'")
        for job in running:
            payload = loads(job.get("payload"), {})
            message = "应用上次退出时任务被中断，请重试。"
            db.execute(
                "UPDATE jobs SET status='failed', error=?, stage='已中断', finished_at=?, updated_at=? WHERE id=?",
                (message, now_iso(), now_iso(), job["id"]),
            )
            if job["kind"] == "import_url" and payload.get("source_id"):
                db.execute(
                    "UPDATE sources SET status='failed', error=? WHERE id=? AND status='importing'",
                    (message, payload["source_id"]),
                )
            elif job["kind"] == "render" and payload.get("variant_id"):
                db.execute(
                    "UPDATE variants SET status='failed', error=?, finished_at=? "
                    "WHERE id=? AND status IN ('queued','running')",
                    (message, now_iso(), payload["variant_id"]),
                )
        # Remove stale scratch files from a previous process.
        try:
            for child in self.ctx.paths.tmp.iterdir():
                if child.is_dir():
                    remove_tree(child)
                else:
                    safe_unlink(child)
        except OSError:
            pass
        for job in db.query("SELECT id FROM jobs WHERE status='queued' ORDER BY created_at ASC"):
            self._schedule(job["id"])

    def shutdown(self) -> None:
        self._closed = True
        with self.lock:
            for event in self.cancel_events.values():
                event.set()
            for proc in list(self.procs.values()):
                if proc.poll() is None:
                    try:
                        proc.terminate()
                    except OSError:
                        pass
        self.executor.shutdown(wait=False, cancel_futures=True)

    # ---------- submission ----------
    def submit(self, kind: str, payload: dict[str, Any]) -> str:
        job_id = new_id("job")
        now = now_iso()
        self.ctx.db.execute(
            "INSERT INTO jobs(id, kind, status, progress, stage, payload, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (job_id, kind, "queued", 0.0, "排队中", dumps(payload), now, now),
        )
        self._schedule(job_id)
        return job_id

    def _schedule(self, job_id: str) -> None:
        if self._closed:
            return
        try:
            self.executor.submit(self._execute, job_id)
        except RuntimeError:
            pass

    # ---------- execution ----------
    def _execute(self, job_id: str) -> None:
        job = self.ctx.db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
        if not job or job["status"] != "queued":
            return
        payload = loads(job.get("payload"), {})
        event = threading.Event()
        with self.lock:
            self.cancel_events[job_id] = event
        self.ctx.db.execute(
            "UPDATE jobs SET status='running', started_at=?, updated_at=?, stage=? WHERE id=? AND status='queued'",
            (now_iso(), now_iso(), "正在启动", job_id),
        )
        job = self.ctx.db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
        if not job or job["status"] != "running":
            with self.lock:
                self.cancel_events.pop(job_id, None)
            return

        last_update = {"time": 0.0, "progress": -1.0, "stage": ""}

        def progress_cb(progress: float, stage: str) -> None:
            progress = max(0.0, min(1.0, float(progress)))
            now = time.time()
            if (
                abs(progress - last_update["progress"]) >= 0.008
                or stage != last_update["stage"]
                or now - last_update["time"] >= 1.2
            ):
                last_update.update(time=now, progress=progress, stage=stage)
                self.ctx.db.execute(
                    "UPDATE jobs SET progress=?, stage=?, updated_at=? WHERE id=?",
                    (progress, stage[:120], now_iso(), job_id),
                )

        def register_proc(proc: subprocess.Popen) -> None:
            with self.lock:
                self.procs[job_id] = proc

        try:
            if event.is_set():
                raise CancelledError()
            if job["kind"] == "import_url":
                result = downloader.download_source(
                    self.ctx,
                    payload.get("source_id", ""),
                    payload.get("url", ""),
                    progress_cb,
                    event,
                    register_proc,
                )
            elif job["kind"] == "render":
                result = remix.render_variant(
                    self.ctx,
                    payload.get("variant_id", ""),
                    progress_cb,
                    event,
                    register_proc,
                )
            else:
                raise RuntimeError(f"未知任务类型：{job['kind']}")
            if event.is_set():
                raise CancelledError()
            self.ctx.db.execute(
                "UPDATE jobs SET status='done', progress=1.0, stage='已完成', result=?, error=NULL, "
                "finished_at=?, updated_at=? WHERE id=?",
                (dumps(result), now_iso(), now_iso(), job_id),
            )
        except CancelledError:
            self.ctx.db.execute(
                "UPDATE jobs SET status='cancelled', stage='已取消', error=NULL, finished_at=?, updated_at=? WHERE id=?",
                (now_iso(), now_iso(), job_id),
            )
        except Exception as exc:
            message = getattr(exc, "message", str(exc)) or "任务执行失败"
            LOG.exception("Job %s (%s) failed", job_id, job["kind"])
            self.ctx.db.execute(
                "UPDATE jobs SET status='failed', stage='失败', error=?, finished_at=?, updated_at=? WHERE id=?",
                (message[:500], now_iso(), now_iso(), job_id),
            )
            # Handlers update their own records, this is a last-resort safety net.
            if job["kind"] == "import_url" and payload.get("source_id"):
                self.ctx.db.execute(
                    "UPDATE sources SET status='failed', error=? WHERE id=? AND status='importing'",
                    (message[:500], payload["source_id"]),
                )
            elif job["kind"] == "render" and payload.get("variant_id"):
                self.ctx.db.execute(
                    "UPDATE variants SET status='failed', error=?, finished_at=? "
                    "WHERE id=? AND status IN ('queued','running')",
                    (message[:500], now_iso(), payload["variant_id"]),
                )
        finally:
            with self.lock:
                self.cancel_events.pop(job_id, None)
                self.procs.pop(job_id, None)

    # ---------- cancellation ----------
    def cancel(self, job_id: str) -> bool:
        job = self.ctx.db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))
        if not job or job["status"] not in ("queued", "running"):
            return False
        payload = loads(job.get("payload"), {})
        if job["status"] == "queued":
            self.ctx.db.execute(
                "UPDATE jobs SET status='cancelled', stage='已取消', finished_at=?, updated_at=? WHERE id=? AND status='queued'",
                (now_iso(), now_iso(), job_id),
            )
            if job["kind"] == "import_url" and payload.get("source_id"):
                self.ctx.db.execute(
                    "UPDATE sources SET status='failed', error=? WHERE id=? AND status='importing'",
                    ("下载已取消，可点击重试。", payload["source_id"]),
                )
            elif job["kind"] == "render" and payload.get("variant_id"):
                self.ctx.db.execute(
                    "UPDATE variants SET status='cancelled', finished_at=? WHERE id=? AND status='queued'",
                    (now_iso(), payload["variant_id"]),
                )
            return True
        with self.lock:
            event = self.cancel_events.get(job_id)
            if event:
                event.set()
            proc = self.procs.get(job_id)
        self.ctx.db.execute(
            "UPDATE jobs SET stage='正在取消…', updated_at=? WHERE id=? AND status='running'",
            (now_iso(), job_id),
        )
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

            def force_kill() -> None:
                time.sleep(3.5)
                if proc.poll() is None:
                    try:
                        proc.kill()
                    except OSError:
                        pass

            threading.Thread(target=force_kill, daemon=True, name="mashcut-kill").start()
        return True

    def cancel_batch(self, batch_id: str) -> int:
        variants = self.ctx.db.query(
            "SELECT id FROM variants WHERE batch_id=? AND status IN ('queued','running')",
            (batch_id,),
        )
        if not variants:
            return 0
        wanted = {v["id"] for v in variants}
        cancelled = 0
        for job in self.ctx.db.query(
            "SELECT * FROM jobs WHERE kind='render' AND status IN ('queued','running') ORDER BY created_at ASC"
        ):
            payload = loads(job.get("payload"), {})
            if payload.get("variant_id") in wanted:
                if self.cancel(job["id"]):
                    cancelled += 1
        # Safety net for variants whose job row is missing.
        for variant_id in wanted:
            self.ctx.db.execute(
                "UPDATE variants SET status='cancelled', finished_at=? WHERE id=? AND status='queued'",
                (now_iso(), variant_id),
            )
        return cancelled

    def active_jobs_for(self, kind: str) -> list[dict[str, Any]]:
        return self.ctx.db.query(
            "SELECT * FROM jobs WHERE kind=? AND status IN ('queued','running') ORDER BY created_at ASC",
            (kind,),
        )
