from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import exporter, service  # noqa: E402
from app.server import make_server  # noqa: E402
from app.service import create_context  # noqa: E402
from app.utils import UserFacingError, dumps, loads, new_id, now_iso  # noqa: E402


def local_stamp(iso_value: str) -> str:
    moment = datetime.fromisoformat(iso_value).astimezone()
    return moment.strftime("%Y%m%d_%H%M%S")


def shifted_stamp(iso_value: str, seconds: int) -> str:
    moment = datetime.fromisoformat(iso_value).astimezone() + timedelta(seconds=seconds)
    return moment.strftime("%Y%m%d_%H%M%S")


class ExportNamingTests(unittest.TestCase):
    """Covers the user-facing rule: 款号文件夹 / tiktok账户_时间戳.mp4."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="mashcut_export_", ignore_cleanup_errors=True)
        cls.root = Path(cls.tmp.name)
        cls.ctx = create_context(ROOT, str(cls.root / "data"), workers=1)
        cls.server = make_server(cls.ctx, "127.0.0.1", 0)
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}"
        cls.thread = threading.Thread(
            target=cls.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True
        )
        cls.thread.start()
        cls.account = service.add_account(cls.ctx, "demo_creator")
        cls.category = service.create_category(cls.ctx, "FB601")

    @classmethod
    def tearDownClass(cls):
        try:
            cls.server.shutdown()
            cls.server.server_close()
            cls.thread.join(timeout=5)
            cls.ctx.jobs.shutdown()
        finally:
            cls.tmp.cleanup()

    def setUp(self):
        self.ctx.db.execute("DELETE FROM settings WHERE key = 'export_dir'")

    # ---------- helpers ----------
    def request(self, method: str, path: str, body=None, *, account: bool = True):
        headers = {"X-MC-Token": self.server.token}
        if account:
            headers["X-MC-Account"] = service.current_scope_id(self.ctx) or ""
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                return response.status, dict(response.headers.items()), response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers.items()), exc.read()

    def api(self, method: str, path: str, body=None, **kwargs):
        status, headers, raw = self.request(method, path, body, **kwargs)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except ValueError:
            payload = {"raw": raw}
        return status, payload

    def make_batch(
        self,
        *,
        title: str = "Vlog 叙事",
        style: str | None = "FB601",
        finished_times: tuple[str, ...] = ("2026-12-26T03:41:08+00:00",),
        statuses: tuple[str, ...] | None = None,
        account_id: str | None = None,
        contents: tuple[bytes, ...] | None = None,
    ):
        account_id = account_id or self.account["id"]
        statuses = statuses or tuple("done" for _ in finished_times)
        batch_id = new_id("batch")
        created_at = "2026-12-26T03:41:00+00:00"
        settings = {
            "title": "",
            "category_ids": [self.category["id"]] if style is not None else [],
            "category_names": [style] if style is not None else [],
        }
        self.ctx.db.execute(
            "INSERT INTO batches(id, account_id, title, preset, target_duration, count, seed, settings_json, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (batch_id, account_id, title, "story", 10.0, len(finished_times), 1, dumps(settings), created_at),
        )
        variants = []
        out_dir = self.ctx.paths.outputs / batch_id
        out_dir.mkdir(parents=True, exist_ok=True)
        for index, finished_at in enumerate(finished_times):
            variant_id = new_id("var")
            status = statuses[index]
            relative = f"outputs/{batch_id}/{variant_id}.mp4"
            payload = (contents[index] if contents else f"video-bytes-{batch_id}-{index}".encode("utf-8"))
            video_path = self.ctx.paths.abs(relative)
            if status == "done":
                video_path.write_bytes(payload)
                video_path.with_suffix(".manifest.json").write_text(
                    json.dumps({"tool": "MashCut", "variant": variant_id}, ensure_ascii=False),
                    encoding="utf-8",
                )
            variant_title = f"{title} · {index + 1:02d}"
            self.ctx.db.execute(
                "INSERT INTO variants(id, batch_id, title, path, status, duration, width, height, fps, filesize, seed, "
                "plan_json, metrics_json, created_at, started_at, finished_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    variant_id,
                    batch_id,
                    variant_title,
                    relative if status == "done" else "",
                    status,
                    10.0 if status == "done" else 0.0,
                    1080 if status == "done" else None,
                    1920 if status == "done" else None,
                    30.0 if status == "done" else None,
                    len(payload) if status == "done" else 0,
                    index + 1,
                    dumps({"preset": "story", "preset_name": "Vlog 叙事"}),
                    "{}",
                    created_at,
                    created_at,
                    finished_at if status in ("done", "failed", "cancelled") else None,
                ),
            )
            variants.append({"id": variant_id, "title": variant_title, "path": video_path, "payload": payload})
        return {"id": batch_id, "variants": variants, "title": title}

    def set_export_dir(self, path: Path) -> str:
        status, payload = self.api("POST", "/api/settings/export-dir", {"path": str(path)})
        self.assertEqual(status, 200, payload)
        return payload["export_dir"]

    # ---------- naming ----------
    def test_names_follow_style_account_timestamp_rule(self):
        batch = self.make_batch(
            finished_times=(
                "2026-12-26T03:41:08+00:00",
                "2026-12-26T03:41:08+00:00",  # same second must not collide
                "2026-12-26T03:41:13+00:00",
            )
        )
        expected = [
            f"demo_creator_{local_stamp('2026-12-26T03:41:08+00:00')}.mp4",
            f"demo_creator_{shifted_stamp('2026-12-26T03:41:08+00:00', 1)}.mp4",
            f"demo_creator_{local_stamp('2026-12-26T03:41:13+00:00')}.mp4",
        ]
        state = service.build_state(self.ctx)
        self.assertEqual(state["app"]["export_dir"], "")
        public_batch = next(item for item in state["batches"] if item["id"] == batch["id"])
        self.assertEqual(public_batch["style_folder"], "FB601")
        self.assertEqual(public_batch["account_handle"], "demo_creator")
        public_variants = {
            item["id"]: item for item in state["variants"] if item["batch_id"] == batch["id"]
        }
        for variant, name in zip(batch["variants"], expected):
            public = public_variants[variant["id"]]
            self.assertEqual(public["output_name"], name)
            self.assertRegex(name, r"^demo_creator_\d{8}_\d{6}\.mp4$")
            self.assertEqual(public["report_name"], name[:-4] + "-剪辑报告.json")
        self.assertEqual(len(set(expected)), 3)

    def test_uncategorized_and_unsafe_style_names_are_safe_folders(self):
        plain = self.make_batch(title="无款号", style=None, finished_times=("2026-12-26T04:00:00+00:00",))
        batch_row = self.ctx.db.query_one("SELECT * FROM batches WHERE id=?", (plain["id"],))
        self.assertEqual(exporter.style_folder_for_batch(self.ctx, batch_row), "未分类")

        unsafe = self.make_batch(title="特殊字符", style='FB:601/测试*?"<>|', finished_times=("2026-12-26T04:00:01+00:00",))
        batch_row = self.ctx.db.query_one("SELECT * FROM batches WHERE id=?", (unsafe["id"],))
        folder = exporter.style_folder_for_batch(self.ctx, batch_row)
        self.assertTrue(folder)
        self.assertFalse(any(ch in folder for ch in '<>:"/\\|?*'))
        reserved = self.make_batch(title="保留名", style="CON", finished_times=("2026-12-26T04:00:02+00:00",))
        batch_row = self.ctx.db.query_one("SELECT * FROM batches WHERE id=?", (reserved["id"],))
        self.assertEqual(exporter.style_folder_for_batch(self.ctx, batch_row), "_CON")

    # ---------- downloads ----------
    def test_card_download_and_report_use_the_same_naming_rule(self):
        batch = self.make_batch(finished_times=("2026-12-26T03:41:08+00:00",))
        variant = batch["variants"][0]
        state = service.build_state(self.ctx)
        public = next(item for item in state["variants"] if item["id"] == variant["id"])

        status, headers, body = self.request("GET", f"/api/variants/{variant['id']}/video?download=1")
        self.assertEqual(status, 200)
        self.assertEqual(body, variant["payload"])
        disposition = headers.get("Content-Disposition", "")
        self.assertIn("attachment", disposition)
        self.assertIn(urllib.parse.quote(public["output_name"]), disposition)
        self.assertNotIn("Vlog", disposition)

        status, headers, body = self.request("GET", f"/api/variants/{variant['id']}/manifest")
        self.assertEqual(status, 200)
        self.assertIn(urllib.parse.quote(public["report_name"]), headers.get("Content-Disposition", ""))
        self.assertEqual(json.loads(body.decode("utf-8"))["tool"], "MashCut")

    # ---------- export directory setting ----------
    def test_export_directory_setting_is_validated_and_persisted(self):
        target = self.root / "导出 目录" / "nested"
        normalized = self.set_export_dir(target)
        self.assertEqual(Path(normalized), target.resolve())
        self.assertTrue(target.is_dir())
        state = service.build_state(self.ctx)
        self.assertEqual(state["app"]["export_dir"], normalized)

        for bad in ("", "   ", "relative\\exports", "exports"):
            with self.assertRaises(UserFacingError) as caught:
                service.set_export_dir(self.ctx, bad)
            self.assertIn("磁盘路径", caught.exception.message)
        status, payload = self.api("POST", "/api/settings/export-dir", {"path": "relative/path"})
        self.assertEqual(status, 400)
        self.assertIn("磁盘路径", payload["error"])

        file_path = self.root / "not-a-folder.txt"
        file_path.write_text("x", encoding="utf-8")
        status, payload = self.api("POST", "/api/settings/export-dir", {"path": str(file_path)})
        self.assertEqual(status, 400)
        self.assertIn("文件", payload["error"])

    # ---------- export ----------
    def test_export_writes_named_copies_to_style_folder(self):
        batch = self.make_batch(
            finished_times=(
                "2026-12-26T03:41:08+00:00",
                "2026-12-26T03:41:08+00:00",
                "2026-12-26T03:41:13+00:00",
            ),
            contents=(b"A" * 5000, b"B" * 6000, b"C" * 7000),
        )
        export_root = self.root / "export-main"
        self.set_export_dir(export_root)

        status, payload = self.api("POST", f"/api/batches/{batch['id']}/export", {})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["count"], 3)
        self.assertEqual(payload["not_ready"], 0)
        self.assertEqual(payload["style_folder"], "FB601")
        self.assertEqual(Path(payload["directory"]), export_root / "FB601")

        names = []
        for item, variant in zip(payload["files"], batch["variants"]):
            self.assertEqual(item["variant_id"], variant["id"])
            self.assertRegex(item["filename"], r"^demo_creator_\d{8}_\d{6}\.mp4$")
            self.assertEqual(item["relative_path"], f"FB601/{item['filename']}")
            exported = export_root / "FB601" / item["filename"]
            self.assertEqual(Path(item["path"]), exported)
            self.assertTrue(exported.is_file())
            self.assertEqual(exported.read_bytes(), variant["payload"], "export must equal the downloaded MP4")
            self.assertEqual(item["sha256"], exporter.sha256_file(exported))
            names.append(item["filename"])
        self.assertEqual(len(set(names)), 3)
        self.assertEqual(sorted(p.name for p in (export_root / "FB601").iterdir()), sorted(names))
        self.assertEqual(list((export_root / "FB601").glob("*.tmp")), [])

        state = service.build_state(self.ctx)
        for variant in batch["variants"]:
            public = next(item for item in state["variants"] if item["id"] == variant["id"])
            self.assertIsNotNone(public["export"])
            self.assertEqual(public["export"]["filename"], public["output_name"])
        # The card download keeps the same name as the exported copy.
        status, headers, _ = self.request("GET", f"/api/variants/{batch['variants'][0]['id']}/video?download=1")
        self.assertEqual(status, 200)
        self.assertIn(names[0], headers.get("Content-Disposition", ""))

    def test_reexport_is_idempotent_and_changing_directory_writes_new_copies(self):
        batch = self.make_batch(finished_times=("2026-12-26T05:00:00+00:00",))
        first_root = self.root / "export-a"
        self.set_export_dir(first_root)
        status, first = self.api("POST", f"/api/batches/{batch['id']}/export", {})
        self.assertEqual(status, 200, first)
        filename = first["files"][0]["filename"]

        status, second = self.api("POST", f"/api/batches/{batch['id']}/export", {})
        self.assertEqual(status, 200, second)
        self.assertEqual(second["files"][0]["filename"], filename)
        self.assertEqual(len(list((first_root / "FB601").glob("*.mp4"))), 1)

        second_root = self.root / "export-b"
        self.set_export_dir(second_root)
        status, third = self.api("POST", f"/api/batches/{batch['id']}/export", {})
        self.assertEqual(status, 200, third)
        self.assertEqual(third["files"][0]["filename"], filename)
        self.assertTrue((second_root / "FB601" / filename).is_file())
        self.assertTrue((first_root / "FB601" / filename).is_file(), "changing directory must not delete old exports")
        records = self.ctx.db.query("SELECT * FROM variant_exports WHERE variant_id=?", (batch["variants"][0]["id"],))
        self.assertEqual(len(records), 1)
        self.assertEqual(Path(records[0]["export_dir"]), second_root.resolve())

    def test_export_never_overwrites_an_unrelated_same_named_file(self):
        batch = self.make_batch(finished_times=("2026-12-26T06:00:00+00:00",))
        export_root = self.root / "export-collision"
        self.set_export_dir(export_root)
        target_dir = export_root / "FB601"
        target_dir.mkdir(parents=True, exist_ok=True)
        canonical = f"demo_creator_{local_stamp('2026-12-26T06:00:00+00:00')}.mp4"
        occupied = target_dir / canonical
        occupied.write_bytes(b"someone-elses-file")

        status, payload = self.api("POST", f"/api/batches/{batch['id']}/export", {})
        self.assertEqual(status, 200, payload)
        self.assertEqual(occupied.read_bytes(), b"someone-elses-file", "unrelated file must stay untouched")
        self.assertNotEqual(payload["files"][0]["filename"], canonical)
        self.assertRegex(payload["files"][0]["filename"], r"^demo_creator_\d{8}_\d{6}\.mp4$")
        self.assertEqual((target_dir / payload["files"][0]["filename"]).read_bytes(), batch["variants"][0]["payload"])
        # Download follows the name actually exported to disk.
        status, headers, _ = self.request("GET", f"/api/variants/{batch['variants'][0]['id']}/video?download=1")
        self.assertEqual(status, 200)
        self.assertIn(payload["files"][0]["filename"], headers.get("Content-Disposition", ""))

    def test_partial_batch_exports_only_finished_videos(self):
        batch = self.make_batch(
            finished_times=(
                "2026-12-26T07:00:00+00:00",
                "2026-12-26T07:00:00+00:00",
                "2026-12-26T07:00:05+00:00",
            ),
            statuses=("done", "failed", "done"),
        )
        export_root = self.root / "export-partial"
        self.set_export_dir(export_root)
        status, payload = self.api("POST", f"/api/batches/{batch['id']}/export", {})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["count"], 2)
        self.assertEqual(payload["not_ready"], 1)
        self.assertEqual({item["variant_id"] for item in payload["files"]}, {batch["variants"][0]["id"], batch["variants"][2]["id"]})
        self.assertEqual(len(list((export_root / "FB601").glob("*.mp4"))), 2)

    def test_batch_without_finished_video_cannot_be_exported(self):
        batch = self.make_batch(
            finished_times=("2026-12-26T07:30:00+00:00",),
            statuses=("running",),
        )
        export_root = self.root / "export-running"
        self.set_export_dir(export_root)
        status, payload = self.api("POST", f"/api/batches/{batch['id']}/export", {})
        self.assertEqual(status, 400)
        self.assertIn("还没有可导出", payload["error"])
        self.assertFalse(export_root.joinpath("FB601").exists())

    def test_export_requires_a_configured_directory(self):
        batch = self.make_batch(finished_times=("2026-12-26T08:00:00+00:00",))
        status, payload = self.api("POST", f"/api/batches/{batch['id']}/export", {})
        self.assertEqual(status, 400)
        self.assertIn("导出目录", payload["error"])

    def test_export_respects_account_isolation(self):
        other = service.add_account(self.ctx, "other_creator")
        try:
            own_batch = self.make_batch(title="自己的批次", finished_times=("2026-12-26T08:30:00+00:00",))
            other_batch = self.make_batch(
                title="别人的批次", account_id=other["id"], finished_times=("2026-12-26T08:31:00+00:00",)
            )
            self.set_export_dir(self.root / "export-isolation")
            # Active account is other_creator: it cannot export the first account's batch.
            status, payload = self.api("POST", f"/api/batches/{own_batch['id']}/export", {})
            self.assertEqual(status, 400)
            self.assertIn("不属于当前账号", payload["error"])
            status, payload = self.api("POST", f"/api/batches/{other_batch['id']}/export", {})
            self.assertEqual(status, 200, payload)
            self.assertEqual(payload["count"], 1)
            # Switch back: the other account's batch is now rejected.
            service.activate_account(self.ctx, self.account["id"])
            status, payload = self.api("POST", f"/api/batches/{other_batch['id']}/export", {})
            self.assertEqual(status, 400)
            self.assertIn("不属于当前账号", payload["error"])
        finally:
            service.activate_account(self.ctx, self.account["id"])

    def test_deleting_variant_keeps_exported_copy_but_drops_record(self):
        batch = self.make_batch(finished_times=("2026-12-26T09:00:00+00:00",))
        export_root = self.root / "export-delete"
        self.set_export_dir(export_root)
        status, payload = self.api("POST", f"/api/batches/{batch['id']}/export", {})
        self.assertEqual(status, 200, payload)
        exported = Path(payload["files"][0]["path"])
        self.assertTrue(exported.is_file())
        status, _ = self.api("DELETE", f"/api/variants/{batch['variants'][0]['id']}")
        self.assertEqual(status, 200)
        self.assertFalse(self.ctx.db.query_one("SELECT * FROM variant_exports WHERE variant_id=?", (batch["variants"][0]["id"],)))
        self.assertTrue(exported.is_file(), "deleting the internal variant must not delete the user's exported file")

    def test_deleting_batch_removes_cache_records_and_files_but_keeps_exports(self):
        batch = self.make_batch(
            finished_times=(
                "2026-12-26T09:10:00+00:00",
                "2026-12-26T09:10:05+00:00",
            )
        )
        export_root = self.root / "export-delete-batch"
        self.set_export_dir(export_root)
        status, payload = self.api("POST", f"/api/batches/{batch['id']}/export", {})
        self.assertEqual(status, 200, payload)
        exported = [Path(item["path"]) for item in payload["files"]]
        self.assertEqual(len(exported), 2)
        self.assertTrue(all(path.is_file() for path in exported))
        batch_dir = self.ctx.paths.outputs / batch["id"]
        self.assertTrue(batch_dir.is_dir())
        for variant in batch["variants"]:
            self.ctx.db.execute(
                "INSERT INTO jobs(id, kind, status, progress, stage, payload, result, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    new_id("job"),
                    "render",
                    "done",
                    1.0,
                    "已完成",
                    dumps({"variant_id": variant["id"]}),
                    "{}",
                    "2026-12-26T09:10:00+00:00",
                    "2026-12-26T09:10:05+00:00",
                ),
            )
        before = service.build_state(self.ctx)
        variant_ids = [variant["id"] for variant in batch["variants"]]

        status, result = self.api("DELETE", f"/api/batches/{batch['id']}")
        self.assertEqual(status, 200, result)
        self.assertEqual(result["deleted_variants"], 2)

        after = service.build_state(self.ctx)
        self.assertFalse(any(item["id"] == batch["id"] for item in after["batches"]))
        self.assertFalse(any(item["batch_id"] == batch["id"] for item in after["variants"]))
        self.assertIsNone(self.ctx.db.query_one("SELECT * FROM batches WHERE id=?", (batch["id"],)))
        self.assertEqual(
            self.ctx.db.query("SELECT * FROM variants WHERE batch_id=?", (batch["id"],)),
            [],
        )
        self.assertFalse(
            any(
                self.ctx.db.query_one("SELECT * FROM variant_exports WHERE variant_id=?", (variant_id,))
                for variant_id in variant_ids
            )
        )
        self.assertFalse(
            any(
                loads(row["payload"], {}).get("variant_id") in variant_ids
                for row in self.ctx.db.query("SELECT payload FROM jobs WHERE kind='render'")
            )
        )
        self.assertFalse(batch_dir.exists(), "internal batch cache directory must be removed")
        for path, expected in zip(exported, batch["variants"]):
            self.assertTrue(path.is_file(), "exported copies must survive batch deletion")
            self.assertEqual(path.read_bytes(), expected["payload"])
        self.assertEqual(after["stats"]["source_count"], before["stats"]["source_count"])
        self.assertEqual(after["stats"]["audio_count"], before["stats"]["audio_count"])
        self.assertEqual(len(after["categories"]), len(before["categories"]))

    def test_deleting_running_batch_is_rejected_without_removing_files(self):
        batch = self.make_batch(
            finished_times=(
                "2026-12-26T09:20:00+00:00",
                "2026-12-26T09:20:05+00:00",
            ),
            statuses=("done", "running"),
        )
        done_file = batch["variants"][0]["path"]
        self.assertTrue(done_file.is_file())
        status, payload = self.api("DELETE", f"/api/batches/{batch['id']}")
        self.assertEqual(status, 400, payload)
        self.assertIn("正在生成", payload["error"])
        self.assertIsNotNone(self.ctx.db.query_one("SELECT * FROM batches WHERE id=?", (batch["id"],)))
        self.assertEqual(
            len(self.ctx.db.query("SELECT * FROM variants WHERE batch_id=?", (batch["id"],))),
            2,
        )
        self.assertTrue(done_file.is_file())

    def test_deleting_batch_with_active_render_job_is_rejected(self):
        batch = self.make_batch(finished_times=("2026-12-26T09:30:00+00:00",))
        job_id = new_id("job")
        self.ctx.db.execute(
            "INSERT INTO jobs(id, kind, status, progress, stage, payload, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                job_id,
                "render",
                "running",
                0.5,
                "合成中",
                dumps({"variant_id": batch["variants"][0]["id"]}),
                "2026-12-26T09:30:00+00:00",
                "2026-12-26T09:30:05+00:00",
            ),
        )
        try:
            status, payload = self.api("DELETE", f"/api/batches/{batch['id']}")
            self.assertEqual(status, 400, payload)
            self.assertIn("正在生成", payload["error"])
            self.assertTrue(batch["variants"][0]["path"].is_file())
        finally:
            self.ctx.db.execute("DELETE FROM jobs WHERE id=?", (job_id,))

    def test_deleting_batch_respects_account_isolation_and_missing_ids(self):
        other = service.add_account(self.ctx, "batch_delete_other")
        try:
            own_batch = self.make_batch(title="自己的待删批次", finished_times=("2026-12-26T09:40:00+00:00",))
            status, payload = self.api("DELETE", f"/api/batches/{own_batch['id']}")
            self.assertEqual(status, 400, payload)
            self.assertIn("不属于当前账号", payload["error"])
            self.assertTrue(own_batch["variants"][0]["path"].is_file())

            other_batch = self.make_batch(
                title="别人的待删批次",
                account_id=other["id"],
                finished_times=("2026-12-26T09:41:00+00:00",),
            )
            status, payload = self.api("DELETE", f"/api/batches/{other_batch['id']}")
            self.assertEqual(status, 200, payload)
            self.assertFalse((self.ctx.paths.outputs / other_batch["id"]).exists())
            status, payload = self.api("DELETE", f"/api/batches/{other_batch['id']}")
            self.assertEqual(status, 400, payload)
            self.assertIn("找不到", payload["error"])
        finally:
            service.activate_account(self.ctx, self.account["id"])

    def test_folder_picker_uses_an_isolated_child_process(self):
        fake = SimpleNamespace(returncode=0, stdout="D:/导出 目录".encode("utf-8"), stderr=b"")
        with mock.patch("app.exporter.subprocess.run", return_value=fake) as run:
            chosen = exporter.pick_directory(str(self.root))
        self.assertEqual(chosen, "D:/导出 目录")
        args, kwargs = run.call_args
        self.assertEqual(args[0][0], sys.executable)
        self.assertEqual(args[0][1], "-c")
        self.assertEqual(kwargs["env"]["MASHCUT_PICK_INITIAL"], str(self.root))
        compile(exporter._PICK_DIRECTORY_SCRIPT, "<picker>", "exec")

        failed = SimpleNamespace(returncode=1, stdout=b"", stderr=b"no display")
        with mock.patch("app.exporter.subprocess.run", return_value=failed):
            with self.assertRaises(UserFacingError) as caught:
                exporter.pick_directory("")
        self.assertIn("请直接粘贴目录路径", caught.exception.message)


if __name__ == "__main__":
    unittest.main(verbosity=2)
