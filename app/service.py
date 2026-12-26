from __future__ import annotations


import logging
import os
import secrets
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import audio_library, catalog, exporter, library, remix
from .config import APP_NAME, APP_VERSION, Paths
from .db import Database
from .downloader import (
    HANDLE_IN_URL_RE,
    DownloadError,
    handle_from_info,
    normalize_handle,
    normalize_tiktok_url,
    probe_info,
    split_urls,
)
from .jobs import JobManager
from .runtime import RuntimeEnv, discover_runtime
from .utils import (
    UserFacingError,
    clean_text,
    dumps,
    loads,
    new_id,
    now_iso,
    remove_tree,
    safe_unlink,
)

LOG = logging.getLogger("mashcut")
MAX_ACCOUNTS = 20
MAX_ACCOUNT_NAME = 24
MAX_ACCOUNT_GROUP = 20


@dataclass
class AppContext:
    paths: Paths
    db: Database
    env: RuntimeEnv
    workers: int = 2
    jobs: JobManager = field(init=False)

    def __post_init__(self) -> None:
        self.jobs = JobManager(self)


def create_context(root: Path, data_dir: str | None = None, workers: int | None = None) -> AppContext:
    paths = Paths(root, data_dir)
    paths.ensure()
    db = Database(paths.db)
    env = discover_runtime(paths.root)
    if workers is None:
        cpu = os.cpu_count() or 2
        workers = 2 if cpu >= 6 else 1
    ctx = AppContext(paths=paths, db=db, env=env, workers=max(1, min(4, int(workers))))
    audio_library.ensure_seeded(ctx)
    ctx.jobs.recover()
    return ctx


def _active_jobs(ctx) -> list[dict[str, Any]]:
    return ctx.db.query(
        "SELECT * FROM jobs WHERE status IN ('queued','running') ORDER BY created_at ASC"
    )


# ---------- TikTok accounts ----------
def _account_row(ctx: AppContext, account_id: str) -> dict[str, Any] | None:
    return ctx.db.query_one("SELECT * FROM accounts WHERE id = ?", (account_id,))


def _account_by_handle(ctx: AppContext, handle: str) -> dict[str, Any] | None:
    return ctx.db.query_one(
        "SELECT * FROM accounts WHERE handle = ? COLLATE NOCASE",
        (handle,),
    )


def get_active_account(ctx: AppContext) -> dict[str, Any] | None:
    """Return the currently selected account, tolerating legacy settings rows."""
    active_id = ctx.db.get_setting("active_account_id", "")
    if active_id:
        row = ctx.db.query_one(
            "SELECT * FROM accounts WHERE id = ? AND archived_at IS NULL",
            (active_id,),
        )
        if row:
            return row
    handle = (ctx.db.get_setting("handle", "") or "").strip().lstrip("@").strip()
    if handle:
        row = _account_by_handle(ctx, handle)
        if row and not row.get("archived_at"):
            return row
    return ctx.db.query_one(
        "SELECT * FROM accounts WHERE archived_at IS NULL "
        "ORDER BY last_used_at DESC, created_at ASC LIMIT 1"
    )


def current_scope_id(ctx: AppContext) -> str | None:
    account = get_active_account(ctx)
    return account["id"] if account else None


def _activate_account_row(ctx: AppContext, account: dict[str, Any]) -> None:
    now = now_iso()
    ctx.db.execute("UPDATE accounts SET last_used_at = ? WHERE id = ?", (now, account["id"]))
    ctx.db.set_setting("active_account_id", account["id"])
    ctx.db.set_setting("handle", account["handle"])


def ensure_active_account(ctx: AppContext) -> dict[str, Any] | None:
    """Resolve the active account and self-heal data written by old versions."""
    account = get_active_account(ctx)
    if account:
        if ctx.db.get_setting("active_account_id", "") != account["id"]:
            ctx.db.set_setting("active_account_id", account["id"])
        if ctx.db.get_setting("handle", "") != account["handle"]:
            ctx.db.set_setting("handle", account["handle"])
        return account
    legacy = (ctx.db.get_setting("handle", "") or "").strip()
    if not legacy:
        return None
    handle = normalize_handle(legacy)
    account = _account_by_handle(ctx, handle)
    if account is not None and account.get("archived_at"):
        account = add_account(ctx, handle)
        return _account_row(ctx, account["id"])
    if account is None:
        account = _create_account_row(ctx, handle, "")
    _activate_account_row(ctx, account)
    return _account_row(ctx, account["id"])


def _public_account(row: dict[str, Any], active_id: str) -> dict[str, Any]:
    return {
        "id": row["id"],
        "handle": row["handle"],
        "name": row.get("name") or "",
        "group": row.get("group_name") or "",
        "created_at": row["created_at"],
        "last_used_at": row.get("last_used_at") or row["created_at"],
        "active": row["id"] == active_id,
        "source_count": int(row.get("source_count") or 0),
        "ready_count": int(row.get("ready_count") or 0),
        "importing_count": int(row.get("importing_count") or 0),
        "variant_count": int(row.get("variant_count") or 0),
        "batch_count": int(row.get("batch_count") or 0),
        "category_count": int(row.get("category_count") or 0),
    }


def list_accounts(ctx: AppContext) -> list[dict[str, Any]]:
    active = get_active_account(ctx)
    active_id = active["id"] if active else ""
    rows = ctx.db.query(
        "SELECT a.*, "
        "(SELECT COUNT(*) FROM sources s WHERE s.account_id = a.id) AS source_count, "
        "(SELECT COUNT(*) FROM sources s WHERE s.account_id = a.id AND s.status = 'ready') AS ready_count, "
        "(SELECT COUNT(*) FROM sources s WHERE s.account_id = a.id AND s.status = 'importing') AS importing_count, "
        "(SELECT COUNT(*) FROM variants v JOIN batches b ON b.id = v.batch_id "
        " WHERE b.account_id = a.id AND v.status = 'done') AS variant_count, "
        "(SELECT COUNT(*) FROM batches b WHERE b.account_id = a.id) AS batch_count, "
        "(SELECT COUNT(*) FROM categories c WHERE c.account_id = a.id) AS category_count "
        "FROM accounts a WHERE a.archived_at IS NULL ORDER BY a.created_at ASC"
    )
    accounts = [_public_account(row, active_id) for row in rows]
    accounts.sort(key=lambda item: (not item["active"], item["created_at"]))
    return accounts


def _create_account_row(ctx: AppContext, handle: str, name: str, group_name: str = "") -> dict[str, Any]:
    account_id = new_id("acc")
    now = now_iso()
    try:
        ctx.db.execute(
            "INSERT INTO accounts(id, handle, name, group_name, created_at, last_used_at) VALUES(?,?,?,?,?,?)",
            (account_id, handle, name, group_name, now, now),
        )
    except Exception as exc:
        # UNIQUE(handle COLLATE NOCASE) is the final guard against concurrent adds.
        if "UNIQUE" in str(exc).upper():
            raise UserFacingError(f"账号 @{handle} 已在账号列表中，无需重复添加。") from exc
        raise
    return _account_row(ctx, account_id)  # type: ignore[return-value]


