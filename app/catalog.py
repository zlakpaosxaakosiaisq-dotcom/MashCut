"""Material discovery and style categories.

This module keeps the URL-scanning and category rules independent from the
HTTP layer.  A discovery is a short-lived selection surface: the user reads
up to 50 recent video IDs, chooses the ones they own, and only then saves
them as ordinary URL sources in the material library.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from .downloader import DownloadError, normalize_handle, normalize_tiktok_url
from .utils import UserFacingError, clean_text, loads, new_id, now_iso

LOG = logging.getLogger("mashcut")

MAX_DISCOVERY_VIDEOS = 50
MAX_CATEGORY_NAME = 20
MAX_CATEGORIES = 60
MAX_SCAN_INPUT = 24_000

VIDEO_ID_RE = re.compile(r"^\d{6,25}$")
VIDEO_PATH_ID_RE = re.compile(r"/(?:video|v)/(\d{6,25})(?:\.html)?(?:/|$)")
URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>'\"]+", re.IGNORECASE)
PROFILE_PATH_RE = re.compile(r"^/@([^/]+)/?$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
CATEGORY_COLORS = ("#c8ff4d", "#65d9d0", "#ff8a66", "#b9a4ff", "#6bb8ff", "#ffd166")


@dataclass
class ScanInput:
    """Normalized parts of a URL / video-ID paste."""

    profiles: list[tuple[str, str]] = field(default_factory=list)
    video_urls: list[str] = field(default_factory=list)
    raw_ids: list[str] = field(default_factory=list)


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def canonical_profile_url(handle: str) -> str:
    return f"https://www.tiktok.com/@{handle}"


def canonical_video_url(handle: str, video_id: str) -> str:
    return f"https://www.tiktok.com/@{handle}/video/{video_id}"


def extract_video_id(url: str) -> str:
    try:
        path = urlsplit(url).path
    except ValueError:
        return ""
    match = VIDEO_PATH_ID_RE.search(path + "/")
    return match.group(1) if match else ""


def profile_from_url(url: str) -> tuple[str, str] | None:
    try:
        path = urlsplit(url).path
    except ValueError:
        return None
    match = PROFILE_PATH_RE.fullmatch(path)
    if not match:
        return None
    try:
        handle = normalize_handle(match.group(1))
    except DownloadError as exc:
        raise UserFacingError(exc.message) from exc
    return handle, canonical_profile_url(handle)


def parse_scan_input(text: str, default_handle: str = "") -> ScanInput:
    """Parse a profile URL, a mix of video URLs, or bare numeric video IDs.

    Profile URLs are kept separate because they trigger a playlist read; video
    URLs and IDs are already enough to build a selection list.  When the input
    is empty, ``default_handle`` (the bound account) selects that account's
    own profile so an empty paste box reads the current account by default.
    """
    value = (text or "").strip()
    if not value:
        handle = normalize_handle(default_handle or "") if default_handle else ""
        if handle:
            return ScanInput(profiles=[(handle, canonical_profile_url(handle))])
        raise UserFacingError("请粘贴 TikTok 账号主页、视频链接或视频 ID。")
    if len(value) > MAX_SCAN_INPUT:
        raise UserFacingError("粘贴内容过长，请一次最多读取 50 条视频。")

    found_urls = URL_IN_TEXT_RE.findall(value)
    remainder = URL_IN_TEXT_RE.sub(" ", value)
    profiles: list[tuple[str, str]] = []
    video_urls: list[str] = []
    raw_ids: list[str] = []

    for token in re.split(r"[\s,;，；、]+", remainder):
        token = token.strip("<>\"'()[]{}")
        if not token:
            continue
        if VIDEO_ID_RE.fullmatch(token):
            raw_ids.append(token)
            continue
        if token.startswith("@"):
            try:
                handle = normalize_handle(token)
            except DownloadError as exc:
                raise UserFacingError(exc.message) from exc
            profiles.append((handle, canonical_profile_url(handle)))
            continue
        if "tiktok.com" in token.lower():
            found_urls.append(token)
            continue
        preview = clean_text(token, 30)
        raise UserFacingError(
            f"无法识别“{preview}”。请粘贴账号主页链接、视频链接，或纯数字视频 ID；每行一条。"
        )

    for raw in found_urls:
        try:
            url = normalize_tiktok_url(raw)
        except DownloadError as exc:
            raise UserFacingError(exc.message) from exc
        profile = profile_from_url(url)
        if profile:
            profiles.append(profile)
        else:
            video_urls.append(url)

    # Preserve order while removing duplicates.
    unique_profiles: list[tuple[str, str]] = []
    seen_profiles: set[str] = set()
    for handle, url in profiles:
        key = handle.lower()
        if key not in seen_profiles:
            seen_profiles.add(key)
            unique_profiles.append((handle, url))

    unique_urls: list[str] = []
    seen_urls: set[str] = set()
    for url in video_urls:
        if url not in seen_urls:
            seen_urls.add(url)
            unique_urls.append(url)

    unique_ids: list[str] = []
    seen_ids: set[str] = set()
    for video_id in raw_ids:
        if video_id not in seen_ids:
            seen_ids.add(video_id)
            unique_ids.append(video_id)

    if unique_profiles and (len(unique_profiles) > 1 or unique_urls or unique_ids):
        raise UserFacingError(
            "读取账号主页时一次只处理一个主页；视频链接或视频 ID 请单独粘贴。"
        )
    if not unique_profiles and not unique_urls and not unique_ids:
        raise UserFacingError("没有识别到 TikTok 账号主页、视频链接或视频 ID。")
    if len(unique_urls) + len(unique_ids) > MAX_DISCOVERY_VIDEOS:
        raise UserFacingError(f"一次最多读取 {MAX_DISCOVERY_VIDEOS} 条视频，请删减后再试。")
    return ScanInput(profiles=unique_profiles, video_urls=unique_urls, raw_ids=unique_ids)


def _scan_error(detail: str) -> DownloadError:
    lowered = (detail or "").lower()
    if any(word in lowered for word in ("private", "login", "sign in", "cookies", "captcha", "verify")):
        return DownloadError(
            "这个主页需要登录或验证，无法读取视频列表。请确认主页公开，或改用视频链接 / 视频 ID。"
        )
    if any(word in lowered for word in ("timed out", "timeout", "network", "unable to download webpage", "connection")):
        return DownloadError("连接 TikTok 超时，请检查网络后重试。")
    if any(word in lowered for word in ("unable to extract", "user info", "empty media", "no video")):
        return DownloadError(
            "没有读取到这个主页的视频。请确认主页链接正确且视频公开，或改用视频链接 / 视频 ID。"
        )
    return DownloadError(
        "读取账号主页失败。请稍后重试，或改用视频链接 / 视频 ID 一次粘贴最多 50 条。"
    )


def list_profile_videos(ctx, handle: str, limit: int = MAX_DISCOVERY_VIDEOS) -> list[dict[str, Any]]:
    """Read the most recent videos from a bound account's profile URL."""
    if not ctx.env.ytdlp:
        raise DownloadError("未检测到 yt-dlp，无法读取账号主页。请安装后重启，或改用本地原片导入。")
    limit = max(1, min(MAX_DISCOVERY_VIDEOS, int(limit)))
    url = canonical_profile_url(handle)
    command = [
        *ctx.env.ytdlp,
        "--ignore-config",
        "--no-warnings",
        "--flat-playlist",
        "--playlist-end",
        str(limit),
        "--skip-download",
        "--dump-single-json",
        url,
    ]
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            creationflags=_creation_flags(),
        )
    except subprocess.TimeoutExpired as exc:
        raise DownloadError("读取账号主页超时，请检查网络后重试。", str(exc)) from exc
    except OSError as exc:
        raise DownloadError("无法启动 yt-dlp，请检查安装是否完整。", str(exc)) from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()[-1200:]
        LOG.warning("yt-dlp profile scan failed: %s", detail)
        raise _scan_error(detail)
    try:
        payload = json.loads(completed.stdout)
    except ValueError as exc:
        LOG.warning("yt-dlp profile JSON parse failed: %s", (completed.stdout or "")[:300])
        raise DownloadError("TikTok 返回了无法解析的主页信息，请稍后重试。", str(exc)) from exc
    if not isinstance(payload, dict):
        raise DownloadError("TikTok 返回了无法解析的主页信息，请稍后重试。")

    raw_entries = payload.get("entries")
    if raw_entries is None:
        # Some extractors collapse a one-video profile to a single info dict.
        raw_entries = [payload] if payload.get("id") else []
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in list(raw_entries)[:limit]:
        if not isinstance(raw, dict):
            continue
        video_id = str(raw.get("id") or "")
        if not VIDEO_ID_RE.fullmatch(video_id):
            video_id = extract_video_id(str(raw.get("webpage_url") or raw.get("url") or ""))
        if not video_id or video_id in seen:
            continue
        seen.add(video_id)
        try:
            duration = float(raw.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0.0
        entries.append(
            {
                "video_id": video_id,
                "url": canonical_video_url(handle, video_id),
                "title": clean_text(str(raw.get("title") or raw.get("description") or ""), 90),
                "duration": round(duration, 2) if duration > 0 else None,
                "uploader": handle,
            }
        )
        if len(entries) >= limit:
            break
    if not entries:
        raise DownloadError(
            "没有读取到可展示的视频 ID。请确认主页公开且包含视频，或改用视频链接 / 视频 ID。"
        )
    return entries


# ---------- style categories ----------
def _category_public(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "account_id": row.get("account_id"),
        "name": row["name"],
        "color": row.get("color") or CATEGORY_COLORS[0],
        "created_at": row["created_at"],
        "source_count": int(row.get("source_count") or 0),
        "ready_count": int(row.get("ready_count") or 0),
        "duration": round(float(row.get("duration") or 0), 2),
    }


def list_categories(ctx, account_id: str | None = None) -> list[dict[str, Any]]:
    rows = ctx.db.query(
        "SELECT c.*, "
        "(SELECT COUNT(*) FROM sources s WHERE s.category_id = c.id AND s.account_id IS c.account_id) AS source_count, "
        "(SELECT COUNT(*) FROM sources s WHERE s.category_id = c.id AND s.account_id IS c.account_id AND s.status = 'ready') AS ready_count, "
        "(SELECT COALESCE(SUM(s.duration), 0) FROM sources s WHERE s.category_id = c.id AND s.account_id IS c.account_id AND s.status = 'ready') AS duration "
        "FROM categories c WHERE c.account_id IS ? ORDER BY c.created_at ASC, c.rowid ASC",
        (account_id,),
    )
    return [_category_public(row) for row in rows]


def get_category(ctx, category_id: str, account_id: str | None = None) -> dict[str, Any] | None:
    row = ctx.db.query_one(
        "SELECT c.*, "
        "(SELECT COUNT(*) FROM sources s WHERE s.category_id = c.id AND s.account_id IS c.account_id) AS source_count, "
        "(SELECT COUNT(*) FROM sources s WHERE s.category_id = c.id AND s.account_id IS c.account_id AND s.status = 'ready') AS ready_count, "
        "(SELECT COALESCE(SUM(s.duration), 0) FROM sources s WHERE s.category_id = c.id AND s.account_id IS c.account_id AND s.status = 'ready') AS duration "
        "FROM categories c WHERE c.id = ? AND c.account_id IS ?",
        (category_id, account_id),
    )
    return _category_public(row) if row else None


def _category_name(raw: str) -> str:
    name = clean_text(str(raw or ""), MAX_CATEGORY_NAME + 1)
    if not name:
        raise UserFacingError("请填写款式分类名称。")
    if len(name) > MAX_CATEGORY_NAME:
        raise UserFacingError(f"款式分类名称最多 {MAX_CATEGORY_NAME} 个字符。")
    return name


def _category_color(raw: str, fallback: str) -> str:
    color = str(raw or "").strip()
    if not color:
        return fallback
    if not COLOR_RE.fullmatch(color):
        raise UserFacingError("款式分类颜色格式不正确，请重新选择颜色。")
    return color.lower()


def _ensure_unique_category_name(
    ctx,
    name: str,
    exclude_id: str = "",
    account_id: str | None = None,
) -> None:
    row = ctx.db.query_one(
        "SELECT id FROM categories WHERE account_id IS ? AND name = ? COLLATE NOCASE AND id != ?",
        (account_id, name, exclude_id),
    )
    if row:
        raise UserFacingError(f"款式分类「{name}」已经存在，换一个名称吧。")


def create_category(ctx, name: str, color: str = "", account_id: str | None = None) -> dict[str, Any]:
    name = _category_name(name)
    _ensure_unique_category_name(ctx, name, account_id=account_id)
    total = ctx.db.query_one("SELECT COUNT(*) AS n FROM categories WHERE account_id IS ?", (account_id,))
    count = int(total["n"]) if total else 0
    if count >= MAX_CATEGORIES:
        raise UserFacingError(f"最多可以创建 {MAX_CATEGORIES} 个款式分类，请先删除不用的分类。")
    color = _category_color(color, CATEGORY_COLORS[count % len(CATEGORY_COLORS)])
    category_id = new_id("cat")
    try:
        ctx.db.execute(
            "INSERT INTO categories(id, account_id, name, color, created_at) VALUES(?,?,?,?,?)",
            (category_id, account_id, name, color, now_iso()),
        )
    except Exception as exc:
        if "UNIQUE" in str(exc).upper():
            raise UserFacingError(f"款式分类「{name}」已经存在，换一个名称吧。") from exc
        raise
    return get_category(ctx, category_id, account_id)  # type: ignore[return-value]


def update_category(
    ctx,
    category_id: str,
    name: str | None = None,
    color: str | None = None,
    account_id: str | None = None,
) -> dict[str, Any]:
    current = get_category(ctx, category_id, account_id)
    if not current:
        raise UserFacingError("款式分类不存在或已删除，请刷新页面后重试。")
    next_name = _category_name(name if name is not None else current["name"])
    _ensure_unique_category_name(ctx, next_name, category_id, account_id)
    next_color = _category_color(color if color is not None else current["color"], current["color"])
    ctx.db.execute(
        "UPDATE categories SET name = ?, color = ? WHERE id = ?",
        (next_name, next_color, category_id),
    )
    return get_category(ctx, category_id, account_id)  # type: ignore[return-value]


def delete_category(ctx, category_id: str, account_id: str | None = None) -> int:
    if not get_category(ctx, category_id, account_id):
        raise UserFacingError("款式分类不存在或已删除，请刷新页面后重试。")
    with ctx.db.transaction() as conn:
        changed = conn.execute(
            "UPDATE sources SET category_id = NULL WHERE category_id = ?",
            (category_id,),
        ).rowcount
        conn.execute("DELETE FROM categories WHERE id = ?", (category_id,))
    return int(changed or 0)


def set_source_category(
    ctx,
    source_id: str,
    category_id: str,
    account_id: str | None = None,
) -> dict[str, Any]:
    source = ctx.db.query_one(
        "SELECT id FROM sources WHERE id = ? AND account_id IS ?",
        (source_id, account_id),
    )
    if not source:
        raise UserFacingError("素材不存在或已删除，请刷新页面后重试。")
    category_id = str(category_id or "").strip()
    if category_id and not get_category(ctx, category_id, account_id):
        raise UserFacingError("所选款式分类不存在或已删除，请刷新页面后重试。")
    ctx.db.execute(
        "UPDATE sources SET category_id = ? WHERE id = ?",
        (category_id or None, source_id),
    )
    return {"source_id": source_id, "category_id": category_id or None}


def set_sources_category(
    ctx,
    source_ids: list[str] | tuple[str, ...],
    category_id: str,
    account_id: str | None = None,
) -> dict[str, Any]:
    """Move several sources of the current account into one category at once.

    The whole selection is validated before anything is written: an unknown
    category or a source that belongs to another account rejects the request
    without partially changing the library. Passing an empty category moves
    every selected source back to 未分类.
    """
    if not isinstance(source_ids, (list, tuple)):
        raise UserFacingError("素材列表格式不正确，请刷新页面后重试。")
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in source_ids:
        if not isinstance(raw, str):
            raise UserFacingError("素材列表格式不正确，请刷新页面后重试。")
        source_id = raw.strip()
        if not source_id or len(source_id) > 80:
            raise UserFacingError("素材列表格式不正确，请刷新页面后重试。")
        if source_id not in seen:
            seen.add(source_id)
            normalized.append(source_id)
    if not normalized:
        raise UserFacingError("请先选择要修改分类的素材。")
    target_category = str(category_id or "").strip()

    with ctx.db.transaction() as conn:
        if target_category:
            category = conn.execute(
                "SELECT id FROM categories WHERE id = ? AND account_id IS ?",
                (target_category, account_id),
            ).fetchone()
            if not category:
                raise UserFacingError("所选款式分类不存在或已删除，请刷新页面后重试。")
        rows = conn.execute(
            "SELECT id, category_id FROM sources WHERE account_id IS ?",
            (account_id,),
        ).fetchall()
        current_categories = {str(row["id"]): row["category_id"] for row in rows}
        missing = [source_id for source_id in normalized if source_id not in current_categories]
        if missing:
            raise UserFacingError(
                f"所选素材中有 {len(missing)} 条不存在或不属于当前账号，请刷新页面后重试。"
            )
        changed = sum(
            1 for source_id in normalized
            if (current_categories[source_id] or "") != target_category
        )
        # Stay well below SQLite's bound-parameter limit for very large libraries.
        for offset in range(0, len(normalized), 500):
            chunk = normalized[offset:offset + 500]
            marks = ",".join("?" for _ in chunk)
            conn.execute(
                f"UPDATE sources SET category_id = ? WHERE account_id IS ? AND id IN ({marks})",
                (target_category or None, account_id, *chunk),
            )
    return {
        "source_ids": normalized,
        "category_id": target_category or None,
        "updated": len(normalized),
        "changed": changed,
    }


# ---------- discovery batches ----------
def save_discovery(
    ctx,
    kind: str,
    source_url: str,
    handle: str,
    title: str,
    entries: list[dict[str, Any]],
    account_id: str | None = None,
) -> dict[str, Any]:
    if kind not in ("profile", "links"):
        raise UserFacingError("读取方式不正确。")
    discovery_id = new_id("dsc")
    created_at = now_iso()
    with ctx.db.transaction() as conn:
        # Each account keeps its own latest reading result. Switching accounts
        # must never discard another account's unsaved selection.
        conn.execute("DELETE FROM discoveries WHERE account_id IS ?", (account_id,))
        conn.execute(
            "INSERT INTO discoveries(id, account_id, input_kind, source_url, handle, title, entries_json, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (discovery_id, account_id, kind, source_url, handle, title, json.dumps(entries, ensure_ascii=False), created_at),
        )
    return get_discovery(ctx, discovery_id)  # type: ignore[return-value]


def get_discovery(ctx, discovery_id: str) -> dict[str, Any] | None:
    return ctx.db.query_one("SELECT * FROM discoveries WHERE id = ?", (discovery_id,))


def latest_discovery(ctx, account_id: str | None = None) -> dict[str, Any] | None:
    return ctx.db.query_one(
        "SELECT * FROM discoveries WHERE account_id IS ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (account_id,),
    )


def discovery_entries(row: dict[str, Any]) -> list[dict[str, Any]]:
    entries = loads(row.get("entries_json"), [])
    return [item for item in entries if isinstance(item, dict)] if isinstance(entries, list) else []


def delete_discovery(ctx, discovery_id: str, account_id: str | None = None) -> None:
    ctx.db.execute(
        "DELETE FROM discoveries WHERE id = ? AND account_id IS ?",
        (discovery_id, account_id),
    )


def public_discovery(row: dict[str, Any] | None, sources: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not row:
        return None
    by_id: dict[str, dict[str, Any]] = {}
    by_url: dict[str, dict[str, Any]] = {}

    def remember(target: dict[str, dict[str, Any]], key: str, source: dict[str, Any]) -> None:
        if not key:
            return
        current = target.get(key)
        if current is None or (current.get("status") == "failed" and source.get("status") != "failed"):
            target[key] = source

    for source in sources:
        if source.get("kind") != "url":
            continue
        remember(by_id, str(source.get("video_id") or ""), source)
        remember(by_url, str(source.get("origin_url") or ""), source)

    entries: list[dict[str, Any]] = []
    for item in discovery_entries(row):
        video_id = str(item.get("video_id") or "")
        url = str(item.get("url") or "")
        source = by_id.get(video_id) or by_url.get(url)
        entries.append(
            {
                "video_id": video_id,
                "url": url,
                "title": clean_text(str(item.get("title") or ""), 90),
                "duration": item.get("duration"),
                "uploader": item.get("uploader") or row.get("handle") or "",
                "library_status": source.get("status") if source else None,
                "source_id": source.get("id") if source else None,
                "category_id": source.get("category_id") if source else None,
                "category_name": source.get("category_name") if source else None,
            }
        )
    return {
        "id": row["id"],
        "input_kind": row["input_kind"],
        "source_url": row.get("source_url") or "",
        "handle": row.get("handle") or "",
        "title": row.get("title") or "",
        "created_at": row["created_at"],
        "entries": entries,
        "total": len(entries),
    }
