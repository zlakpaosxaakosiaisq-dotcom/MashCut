"""Output naming and one-click export to a user-chosen disk directory.

The user-facing rule is::

    <导出目录>/<款号文件夹>/<tiktok账户>_<时间戳>.mp4

``款号`` is the style category recorded on the batch when it was generated
(falling back to ``未分类``), ``tiktok账户`` is the handle the batch belongs to
and ``时间戳`` is the local finish time of that video formatted as
``YYYYMMDD_HHMMSS``.  Videos that finish in the same second get consecutive
seconds so every file has a unique, readable timestamp.

The internal working copies under ``data/outputs/<batch_id>/`` keep their
stable ids; only downloads and exports use the readable rule above.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .utils import (
    UserFacingError,
    loads,
    now_iso,
    safe_unlink,
    sanitize_filename,
    sha256_file,
)

LOG = logging.getLogger("mashcut")

SETTING_EXPORT_DIR = "export_dir"
DEFAULT_STYLE_FOLDER = "未分类"
REPORT_SUFFIX = "-剪辑报告.json"
VIDEO_SUFFIX = ".mp4"
TIMESTAMP_FORMAT = "%Y%m%d_%H%M%S"

# Names Windows refuses to use as a file or folder even with an extension.
_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}

_EXPORT_LOCK = threading.RLock()


# ---------- naming helpers ----------
def safe_name_segment(value: Any, fallback: str, limit: int = 60) -> str:
    """Make one path segment safe on Windows, macOS and Linux."""
    text = sanitize_filename(str(value or ""), fallback, limit)
    text = text.strip(" .").lstrip(" .")
    if not text:
        text = fallback
    if text.split(".")[0].upper() in _RESERVED_NAMES:
        text = f"_{text}"
    return text[:limit].rstrip(" .") or fallback


def _as_local(value: Any) -> datetime:
    text = str(value or "").strip()
    if text:
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            return moment.astimezone()
        except (ValueError, OverflowError):
            pass
    return datetime.now().astimezone()


def _account_name(ctx, batch_row: dict[str, Any]) -> str:
    account_id = str(batch_row.get("account_id") or "")
    handle = ""
    if account_id:
        row = ctx.db.query_one("SELECT handle FROM accounts WHERE id = ?", (account_id,))
        if row:
            handle = str(row.get("handle") or "")
    return safe_name_segment(handle, "account", 30)


def style_folder_for_batch(ctx, batch_row: dict[str, Any]) -> str:
    """Return the 款号 folder name recorded on a batch (or 未分类)."""
    settings = loads(batch_row.get("settings_json"), {})
    if not isinstance(settings, dict):
        settings = {}
    names = [str(name or "").strip() for name in (settings.get("category_names") or [])]
    names = [name for name in names if name]
    if not names:
        ids = [str(item) for item in (settings.get("category_ids") or []) if str(item)]
        if ids:
            if ids[0] == "uncategorized":
                names = [DEFAULT_STYLE_FOLDER]
            else:
                category = ctx.db.query_one("SELECT name FROM categories WHERE id = ?", (ids[0],))
                if category and category.get("name"):
                    names = [str(category["name"])]
    if len(names) > 1:
        # Older versions allowed multi-select. Keep every style visible in one
        # readable folder name instead of silently picking only the first.
        joined = "、".join(names[:3])
        return safe_name_segment(joined, DEFAULT_STYLE_FOLDER, 48)
    return safe_name_segment(names[0] if names else DEFAULT_STYLE_FOLDER, DEFAULT_STYLE_FOLDER, 48)


def _ordered_done_rows(ctx, batch_id: str) -> list[dict[str, Any]]:
    return ctx.db.query(
        "SELECT id, title, finished_at, created_at FROM variants "
        "WHERE batch_id = ? AND status = 'done' "
        "ORDER BY COALESCE(finished_at, created_at) ASC, title ASC, id ASC",
        (batch_id,),
    )


def batch_base_names(ctx, batch_row: dict[str, Any]) -> dict[str, str]:
    """Map each finished variant of a batch to ``账户_时间戳`` (no extension).

    The timestamp is the local finish time.  If several videos finish within
    the same second their timestamps are nudged forward one second at a time,
    which keeps every name inside the documented ``账户_时间戳`` shape.
    """
    handle = _account_name(ctx, batch_row)
    names: dict[str, str] = {}
    previous: datetime | None = None
    for row in _ordered_done_rows(ctx, str(batch_row["id"])):
        moment = _as_local(row.get("finished_at") or row.get("created_at")).replace(microsecond=0)
        if previous is not None and moment <= previous:
            moment = previous + timedelta(seconds=1)
        previous = moment
        names[str(row["id"])] = f"{handle}_{moment.strftime(TIMESTAMP_FORMAT)}"
    return names


def bump_timestamp(base: str, seconds: int) -> str:
    """Return ``base`` with its trailing timestamp moved forward."""
    if seconds <= 0:
        return base
    try:
        handle, date_part, time_part = base.rsplit("_", 2)
        moment = datetime.strptime(date_part + time_part, "%Y%m%d%H%M%S") + timedelta(seconds=seconds)
        return f"{handle}_{moment.strftime(TIMESTAMP_FORMAT)}"
    except (ValueError, OverflowError):
        return f"{base}_{seconds}"


def output_basename(ctx, variant_row: dict[str, Any]) -> str:
    """Return the canonical basename for one finished variant.

    A previous export record wins so the card download and the exported file
    keep exactly the same name, even when the exporter had to move the
    timestamp to avoid overwriting an unrelated file.
    """
    variant_id = str(variant_row.get("id") or "")
    record = ctx.db.query_one(
        "SELECT filename FROM variant_exports WHERE variant_id = ?", (variant_id,)
    )
    if record and record.get("filename"):
        return Path(str(record["filename"])).stem
    batch_id = str(variant_row.get("batch_id") or "")
    if batch_id:
        batch = ctx.db.query_one("SELECT * FROM batches WHERE id = ?", (batch_id,))
        if batch:
            base = batch_base_names(ctx, batch).get(variant_id)
            if base:
                return base
            handle = _account_name(ctx, batch)
            moment = _as_local(variant_row.get("finished_at") or variant_row.get("created_at"))
            return f"{handle}_{moment.strftime(TIMESTAMP_FORMAT)}"
    moment = _as_local(variant_row.get("finished_at") or variant_row.get("created_at"))
    return f"account_{moment.strftime(TIMESTAMP_FORMAT)}"


def download_filename(ctx, variant_row: dict[str, Any]) -> str:
    return f"{output_basename(ctx, variant_row)}{VIDEO_SUFFIX}"


def report_filename(ctx, variant_row: dict[str, Any]) -> str:
    return f"{output_basename(ctx, variant_row)}{REPORT_SUFFIX}"


# ---------- export directory setting ----------
def get_export_dir(ctx) -> str:
    return (ctx.db.get_setting(SETTING_EXPORT_DIR, "") or "").strip()


def normalize_export_dir(raw: Any) -> str:
    text = str(raw or "").strip().strip('"').strip("'").strip()
    if not text:
        raise UserFacingError("请填写导出目录的完整磁盘路径，例如 D:\\MashCut导出。")
    if "\x00" in text:
        raise UserFacingError("导出目录路径包含无效字符。")
    text = os.path.expandvars(os.path.expanduser(text))
    candidate = Path(text)
    if not candidate.is_absolute():
        raise UserFacingError("导出目录需要是完整的磁盘路径，例如 D:\\MashCut导出。")
    try:
        path = candidate.resolve(strict=False)
    except OSError as exc:
        raise UserFacingError("导出目录路径无效，请检查后重试。", str(exc)) from exc
    if path.exists() and not path.is_dir():
        raise UserFacingError("导出目录指向的是一个文件，请改为文件夹路径。")
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise UserFacingError(
            f"无法创建导出目录：{path}。请检查磁盘是否可用、路径是否正确。", str(exc)
        ) from exc
    probe = path / f".mashcut_write_test_{uuid.uuid4().hex[:10]}"
    try:
        with probe.open("wb") as handle:
            handle.write(b"mashcut")
    except OSError as exc:
        raise UserFacingError(
            f"导出目录不可写：{path}。请更换一个有写入权限的文件夹。", str(exc)
        ) from exc
    finally:
        safe_unlink(probe)
    return str(path)


def set_export_dir(ctx, raw: Any) -> str:
    path = normalize_export_dir(raw)
    ctx.db.set_setting(SETTING_EXPORT_DIR, path)
    return path


def _same_path(first: Path | str, second: Path | str) -> bool:
    try:
        left = os.path.normcase(os.path.abspath(str(first)))
        right = os.path.normcase(os.path.abspath(str(second)))
    except (OSError, ValueError):
        return False
    return left == right


_PICK_DIRECTORY_SCRIPT = "\n".join(
    [
        "import os, sys",
        "import tkinter as tk",
        "from tkinter import filedialog",
        "root = tk.Tk()",
        "root.withdraw()",
        "try:",
        "    root.attributes('-topmost', True)",
        "except Exception:",
        "    pass",
        "root.update_idletasks()",
        "initial = os.environ.get('MASHCUT_PICK_INITIAL') or None",
        "chosen = filedialog.askdirectory(parent=root, title='选择 MashCut 导出目录', initialdir=initial, mustexist=False)",
        "sys.stdout.buffer.write((chosen or '').encode('utf-8'))",
        "sys.stdout.buffer.flush()",
        "root.destroy()",
    ]
)


def pick_directory(initial: str = "") -> str:
    """Open the native folder picker on the machine running MashCut.

    Tk must be created and destroyed on one thread, while the HTTP server runs
    every request on its own thread.  A short-lived child process therefore
    owns the dialog; the request thread only waits for its answer.
    """
    if os.name != "nt":
        raise UserFacingError("当前系统无法在此打开文件夹选择框，请直接粘贴目录路径。")
    initial_dir = ""
    if initial:
        candidate = Path(os.path.expandvars(os.path.expanduser(str(initial).strip().strip('"'))))
        try:
            if candidate.is_dir():
                initial_dir = str(candidate)
            elif candidate.parent.is_dir():
                initial_dir = str(candidate.parent)
        except OSError:
            initial_dir = ""
    env = dict(os.environ)
    env["MASHCUT_PICK_INITIAL"] = initial_dir
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    try:
        completed = subprocess.run(
            [sys.executable, "-c", _PICK_DIRECTORY_SCRIPT],
            capture_output=True,
            env=env,
            timeout=900,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise UserFacingError("文件夹选择框等待超时，请重试或直接粘贴目录路径。", str(exc)) from exc
    except OSError as exc:
        raise UserFacingError("无法打开系统文件夹选择框，请直接粘贴目录路径。", str(exc)) from exc
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise UserFacingError("无法打开系统文件夹选择框，请直接粘贴目录路径。", detail)
    return completed.stdout.decode("utf-8", errors="replace").strip()


# ---------- exporting ----------
def export_batch(ctx, batch_row: dict[str, Any]) -> dict[str, Any]:
    """Copy every finished video of a batch into ``<导出目录>/<款号>/``.

    Files are copied byte for byte (the same MP4 a card download returns) via
    a temporary file in the destination folder, so an interrupted export never
    leaves a half-written video under the final name.  Re-exporting the same
    batch overwrites its own previous copies instead of piling up duplicates.
    """
    batch_id = str(batch_row["id"])
    with _EXPORT_LOCK:
        export_dir = get_export_dir(ctx)
        if not export_dir:
            raise UserFacingError("还没有设置导出目录，请先设置后再导出。")
        root = Path(export_dir)
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise UserFacingError(
                f"导出目录不可用：{export_dir}。请检查磁盘是否已连接、路径是否可写。", str(exc)
            ) from exc
        if not root.is_dir():
            raise UserFacingError(f"导出目录不可用：{export_dir}。请重新设置导出目录。")

        all_rows = ctx.db.query(
            "SELECT id, title, status, path FROM variants WHERE batch_id = ? "
            "ORDER BY title ASC, id ASC",
            (batch_id,),
        )
        done_rows = [row for row in all_rows if row.get("status") == "done"]
        if not done_rows:
            raise UserFacingError("该批次还没有可导出的成片，请等生成完成后再导出。")
        names = batch_base_names(ctx, batch_row)
        handle = _account_name(ctx, batch_row)
        style_folder = style_folder_for_batch(ctx, batch_row)
        target_dir = root / style_folder
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise UserFacingError(
                f"无法创建款号文件夹：{target_dir}。请检查磁盘空间和目录权限。", str(exc)
            ) from exc

        # Keep the result order aligned with the timestamp order in the batch.
        ordered = sorted(
            done_rows,
            key=lambda row: list(names).index(str(row["id"])) if str(row["id"]) in names else len(names),
        )
        exported: list[dict[str, Any]] = []
        for row in ordered:
            variant_id = str(row["id"])
            title = str(row.get("title") or variant_id)
            if not row.get("path"):
                raise UserFacingError(f"成片「{title}」缺少文件，无法导出。请重新生成后再试。")
            source = ctx.paths.abs(row["path"])
            if not source.is_file():
                raise UserFacingError(f"成片「{title}」的文件不存在，无法导出。请重新生成后再试。")
            base = names.get(variant_id) or output_basename(ctx, {**row, "batch_id": batch_id})
            record = ctx.db.query_one(
                "SELECT * FROM variant_exports WHERE variant_id = ?", (variant_id,)
            )
            preferred: Path | None = None
            if (
                record
                and record.get("filename")
                and str(record.get("style_folder") or "") == style_folder
                and _same_path(str(record.get("export_dir") or ""), root)
            ):
                preferred = target_dir / str(record["filename"])
            if preferred is not None:
                target = preferred
            else:
                target = target_dir / f"{base}{VIDEO_SUFFIX}"
                bump = 0
                while target.exists():
                    bump += 1
                    if bump > 86_400:
                        raise UserFacingError("导出目录里同名文件过多，请清理后重试。")
                    target = target_dir / f"{bump_timestamp(base, bump)}{VIDEO_SUFFIX}"
            temporary = target_dir / f".{target.name}.{uuid.uuid4().hex[:10]}.tmp"
            try:
                shutil.copyfile(source, temporary)
                os.replace(temporary, target)
            except OSError as exc:
                safe_unlink(temporary)
                LOG.warning("Export failed for %s -> %s: %s", source, target, exc)
                raise UserFacingError(
                    f"导出「{target.name}」失败。请检查磁盘空间、文件是否被占用以及目录写入权限。",
                    str(exc),
                ) from exc
            filesize = target.stat().st_size
            digest = sha256_file(target)
            ctx.db.execute(
                "INSERT INTO variant_exports(variant_id, export_dir, style_folder, filename, filesize, sha256, exported_at) "
                "VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(variant_id) DO UPDATE SET export_dir=excluded.export_dir, "
                "style_folder=excluded.style_folder, filename=excluded.filename, "
                "filesize=excluded.filesize, sha256=excluded.sha256, exported_at=excluded.exported_at",
                (variant_id, str(root), style_folder, target.name, filesize, digest, now_iso()),
            )
            exported.append(
                {
                    "variant_id": variant_id,
                    "title": title,
                    "filename": target.name,
                    "relative_path": f"{style_folder}/{target.name}",
                    "path": str(target),
                    "filesize": filesize,
                    "sha256": digest,
                }
            )
        return {
            "export_dir": str(root),
            "style_folder": style_folder,
            "account": handle,
            "directory": str(target_dir),
            "count": len(exported),
            "not_ready": len(all_rows) - len(done_rows),
            "files": exported,
        }