def _claim_unscoped_content_if_needed(
    ctx: AppContext,
    account_id: str,
    *,
    force: bool = False,
) -> None:
    """Move pre-isolation shared content into the first account once."""
    if not force and ctx.db.get_setting("content_scope_version", ""):
        return
    with ctx.db.transaction() as conn:
        # Categories must be claimed before their sources so the database's
        # same-account category guard remains satisfied during the migration.
        for table in ("categories", "sources", "batches", "discoveries"):
            conn.execute(f"UPDATE {table} SET account_id = ? WHERE account_id IS NULL", (account_id,))
        conn.execute(
            "INSERT INTO settings(key, value) VALUES('content_scope_version', '1') "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
        )


def add_account(
    ctx: AppContext,
    raw_handle: str,
    raw_name: str = "",
    raw_group: str = "",
) -> dict[str, Any]:
    handle = normalize_handle(raw_handle or "")
    if not handle:
        raise UserFacingError("请填写 TikTok 原账号名，不需要输入 @ 或主页链接。")
    name = clean_text(str(raw_name or ""), MAX_ACCOUNT_NAME)
    group_name = clean_text(str(raw_group or ""), MAX_ACCOUNT_GROUP)
    existing = _account_by_handle(ctx, handle)
    if existing:
        if not existing.get("archived_at"):
            raise UserFacingError(f"账号 @{handle} 已在账号列表中，无需重复添加。")
        # Re-adding a removed account restores its isolated workspace.
        had_active = ctx.db.query_one(
            "SELECT COUNT(*) AS n FROM accounts WHERE archived_at IS NULL"
        )
        ctx.db.execute(
            "UPDATE accounts SET archived_at = NULL, name = ?, group_name = ?, last_used_at = ? WHERE id = ?",
            (
                name or existing.get("name") or "",
                group_name or existing.get("group_name") or "",
                now_iso(),
                existing["id"],
            ),
        )
        _activate_account_row(ctx, existing)
        _claim_unscoped_content_if_needed(
            ctx,
            existing["id"],
            force=not bool(had_active and int(had_active["n"]) > 0),
        )
        return _account_row(ctx, existing["id"])  # type: ignore[return-value]
    total = ctx.db.query_one("SELECT COUNT(*) AS n FROM accounts WHERE archived_at IS NULL")
    if total and int(total["n"]) >= MAX_ACCOUNTS:
        raise UserFacingError(f"最多可以管理 {MAX_ACCOUNTS} 个 TikTok 原账号，请先删除不再使用的账号。")
    had_active = bool(total and int(total["n"]) > 0)
    account = _create_account_row(ctx, handle, name, group_name)
    _claim_unscoped_content_if_needed(ctx, account["id"], force=not had_active)
    _activate_account_row(ctx, account)
    return _account_row(ctx, account["id"])  # type: ignore[return-value]


def activate_account(ctx: AppContext, account_id: str) -> dict[str, Any]:
    account = _account_row(ctx, account_id)
    if not account or account.get("archived_at"):
        raise UserFacingError("账号不存在或已删除，请刷新页面后重试。")
    _activate_account_row(ctx, account)
    return _account_row(ctx, account_id)  # type: ignore[return-value]


def update_account(
    ctx: AppContext,
    account_id: str,
    raw_name: str,
    raw_group: str | None = None,
) -> dict[str, Any]:
    account = _account_row(ctx, account_id)
    if not account or account.get("archived_at"):
        raise UserFacingError("账号不存在或已删除，请刷新页面后重试。")
    name = clean_text(str(raw_name or ""), MAX_ACCOUNT_NAME)
    if raw_group is None:
        ctx.db.execute("UPDATE accounts SET name = ? WHERE id = ?", (name, account_id))
    else:
        group_name = clean_text(str(raw_group or ""), MAX_ACCOUNT_GROUP)
        ctx.db.execute(
            "UPDATE accounts SET name = ?, group_name = ? WHERE id = ?",
            (name, group_name, account_id),
        )
    return _account_row(ctx, account_id)  # type: ignore[return-value]


def delete_account(ctx: AppContext, account_id: str) -> dict[str, Any] | None:
    account = _account_row(ctx, account_id)
    if not account or account.get("archived_at"):
        raise UserFacingError("账号不存在或已删除，请刷新页面后重试。")
    importing = ctx.db.query_one(
        "SELECT COUNT(*) AS n FROM sources WHERE account_id = ? AND status = 'importing'",
        (account_id,),
    )
    if importing and int(importing["n"]) > 0:
        raise UserFacingError(
            f"账号 @{account['handle']} 还有链接正在下载，请等待完成或取消下载后再删除账号。"
        )
    current = get_active_account(ctx)
    was_active = bool(current and current["id"] == account_id)
    with ctx.db.transaction() as conn:
        # Archive rather than delete: the isolated workspace stays intact and
        # can be restored by adding the same handle again.
        conn.execute("UPDATE accounts SET archived_at = ? WHERE id = ?", (now_iso(), account_id))
        if was_active:
            conn.execute("DELETE FROM settings WHERE key = 'active_account_id'")
            conn.execute(
                "INSERT INTO settings(key, value) VALUES('handle', '') "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
            )
    if was_active:
        replacement = ctx.db.query_one(
            "SELECT * FROM accounts WHERE archived_at IS NULL "
            "ORDER BY last_used_at DESC, created_at ASC LIMIT 1"
        )
        if replacement:
            _activate_account_row(ctx, replacement)
            return _account_row(ctx, replacement["id"])
    return get_active_account(ctx)


def _job_map(ctx) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    source_jobs: dict[str, dict[str, Any]] = {}
    variant_jobs: dict[str, dict[str, Any]] = {}
    for job in _active_jobs(ctx):
        payload = loads(job.get("payload"), {})
        public_job = {
            "id": job["id"],
            "kind": job["kind"],
            "status": job["status"],
            "progress": job["progress"],
            "stage": job["stage"],
            "created_at": job["created_at"],
        }
        if job["kind"] == "import_url" and payload.get("source_id"):
            source_jobs[payload["source_id"]] = public_job
        elif job["kind"] == "render" and payload.get("variant_id"):
            variant_jobs[payload["variant_id"]] = public_job
    return source_jobs, variant_jobs


