from __future__ import annotations

import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Any

from . import media
from .utils import (
    UserFacingError,
    clean_text,
    dumps,
    loads,
    new_id,
    now_iso,
    remove_tree,
    safe_unlink,
    sanitize_filename,
    sha256_file,
)

ALLOWED_VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
MAX_LOCAL_DURATION = 3600.0
MIN_LOCAL_DURATION = 0.8


def import_local_file(
    ctx,
    temp_path: Path,
    filename: str,
    *,
    kind: str = "local",
    title: str | None = None,
    rights_confirmed: bool = True,
    meta: dict[str, Any] | None = None,
    account_id: str | None = None,
) -> dict[str, Any]:
    if not rights_confirmed:
        raise UserFacingError("请先勾选原创/授权确认，再导入素材。")
    if not ctx.env.ffprobe:
        safe_unlink(temp_path)
        raise UserFacingError("未检测到 ffprobe，无法读取视频信息。请先安装 ffmpeg。")
    if not temp_path.is_file():
        raise UserFacingError("没有收到上传文件，请重试。")
    original_name = sanitize_filename(Path(filename).name, "原片.mp4", 120)
    ext = Path(original_name).suffix.lower()
    if ext not in ALLOWED_VIDEO_EXTENSIONS:
        safe_unlink(temp_path)
        raise UserFacingError("仅支持 MP4、MOV、MKV、WebM、M4V、AVI 视频文件。")
    source_id = new_id("src")
    final_dir = ctx.paths.library / source_id
    final_path = final_dir / f"original{ext}"
    thumb_path = ctx.paths.thumbs / f"{source_id}.jpg"
    try:
        info = media.probe_media(ctx.env.ffprobe, temp_path)
        if info["duration"] < MIN_LOCAL_DURATION:
            raise UserFacingError("这段素材不足 0.8 秒，无法参与混剪。")
        if info["duration"] > MAX_LOCAL_DURATION:
            raise UserFacingError("单条素材超过 60 分钟，请先截取需要的片段再导入。")
        final_dir.mkdir(parents=True, exist_ok=True)
        os.replace(temp_path, final_path)
        thumb_ok = media.make_thumbnail(ctx.env.ffmpeg or "", final_path, thumb_path, info["duration"])
        digest = sha256_file(final_path)
        display_title = clean_text(title or Path(original_name).stem, 60) or "本地原片"
        metadata = {
            "original_filename": original_name,
            "source": "demo_generated" if kind == "demo" else "local_upload",
            "watermark_free_source": kind == "demo",
        }
        if meta:
            metadata.update(meta)
        now = now_iso()
        ctx.db.execute(
            "INSERT INTO sources(id, title, kind, origin_url, platform_id, uploader, account_id, local_name, path, thumb_path, "
            "duration, width, height, fps, has_audio, filesize, sha256, status, error, rights_confirmed_at, created_at, meta_json) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                source_id,
                display_title,
                kind,
                None,
                None,
                None,
                account_id,
                original_name,
                ctx.paths.rel(final_path),
                ctx.paths.rel(thumb_path) if thumb_ok else "",
                info["duration"],
                info["width"],
                info["height"],
                info["fps"],
                1 if info["has_audio"] else 0,
                info["filesize"],
                digest,
                "ready",
                None,
                now,
                now,
                dumps(metadata),
            ),
        )
        return ctx.db.query_one("SELECT * FROM sources WHERE id = ?", (source_id,))  # type: ignore[return-value]
    except Exception:
        remove_tree(final_dir)
        safe_unlink(thumb_path)
        safe_unlink(temp_path)
        raise


def _demo_manifest(ctx) -> list[dict[str, Any]]:
    manifest_path = ctx.paths.demo_clips / "demo.json"
    if manifest_path.is_file():
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except (OSError, ValueError):
            pass
    return []


def demo_available(ctx) -> bool:
    return bool(_demo_manifest(ctx)) or any(ctx.paths.demo_clips.glob("*.mp4"))


def import_demo(ctx, account_id: str | None = None) -> dict[str, Any]:
    manifest = _demo_manifest(ctx)
    if not manifest:
        raise UserFacingError("示例素材未安装。请确认 demo/clips 目录完整。")
    existing_keys: set[str] = set()
    for row in ctx.db.query(
        "SELECT meta_json FROM sources WHERE kind='demo' AND account_id IS ?",
        (account_id,),
    ):
        meta = loads(row.get("meta_json"), {})
        if isinstance(meta, dict) and meta.get("demo_key"):
            existing_keys.add(str(meta["demo_key"]))
    added = 0
    skipped = 0
    for item in manifest:
        key = str(item.get("key") or Path(item.get("file") or "").stem)
        if key in existing_keys:
            skipped += 1
            continue
        clip = ctx.paths.demo_clips / str(item.get("file") or "")
        if not clip.is_file():
            continue
        staging = ctx.paths.tmp / f"demo_{key}_{uuid.uuid4().hex[:6]}{clip.suffix}"
        staging.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(clip, staging)
        try:
            import_local_file(
                ctx,
                staging,
                clip.name,
                kind="demo",
                title=str(item.get("title") or key),
                rights_confirmed=True,
                meta={"demo_key": key, "demo_label": item.get("subtitle") or "合成演示素材"},
                account_id=account_id,
            )
            existing_keys.add(key)
            added += 1
        except Exception:
            safe_unlink(staging)
            raise
    return {"added": added, "skipped": skipped}


def delete_source_files(ctx, source: dict[str, Any]) -> None:
    source_dir = ctx.paths.library / source["id"]
    remove_tree(source_dir)
    if source.get("thumb_path"):
        safe_unlink(ctx.paths.abs(source["thumb_path"]))


def delete_variant_files(ctx, variant: dict[str, Any]) -> None:
    if variant.get("path"):
        video_path = ctx.paths.abs(variant["path"])
        safe_unlink(video_path)
        safe_unlink(video_path.with_suffix(".manifest.json"))
    if variant.get("cover_path"):
        safe_unlink(ctx.paths.abs(variant["cover_path"]))
    batch_dir = ctx.paths.outputs / variant["batch_id"]
    try:
        if batch_dir.is_dir() and not any(batch_dir.iterdir()):
            batch_dir.rmdir()
    except OSError:
        pass