def _public_source(
    row: dict[str, Any],
    job: dict[str, Any] | None,
    category: dict[str, Any] | None = None,
) -> dict[str, Any]:
    meta = loads(row.get("meta_json"), {})
    if not isinstance(meta, dict):
        meta = {}
    return {
        "id": row["id"],
        "title": row["title"],
        "kind": row["kind"],
        "origin_url": row.get("origin_url"),
        "uploader": row.get("uploader"),
        "account_id": row.get("account_id"),
        "video_id": (
            row.get("platform_id")
            or meta.get("tiktok_id")
            or catalog.extract_video_id(str(row.get("origin_url") or meta.get("source_url") or ""))
            or None
        ),
        "category_id": row.get("category_id"),
        "category_name": category["name"] if category else None,
        "category_color": category["color"] if category else None,
        "local_name": row.get("local_name"),
        "duration": row.get("duration") or 0,
        "width": row.get("width"),
        "height": row.get("height"),
        "fps": row.get("fps"),
        "has_audio": bool(row.get("has_audio")),
        "filesize": row.get("filesize") or 0,
        "status": row["status"],
        "error": row.get("error"),
        "rights_confirmed_at": row.get("rights_confirmed_at"),
        "created_at": row["created_at"],
        "thumb_url": f"/api/sources/{row['id']}/thumb" if row.get("thumb_path") else None,
        "video_url": (
            f"/api/sources/{row['id']}/video"
            if row["status"] == "ready" and row.get("path")
            else None
        ),
        "watermark_free": bool(meta.get("watermark_free_source")),
        "demo_key": meta.get("demo_key"),
        "demo_label": meta.get("demo_label"),
        "selected_format": meta.get("selected_format"),
        "job": job,
    }


def _public_variant(
    row: dict[str, Any],
    job: dict[str, Any] | None,
    *,
    base_name: str | None = None,
    export: dict[str, Any] | None = None,
) -> dict[str, Any]:
    plan = loads(row.get("plan_json"), {})
    metrics = loads(row.get("metrics_json"), {})
    public_plan = {
        "preset": plan.get("preset"),
        "preset_name": plan.get("preset_name"),
        "target_duration": plan.get("target_duration"),
        "planned_duration": plan.get("planned_duration"),
        "transition": plan.get("transition"),
        "keep_audio": plan.get("keep_audio"),
        "audio_mode": plan.get("audio_mode") or ("original" if plan.get("keep_audio", True) else "mute"),
        "audio_source": plan.get("audio_source"),
        "title": plan.get("title"),
        "seed": plan.get("seed"),
        "band": plan.get("band"),
        "shot_count": plan.get("shot_count"),
        "shots": plan.get("shots") or [],
    }
    is_done = row["status"] == "done"
    return {
        "id": row["id"],
        "batch_id": row["batch_id"],
        "title": row["title"],
        "status": row["status"],
        "error": row.get("error"),
        "duration": row.get("duration") or 0,
        "width": row.get("width"),
        "height": row.get("height"),
        "fps": row.get("fps"),
        "filesize": row.get("filesize") or 0,
        "seed": row.get("seed"),
        "render_seconds": row.get("render_seconds"),
        "encoder": row.get("encoder"),
        "created_at": row["created_at"],
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
        "video_url": f"/api/variants/{row['id']}/video" if row["status"] == "done" and row.get("path") else None,
        "cover_url": f"/api/variants/{row['id']}/cover" if row.get("cover_path") else None,
        "manifest_url": f"/api/variants/{row['id']}/manifest" if row["status"] == "done" else None,
        "output_name": f"{base_name}.mp4" if base_name and is_done else None,
        "report_name": f"{base_name}{exporter.REPORT_SUFFIX}" if base_name and is_done else None,
        "export": (
            {
                "filename": export["filename"],
                "export_dir": export["export_dir"],
                "style_folder": export["style_folder"],
                "filesize": export["filesize"],
                "exported_at": export["exported_at"],
            }
            if export and is_done
            else None
        ),
        "plan": public_plan,
        "metrics": metrics,
        "job": job,
    }


def _job_account_id(ctx: AppContext, job: dict[str, Any]) -> str | None:
    payload = loads(job.get("payload"), {})
    if job.get("kind") == "import_url" and payload.get("source_id"):
        row = ctx.db.query_one(
            "SELECT account_id FROM sources WHERE id = ?", (payload["source_id"],)
        )
        return row.get("account_id") if row else None
    if job.get("kind") == "render" and payload.get("variant_id"):
        row = ctx.db.query_one(
            "SELECT b.account_id FROM variants v JOIN batches b ON b.id = v.batch_id WHERE v.id = ?",
            (payload["variant_id"],),
        )
        return row.get("account_id") if row else None
    return None


def build_state(ctx: AppContext) -> dict[str, Any]:
    source_jobs, variant_jobs = _job_map(ctx)
    accounts = list_accounts(ctx)
    active_account = next((account for account in accounts if account["active"]), None)
    scope_id = active_account["id"] if active_account else None
    source_rows = ctx.db.query(
        "SELECT * FROM sources WHERE account_id IS ? ORDER BY created_at DESC", (scope_id,)
    )
    categories = catalog.list_categories(ctx, scope_id)
    category_map = {category["id"]: category for category in categories}
    sources = [
        _public_source(row, source_jobs.get(row["id"]), category_map.get(row.get("category_id") or ""))
        for row in source_rows
    ]

    variant_rows = ctx.db.query(
        "SELECT v.* FROM variants v JOIN batches b ON b.id = v.batch_id "
        "WHERE b.account_id IS ? ORDER BY v.created_at DESC, v.title ASC LIMIT 300",
        (scope_id,),
    )
    batch_rows = ctx.db.query(
        "SELECT * FROM batches WHERE account_id IS ? ORDER BY created_at DESC LIMIT 80",
        (scope_id,),
    )
    export_records = {
        str(record["variant_id"]): record
        for record in ctx.db.query("SELECT * FROM variant_exports")
    }
    batch_naming: dict[str, dict[str, str]] = {
        str(row["id"]): exporter.batch_base_names(ctx, row) for row in batch_rows
    }

    def public_variant(row: dict[str, Any]) -> dict[str, Any]:
        batch_id = str(row["batch_id"])
        if batch_id not in batch_naming:
            batch = ctx.db.query_one("SELECT * FROM batches WHERE id = ?", (batch_id,))
            batch_naming[batch_id] = exporter.batch_base_names(ctx, batch) if batch else {}
        return _public_variant(
            row,
            variant_jobs.get(row["id"]),
            base_name=batch_naming[batch_id].get(str(row["id"])),
            export=export_records.get(str(row["id"])),
        )

    variants = [public_variant(row) for row in variant_rows]
    variants_by_batch: dict[str, list[dict[str, Any]]] = {}
    for variant in variants:
        variants_by_batch.setdefault(variant["batch_id"], []).append(variant)

    account_handles = {str(account["id"]): str(account.get("handle") or "") for account in accounts}
    batches: list[dict[str, Any]] = []
    for row in batch_rows:
        members = variants_by_batch.get(row["id"], [])
        counts = {"done": 0, "queued": 0, "running": 0, "failed": 0, "cancelled": 0}
        for member in members:
            counts[member["status"]] = counts.get(member["status"], 0) + 1
        active = counts["queued"] + counts["running"]
        if active:
            status = "running"
        elif members and counts["done"] == len(members):
            status = "done"
        elif members and counts["done"] > 0:
            status = "partial"
        elif counts["failed"] or counts["cancelled"]:
            status = "failed"
        else:
            status = "done"
        batches.append(
            {
                "id": row["id"],
                "title": row["title"],
                "preset": row["preset"],
                "preset_name": remix.PRESETS.get(row["preset"], {}).get("name", row["preset"]),
                "target_duration": row["target_duration"],
                "count": row["count"],
                "seed": row["seed"],
                "created_at": row["created_at"],
                "settings": loads(row.get("settings_json"), {}),
                "status": status,
                "counts": counts,
                "variant_ids": [member["id"] for member in members],
                "style_folder": exporter.style_folder_for_batch(ctx, row),
                "account_handle": account_handles.get(str(row.get("account_id") or ""), ""),
            }
        )

    ready_sources = [s for s in sources if s["status"] == "ready"]
    done_variants = [v for v in variants if v["status"] == "done"]
    all_active_jobs = _active_jobs(ctx)
    active_jobs = [job for job in all_active_jobs if _job_account_id(ctx, job) == scope_id]
    settings = {
        "handle": active_account["handle"] if active_account else "",
        "active_account_id": active_account["id"] if active_account else None,
    }
    audio_tracks = audio_library.list_tracks(ctx)
    audio_stats = audio_library.stats(ctx, audio_tracks)
    return {
        "app": {
            "name": APP_NAME,
            "version": APP_VERSION,
            "data_dir": str(ctx.paths.data),
            "outputs_dir": str(ctx.paths.outputs),
            "export_dir": exporter.get_export_dir(ctx),
            "audio_dir": str(ctx.paths.audio),
            "workers": ctx.workers,
            "now": now_iso(),
        },
        "settings": settings,
        "accounts": accounts,
        "env": ctx.env.public(),
        "presets": remix.public_presets(),
        "limits": {
            "target_choices": [10, 15, 20, 30],
            "min_target": remix.MIN_TARGET,
            "max_target": remix.MAX_TARGET,
            "max_count": 6,
            "max_title": 24,
            "max_accounts": MAX_ACCOUNTS,
            "max_account_name": MAX_ACCOUNT_NAME,
            "max_account_group": MAX_ACCOUNT_GROUP,
            "max_discovery_videos": catalog.MAX_DISCOVERY_VIDEOS,
            "max_category_name": catalog.MAX_CATEGORY_NAME,
            "max_categories": catalog.MAX_CATEGORIES,
            "category_colors": list(catalog.CATEGORY_COLORS),
        },
        "sources": sources,
        "categories": categories,
        "discovery": catalog.public_discovery(catalog.latest_discovery(ctx, scope_id), sources),
        "audio_tracks": audio_tracks,
        "audio_stats": audio_stats,
        "batches": batches,
        "variants": variants,
        "active_jobs": [
            {
                "id": job["id"],
                "kind": job["kind"],
                "status": job["status"],
                "progress": job["progress"],
                "stage": job["stage"],
                "created_at": job["created_at"],
            }
            for job in active_jobs
        ],
        "stats": {
            "source_count": len(ready_sources),
            "source_duration": round(sum(float(s["duration"]) for s in ready_sources), 2),
            "audio_count": audio_stats["count"],
            "variant_count": len(done_variants),
            "batch_count": len(batches),
            "demo_available": library.demo_available(ctx),
            "active_count": len(active_jobs),
            "global_active_count": len(all_active_jobs),
            "latest_batch_id": batches[0]["id"] if batches else None,
            "account_count": len(accounts),
        },
    }


def set_handle(ctx: AppContext, raw: str) -> str:
    handle = normalize_handle(raw or "")
    if not handle:
        raise UserFacingError("请填写你的 TikTok 原账号名，不需要输入 @ 或主页链接。")
    account = _account_by_handle(ctx, handle)
    if account is None or account.get("archived_at"):
        account = add_account(ctx, handle)
    else:
        _activate_account_row(ctx, account)
    return handle


# ---------- style categories ----------
def create_category(ctx: AppContext, name: str, color: str = "") -> dict[str, Any]:
    return catalog.create_category(ctx, name, color, current_scope_id(ctx))


def update_category(
    ctx: AppContext,
    category_id: str,
    name: str | None = None,
    color: str | None = None,
) -> dict[str, Any]:
    return catalog.update_category(
        ctx,
        category_id,
        name=name,
        color=color,
        account_id=current_scope_id(ctx),
    )


def delete_category(ctx: AppContext, category_id: str) -> int:
    return catalog.delete_category(ctx, category_id, current_scope_id(ctx))


def set_source_category(ctx: AppContext, source_id: str, category_id: str) -> dict[str, Any]:
    return catalog.set_source_category(ctx, source_id, category_id, current_scope_id(ctx))


def set_sources_category(ctx: AppContext, source_ids: list[str], category_id: str) -> dict[str, Any]:
    return catalog.set_sources_category(ctx, source_ids, category_id, current_scope_id(ctx))


# ---------- URL discovery (recent videos → pick → library) ----------
def discover_videos(ctx: AppContext, text: str, confirmed: bool) -> dict[str, Any]:
    """Read a bound profile's recent videos, or normalize up to 50 direct inputs.

    Empty input defaults to the active account's own TikTok profile, so the
    read button works without pasting a URL.  Non-empty input keeps the
    explicit profile / video link / video ID rules.

    Nothing is downloaded or added to the library here. The returned discovery
    is a display-only selection surface; only an explicit save creates sources.
    """
    if not confirmed:
        raise UserFacingError("请先勾选原创/授权确认：只读取本人原账号的视频。")
    account = ensure_active_account(ctx)
    if not account:
        raise UserFacingError("请先绑定你的 TikTok 原账号，再读取视频。")
    if not ctx.env.can_download:
        raise UserFacingError("未检测到 yt-dlp，无法读取或下载 TikTok 视频。请先安装，或使用本地原片导入。")
    handle = account["handle"]
    parsed = catalog.parse_scan_input(text, default_handle=handle)

    if parsed.profiles:
        profile_handle, profile_url = parsed.profiles[0]
        if profile_handle.lower() != handle.lower():
            raise UserFacingError(
                f"这个主页属于 @{profile_handle}，当前绑定的是 @{handle}。"
                "只能读取当前绑定账号自己的主页。"
            )
        entries = catalog.list_profile_videos(ctx, handle, catalog.MAX_DISCOVERY_VIDEOS)
        kind = "profile"
        source_url = profile_url
        title = f"@{handle} · 最近读取"
    else:
        entries = []
        seen: set[str] = set()
        for url in parsed.video_urls:
            match = HANDLE_IN_URL_RE.search(url)
            if match:
                url_handle = normalize_handle(match.group(1))
                if url_handle.lower() != handle.lower():
                    raise UserFacingError(
                        f"这个视频链接属于 @{url_handle}，当前绑定的是 @{handle}。"
                        "只能读取当前绑定账号自己的视频。"
                    )
            video_id = catalog.extract_video_id(url)
            title_text = ""
            duration = None
            if not video_id:
                # Share links do not expose their numeric ID in the URL. Resolve
                # only that small metadata probe; no media is downloaded here.
                try:
                    info = probe_info(ctx, url)
                    author = handle_from_info(info)
                except DownloadError as exc:
                    raise UserFacingError(exc.message) from exc
                if author.lower() != handle.lower():
                    raise UserFacingError(
                        f"这个视频属于 @{author}，当前绑定的是 @{handle}。"
                        "只能读取当前绑定账号自己的视频。"
                    )
                video_id = str(info.get("id") or "")
                if not catalog.VIDEO_ID_RE.fullmatch(video_id):
                    video_id = catalog.extract_video_id(str(info.get("webpage_url") or ""))
                if not video_id:
                    raise UserFacingError("无法从分享链接读取视频 ID，请改用完整视频链接或直接粘贴视频 ID。")
                title_text = clean_text(str(info.get("description") or info.get("title") or ""), 90)
                try:
                    raw_duration = float(info.get("duration") or 0)
                    duration = round(raw_duration, 2) if raw_duration > 0 else None
                except (TypeError, ValueError):
                    duration = None
            if video_id in seen:
                continue
            seen.add(video_id)
            entries.append(
                {
                    "video_id": video_id,
                    "url": catalog.canonical_video_url(handle, video_id),
                    "title": title_text,
                    "duration": duration,
                    "uploader": handle,
                }
            )
        for video_id in parsed.raw_ids:
            if video_id in seen:
                continue
            seen.add(video_id)
            entries.append(
                {
                    "video_id": video_id,
                    "url": catalog.canonical_video_url(handle, video_id),
                    "title": "",
                    "duration": None,
                    "uploader": handle,
                }
            )
        if not entries:
            raise UserFacingError("没有识别到可读取的视频链接或视频 ID。")
        if len(entries) > catalog.MAX_DISCOVERY_VIDEOS:
            raise UserFacingError(f"一次最多读取 {catalog.MAX_DISCOVERY_VIDEOS} 条视频，请删减后再试。")
        kind = "links"
        source_url = ""
        title = f"{len(entries)} 条视频链接 / ID"

    row = catalog.save_discovery(ctx, kind, source_url, handle, title, entries, account["id"])
    return {"discovery_id": row["id"], "total": len(entries), "kind": kind}


def _find_existing_url_source(rows: list[dict[str, Any]], entry: dict[str, Any]) -> dict[str, Any] | None:
    video_id = str(entry.get("video_id") or "")
    url = str(entry.get("url") or "")
    failed_match: dict[str, Any] | None = None
    for row in rows:
        meta = loads(row.get("meta_json"), {})
        if not isinstance(meta, dict):
            meta = {}
        row_video_id = (
            str(row.get("platform_id") or "")
            or str(meta.get("tiktok_id") or "")
            or catalog.extract_video_id(str(row.get("origin_url") or meta.get("source_url") or ""))
        )
        matched = (
            (video_id and row_video_id == video_id)
            or (url and row.get("origin_url") == url)
            or (url and meta.get("source_url") == url)
        )
        if not matched:
            continue
        if row["status"] in ("importing", "ready"):
            return row
        if failed_match is None:
            failed_match = row
    return failed_match


def save_discovery(
    ctx: AppContext,
    discovery_id: str,
    video_ids: Any,
    category_id: str = "",
    confirmed: bool = False,
) -> dict[str, Any]:
    """Queue only the selected discovery items as URL sources."""
    if not confirmed:
        raise UserFacingError("请先勾选原创/授权确认：只保存本人原账号或已获授权的视频。")
    account = ensure_active_account(ctx)
    if not account:
        raise UserFacingError("请先绑定你的 TikTok 原账号，再保存素材。")
    discovery = catalog.get_discovery(ctx, discovery_id)
    if not discovery:
        raise UserFacingError("这次读取结果已失效，请重新读取视频后再选择。")
    if str(discovery.get("account_id") or "") != account["id"]:
        raise UserFacingError("这次读取结果属于另一个账号，请切换到对应账号后再保存。")
    discovery_handle = str(discovery.get("handle") or "")
    if discovery_handle and discovery_handle.lower() != account["handle"].lower():
        raise UserFacingError("当前绑定的原账号已切换，请重新读取视频后再保存。")
    if not isinstance(video_ids, list):
        raise UserFacingError("请选择要保存的视频。")
    wanted: list[str] = []
    for value in video_ids:
        video_id = str(value)
        if video_id and video_id not in wanted:
            wanted.append(video_id)
    if not wanted:
        raise UserFacingError("请至少勾选一条视频，再保存到素材库。")
    if len(wanted) > catalog.MAX_DISCOVERY_VIDEOS:
        raise UserFacingError(f"一次最多保存 {catalog.MAX_DISCOVERY_VIDEOS} 条视频。")
    category_id = str(category_id or "").strip()
    if category_id and not catalog.get_category(ctx, category_id, account["id"]):
        raise UserFacingError("所选款式分类不存在或已删除，请重新选择。")
    entries_by_id = {
        str(item.get("video_id")): item for item in catalog.discovery_entries(discovery)
    }
    missing = [video_id for video_id in wanted if video_id not in entries_by_id]
    if missing:
        raise UserFacingError("部分视频不在本次读取结果中，请重新读取后再选择。")

    handle = account["handle"]
    rows = ctx.db.query(
        "SELECT * FROM sources WHERE kind = 'url' AND account_id IS ? ORDER BY created_at DESC",
        (account["id"],),
    )
    created: list[str] = []
    retried: list[str] = []
    skipped: list[str] = []
    categorized: list[str] = []
    for video_id in wanted:
        entry = entries_by_id[video_id]
        url = str(entry.get("url") or catalog.canonical_video_url(handle, video_id))
        existing = _find_existing_url_source(rows, entry)
        if existing:
            if existing["status"] in ("importing", "ready"):
                skipped.append(existing["id"])
                if category_id and existing.get("category_id") != category_id:
                    ctx.db.execute(
                        "UPDATE sources SET category_id = ? WHERE id = ?",
                        (category_id, existing["id"]),
                    )
                    existing["category_id"] = category_id
                    categorized.append(existing["id"])
                continue
            # A failed earlier attempt can be retried without creating a duplicate.
            now = now_iso()
            meta = loads(existing.get("meta_json"), {})
            if not isinstance(meta, dict):
                meta = {}
            meta.update(
                {
                    "source_url": url,
                    "account_handle": handle,
                    "tiktok_id": video_id,
                    "discovery_id": discovery_id,
                }
            )
            next_category = category_id or existing.get("category_id")
            ctx.db.execute(
                "UPDATE sources SET title=?, origin_url=?, platform_id=?, uploader=?, account_id=?, "
                "category_id=?, status='importing', error=NULL, rights_confirmed_at=?, meta_json=? WHERE id=?",
                (
                    clean_text(str(entry.get("title") or ""), 90) or "正在重新解析 TikTok 链接…",
                    url,
                    video_id,
                    handle,
                    account["id"],
                    next_category,
                    now,
                    dumps(meta),
                    existing["id"],
                ),
            )
            ctx.jobs.submit("import_url", {"source_id": existing["id"], "url": url})
            retried.append(existing["id"])
            existing.update(status="importing", category_id=next_category)
            continue

        source_id = new_id("src")
        now = now_iso()
        ctx.db.execute(
            "INSERT INTO sources(id, title, kind, origin_url, platform_id, uploader, account_id, category_id, "
            "status, rights_confirmed_at, created_at, meta_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                source_id,
                clean_text(str(entry.get("title") or ""), 90) or "正在解析 TikTok 链接…",
                "url",
                url,
                video_id,
                handle,
                account["id"],
                category_id or None,
                "importing",
                now,
                now,
                dumps(
                    {
                        "source_url": url,
                        "account_handle": handle,
                        "tiktok_id": video_id,
                        "discovery_id": discovery_id,
                    }
                ),
            ),
        )
        ctx.jobs.submit("import_url", {"source_id": source_id, "url": url})
        created.append(source_id)
        rows.insert(
            0,
            {
                "id": source_id,
                "origin_url": url,
                "platform_id": video_id,
                "status": "importing",
                "category_id": category_id or None,
                "meta_json": dumps({"source_url": url, "tiktok_id": video_id}),
            },
        )
    return {
        "created": created,
        "retried": retried,
        "skipped": skipped,
        "categorized": categorized,
        "selected": len(wanted),
    }


def dismiss_discovery(ctx: AppContext, discovery_id: str) -> None:
    scope_id = current_scope_id(ctx)
    discovery = catalog.get_discovery(ctx, discovery_id)
    if not discovery or str(discovery.get("account_id") or "") != str(scope_id or ""):
        raise UserFacingError("这次读取结果不属于当前账号，请刷新页面后重试。")
    catalog.delete_discovery(ctx, discovery_id, scope_id)


def add_url_sources(ctx: AppContext, text: str, confirmed: bool, category_id: str = "") -> dict[str, Any]:
    if not confirmed:
        raise UserFacingError("请先勾选原创/授权确认：链接必须来自你本人运营的 TikTok 原账号。")
    account = ensure_active_account(ctx)
    if not account:
        raise UserFacingError("请先绑定你的 TikTok 原账号，再粘贴链接下载。")
    category_id = str(category_id or "").strip()
    if category_id and not catalog.get_category(ctx, category_id, account["id"]):
        raise UserFacingError("所选款式分类不存在或已删除，请重新选择。")
    handle = account["handle"]
    raw_urls = split_urls(text or "")
    if not raw_urls:
        raise UserFacingError("没有识别到链接，请粘贴 TikTok 视频 URL。")
    urls: list[str] = []
    for raw in raw_urls:
        try:
            urls.append(normalize_tiktok_url(raw))
        except DownloadError as exc:
            raise UserFacingError(exc.message) from exc

    existing: set[str] = set()
    for row in ctx.db.query(
        "SELECT status, origin_url, meta_json FROM sources WHERE status IN ('importing','ready') AND account_id IS ?",
        (account["id"],),
    ):
        meta = loads(row.get("meta_json"), {})
        for value in (row.get("origin_url"), meta.get("source_url") if isinstance(meta, dict) else None):
            if value:
                existing.add(str(value))

    created: list[str] = []
    skipped = 0
    for url in urls:
        if url in existing:
            skipped += 1
            continue
        source_id = new_id("src")
        now = now_iso()
        ctx.db.execute(
            "INSERT INTO sources(id, title, kind, origin_url, uploader, account_id, category_id, status, "
            "rights_confirmed_at, created_at, meta_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                source_id,
                "正在解析 TikTok 链接…",
                "url",
                url,
                handle,
                account["id"],
                category_id or None,
                "importing",
                now,
                now,
                dumps({"source_url": url, "account_handle": handle}),
            ),
        )
        ctx.jobs.submit("import_url", {"source_id": source_id, "url": url})
        created.append(source_id)
        existing.add(url)
    return {"created": created, "skipped": skipped}


def retry_source(ctx: AppContext, source_id: str) -> str:
    row = ctx.db.query_one("SELECT * FROM sources WHERE id=?", (source_id,))
    if not row:
        raise UserFacingError("素材不存在或已删除。")
    if str(row.get("account_id") or "") != str(current_scope_id(ctx) or ""):
        raise UserFacingError("这条素材不属于当前账号，请切换到对应账号后再操作。")
    if row["kind"] != "url":
        raise UserFacingError("只有通过 TikTok 链接导入的素材可以重试下载。")
    if row["status"] != "failed":
        raise UserFacingError("这条素材当前不需要重试。")
    meta = loads(row.get("meta_json"), {})
    url = meta.get("source_url") or row.get("origin_url")
    if not url:
        raise UserFacingError("找不到原始链接，请删除后重新导入。")
    ctx.db.execute(
        "UPDATE sources SET status='importing', error=NULL, title=? WHERE id=?",
        ("正在重新解析 TikTok 链接…", source_id),
    )
    return ctx.jobs.submit("import_url", {"source_id": source_id, "url": url})


def _source_in_active_render(ctx: AppContext, source_id: str) -> bool:
    for variant in ctx.db.query("SELECT plan_json FROM variants WHERE status IN ('queued','running')"):
        plan = loads(variant.get("plan_json"), {})
        if source_id in (plan.get("source_ids") or []):
            return True
    return False


def delete_source(ctx: AppContext, source_id: str) -> None:
    row = ctx.db.query_one("SELECT * FROM sources WHERE id=?", (source_id,))
    if not row:
        raise UserFacingError("素材不存在或已删除。")
    if str(row.get("account_id") or "") != str(current_scope_id(ctx) or ""):
        raise UserFacingError("这条素材不属于当前账号，请切换到对应账号后再操作。")
    if _source_in_active_render(ctx, source_id):
        raise UserFacingError("这条素材正在参与生成成片，请等待完成或先取消该批次。")
    for job in ctx.jobs.active_jobs_for("import_url"):
        if loads(job.get("payload"), {}).get("source_id") == source_id:
            ctx.jobs.cancel(job["id"])
    library.delete_source_files(ctx, row)
    ctx.db.execute("DELETE FROM sources WHERE id=?", (source_id,))


def create_batch(ctx: AppContext, payload: dict[str, Any]) -> dict[str, Any]:
    preset_key = str(payload.get("preset") or "fast")
    if preset_key not in remix.PRESETS:
        raise UserFacingError("请选择一种可用的混剪风格。")
    try:
        target = float(payload.get("target_duration") or 15)
        count = int(payload.get("count") or 1)
    except (TypeError, ValueError) as exc:
        raise UserFacingError("目标时长或生成数量不正确。") from exc
    if not (remix.MIN_TARGET <= target <= remix.MAX_TARGET):
        raise UserFacingError(f"目标时长需在 {remix.MIN_TARGET:.0f}–{remix.MAX_TARGET:.0f} 秒之间。")
    if not (1 <= count <= 6):
        raise UserFacingError("每次可以生成 1–6 条成片。")
    title = clean_text(str(payload.get("title") or ""), 24)
    scope_id = current_scope_id(ctx)
    raw_audio_mode = payload.get("audio_mode")
    if raw_audio_mode in (None, ""):
        audio_mode = "original" if bool(payload.get("keep_audio", True)) else "mute"
    elif str(raw_audio_mode) in remix.AUDIO_MODES:
        audio_mode = str(raw_audio_mode)
    else:
        raise UserFacingError("不支持的成片音源模式。")

    source_ids = payload.get("source_ids")
    if source_ids:
        if not isinstance(source_ids, list):
            raise UserFacingError("素材选择不正确。")
        rows = []
        for sid in source_ids[:40]:
            row = ctx.db.query_one("SELECT * FROM sources WHERE id=?", (str(sid),))
            if row:
                if str(row.get("account_id") or "") != str(scope_id or ""):
                    raise UserFacingError("所选素材不属于当前账号，请切换账号后重试。")
                rows.append(row)
    else:
        rows = ctx.db.query(
            "SELECT * FROM sources WHERE status='ready' AND account_id IS ? ORDER BY created_at ASC",
            (scope_id,),
        )
    raw_category_ids = payload.get("category_ids")
    selected_category_ids: list[str] = []
    selected_category_names: list[str] = []
    if raw_category_ids not in (None, ""):
        if not isinstance(raw_category_ids, list):
            raise UserFacingError("款式分类选择不正确。")
        for raw in raw_category_ids:
            category_id = str(raw)
            if category_id in selected_category_ids:
                continue
            if category_id == "uncategorized":
                selected_category_ids.append(category_id)
                selected_category_names.append("未分类")
                continue
            category = catalog.get_category(ctx, category_id, scope_id)
            if not category:
                raise UserFacingError("所选款式分类不存在或已删除，请重新选择。")
            selected_category_ids.append(category_id)
            selected_category_names.append(category["name"])
    if selected_category_ids:
        rows = [
            row for row in rows
            if (str(row.get("category_id") or "uncategorized")) in selected_category_ids
        ]
    if not rows:
        if selected_category_ids:
            raise UserFacingError("所选款式分类下还没有可用素材，请更换分类或先导入素材。")
        raise UserFacingError("还没有可用素材。请先导入本人原账号的原片。")
    for row in rows:
        if row["status"] != "ready":
            raise UserFacingError(f"素材「{row['title']}」尚未就绪，请等待导入完成。")
        if not row.get("rights_confirmed_at"):
            raise UserFacingError(f"素材「{row['title']}」缺少原创/授权确认记录，不能参与混剪。")
        if not ctx.paths.abs(row.get("path")).is_file():
            raise UserFacingError(f"素材文件「{row['title']}」缺失，请重新导入。")
        if float(row.get("duration") or 0) < 0.8:
            raise UserFacingError(f"素材「{row['title']}」不足 0.8 秒，无法参与混剪。")
    total_duration = sum(float(row["duration"]) for row in rows)
    if total_duration < target * 0.45:
        raise UserFacingError(
            f"素材总时长只有 {total_duration:.1f} 秒，不足以剪出 {target:.0f} 秒成片。"
            "请降低目标时长或再添加一条原片。"
        )

    seed = secrets.randbelow(2_000_000_000) + 1
    batch_id = new_id("batch")
    created_at = now_iso()
    preset = remix.PRESETS[preset_key]
    batch_title = title or preset["name"]
    selected_audio: list[dict[str, Any] | None] = [None] * count
    if audio_mode in ("library", "mix"):
        picked = audio_library.pick_batch(ctx, count, seed)
        selected_audio = [audio_library.plan_track(track) for track in picked]
    keep_source_audio = audio_mode in ("original", "mix")
    planned: list[tuple[str, int, dict[str, Any], str]] = []
    for index in range(count):
        variant_id = new_id("var")
        variant_seed = (seed + index * 7919 + 97) % 2_147_483_647
        plan = remix.plan_variant(
            rows,
            preset_key,
            target,
            variant_seed,
            keep_source_audio,
            title,
            audio_mode=audio_mode,
            audio_source=selected_audio[index],
        )
        variant_title = f"{batch_title} · {index + 1:02d}"
        planned.append((variant_id, variant_seed, plan, variant_title))

    job_ids: list[str] = []
    with ctx.db.transaction() as conn:
        conn.execute(
            "INSERT INTO batches(id, account_id, title, preset, target_duration, count, seed, settings_json, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (
                batch_id,
                scope_id,
                batch_title,
                preset_key,
                target,
                count,
                seed,
                dumps(
                    {
                        "keep_audio": keep_source_audio,
                        "audio_mode": audio_mode,
                        "audio_track_ids": [track["id"] for track in selected_audio if track],
                        "title": title,
                        "source_ids": [row["id"] for row in rows],
                        "category_ids": selected_category_ids,
                        "category_names": selected_category_names,
                    }
                ),
                created_at,
            ),
        )
        for variant_id, variant_seed, plan, variant_title in planned:
            conn.execute(
                "INSERT INTO variants(id, batch_id, title, status, seed, plan_json, created_at) VALUES(?,?,?,?,?,?,?)",
                (variant_id, batch_id, variant_title, "queued", variant_seed, dumps(plan), created_at),
            )
            job_id = new_id("job")
            conn.execute(
                "INSERT INTO jobs(id, kind, status, progress, stage, payload, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (job_id, "render", "queued", 0.0, "排队中", dumps({"variant_id": variant_id}), created_at, created_at),
            )
            job_ids.append(job_id)
    for job_id in job_ids:
        ctx.jobs._schedule(job_id)
    return {"batch_id": batch_id, "variant_ids": [item[0] for item in planned], "job_ids": job_ids}


def cancel_batch(ctx: AppContext, batch_id: str) -> int:
    batch = ctx.db.query_one("SELECT id, account_id FROM batches WHERE id=?", (batch_id,))
    if not batch:
        raise UserFacingError("找不到这个生成批次。")
    if str(batch.get("account_id") or "") != str(current_scope_id(ctx) or ""):
        raise UserFacingError("这个生成批次不属于当前账号，请切换到对应账号后再操作。")
    return ctx.jobs.cancel_batch(batch_id)


def delete_variant(ctx: AppContext, variant_id: str) -> None:
    row = ctx.db.query_one(
        "SELECT v.*, b.account_id AS batch_account_id FROM variants v "
        "JOIN batches b ON b.id = v.batch_id WHERE v.id = ?",
        (variant_id,),
    )
    if not row:
        raise UserFacingError("成片不存在或已删除。")
    if str(row.get("batch_account_id") or "") != str(current_scope_id(ctx) or ""):
        raise UserFacingError("这条成片不属于当前账号，请切换到对应账号后再操作。")
    if row["status"] in ("queued", "running"):
        raise UserFacingError("成片正在生成，请先取消该批次，再删除。")
    library.delete_variant_files(ctx, row)
    ctx.db.execute("DELETE FROM variant_exports WHERE variant_id=?", (variant_id,))
    ctx.db.execute("DELETE FROM variants WHERE id=?", (variant_id,))
    remaining = ctx.db.query_one("SELECT COUNT(*) AS n FROM variants WHERE batch_id=?", (row["batch_id"],))
    if remaining and remaining["n"] == 0:
        ctx.db.execute("DELETE FROM batches WHERE id=?", (row["batch_id"],))


def delete_batch(ctx: AppContext, batch_id: str) -> dict[str, Any]:
    """Delete one batch and its cached output files.

    Only the internal copies and their bookkeeping are removed. Material,
    audio tracks and files already exported to the user's export directory
    are deliberately left untouched.
    """
    with exporter._EXPORT_LOCK:
        batch = ctx.db.query_one("SELECT * FROM batches WHERE id=?", (batch_id,))
        if not batch:
            raise UserFacingError("找不到这个生成批次。")
        if str(batch.get("account_id") or "") != str(current_scope_id(ctx) or ""):
            raise UserFacingError("这个生成批次不属于当前账号，请切换到对应账号后再删除。")
        variants = ctx.db.query(
            "SELECT * FROM variants WHERE batch_id=? ORDER BY created_at ASC, id ASC",
            (batch_id,),
        )
        if any(row["status"] in ("queued", "running") for row in variants):
            raise UserFacingError("该批次正在生成，请先取消并等待任务停止后再删除。")

        variant_ids = {str(row["id"]) for row in variants}
        job_ids: list[str] = []
        for job in ctx.db.query("SELECT id, status, payload FROM jobs WHERE kind='render'"):
            payload = loads(job.get("payload"), {})
            if not isinstance(payload, dict) or str(payload.get("variant_id") or "") not in variant_ids:
                continue
            if job["status"] in ("queued", "running"):
                raise UserFacingError("该批次正在生成，请先取消并等待任务停止后再删除。")
            job_ids.append(str(job["id"]))

        for variant in variants:
            library.delete_variant_files(ctx, variant)
        # Also remove leftover files in the batch directory (for example
        # covers or partial files whose database row is already gone).
        remove_tree(ctx.paths.outputs / batch_id)

        with ctx.db.transaction() as conn:
            if job_ids:
                marks = ",".join("?" for _ in job_ids)
                conn.execute(f"DELETE FROM jobs WHERE id IN ({marks})", tuple(job_ids))
            conn.execute(
                "DELETE FROM variant_exports WHERE variant_id IN "
                "(SELECT id FROM variants WHERE batch_id=?)",
                (batch_id,),
            )
            conn.execute("DELETE FROM variants WHERE batch_id=?", (batch_id,))
            conn.execute("DELETE FROM batches WHERE id=?", (batch_id,))
        return {"batch_id": batch_id, "deleted_variants": len(variants)}


def _audio_track_in_active_render(ctx: AppContext, track_id: str) -> bool:
    for variant in ctx.db.query("SELECT plan_json FROM variants WHERE status IN ('queued','running')"):
        plan = loads(variant.get("plan_json"), {})
        source = plan.get("audio_source") if isinstance(plan, dict) else None
        if isinstance(source, dict) and source.get("id") == track_id:
            return True
    return False


def delete_audio_track(ctx: AppContext, track_id: str) -> None:
    track = audio_library.find_track(ctx, track_id)
    if not track:
        raise UserFacingError("音源不存在或已删除。")
    if _audio_track_in_active_render(ctx, track_id):
        raise UserFacingError("这段音源正在参与生成成片，请等待完成或先取消该批次。")
    audio_library.delete_track(ctx, track_id)


def rename_audio_track(ctx: AppContext, track_id: str, new_title: str) -> dict[str, Any]:
    return audio_library.rename_track(ctx, track_id, new_title)


def scan_audio_tracks(ctx: AppContext) -> dict[str, int]:
    return audio_library.scan_audio_dir(ctx)


def import_audio_from_url(ctx: AppContext, url: str, confirmed: bool) -> dict[str, Any]:
    return audio_library.import_from_url(ctx, url, rights_confirmed=confirmed)


def _open_directory(path: Path, label: str) -> None:
    try:
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif os.name == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception as exc:
        raise UserFacingError(f"无法打开{label}，请手动前往：\n{path}", str(exc)) from exc


def open_output_folder(ctx: AppContext) -> None:
    ctx.paths.outputs.mkdir(parents=True, exist_ok=True)
    _open_directory(ctx.paths.outputs, "输出文件夹")


def open_export_folder(ctx: AppContext) -> None:
    export_dir = exporter.get_export_dir(ctx)
    if not export_dir:
        raise UserFacingError("还没有设置导出目录，请先设置后再打开。")
    path = Path(export_dir)
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise UserFacingError(f"无法打开导出目录：{path}。请检查磁盘是否可用。", str(exc)) from exc
    _open_directory(path, "导出文件夹")


def set_export_dir(ctx: AppContext, raw: str) -> str:
    return exporter.set_export_dir(ctx, raw)


def export_batch(ctx: AppContext, batch_id: str) -> dict[str, Any]:
    batch = ctx.db.query_one("SELECT * FROM batches WHERE id=?", (batch_id,))
    if not batch:
        raise UserFacingError("找不到这个生成批次。")
    if str(batch.get("account_id") or "") != str(current_scope_id(ctx) or ""):
        raise UserFacingError("这个生成批次不属于当前账号，请切换到对应账号后再导出。")
    return exporter.export_batch(ctx, batch)
