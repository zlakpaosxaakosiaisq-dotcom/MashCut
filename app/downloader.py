from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

from . import media
from .utils import (
    CancelledError,
    UserFacingError,
    clean_text,
    dumps,
    loads,
    now_iso,
    remove_tree,
    sha256_file,
)

LOG = logging.getLogger("mashcut")

ALLOWED_HOSTS = {
    "tiktok.com",
    "www.tiktok.com",
    "m.tiktok.com",
    "vm.tiktok.com",
    "vt.tiktok.com",
    "www.tiktokv.com",
    "tiktokv.com",
}
HANDLE_RE = re.compile(r"^[A-Za-z0-9._-]{2,30}$")
URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>'\"]+", re.IGNORECASE)
HANDLE_IN_URL_RE = re.compile(r"tiktok\.com/@([^/?#]+)", re.IGNORECASE)


class DownloadError(UserFacingError):
    pass


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def normalize_handle(value: str) -> str:
    raw = (value or "").strip()
    match = HANDLE_IN_URL_RE.search(raw)
    if match:
        raw = match.group(1)
    raw = raw.strip().lstrip("@").strip()
    if not raw:
        return ""
    if not HANDLE_RE.fullmatch(raw):
        raise DownloadError("TikTok 账号名格式不正确：只填写 @ 后面的字母、数字、下划线或点，例如 my_studio。")
    return raw


def normalize_tiktok_url(raw: str) -> str:
    value = (raw or "").strip().strip("<>\"'")
    if not value:
        raise DownloadError("请粘贴 TikTok 视频链接。")
    if len(value) > 2048:
        raise DownloadError("链接过长，请粘贴单条 TikTok 视频链接。")
    if not re.match(r"^https?://", value, re.IGNORECASE):
        value = "https://" + value
    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        raise DownloadError("链接格式不正确。") from exc
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme.lower() not in ("http", "https"):
        raise DownloadError("只支持 http 或 https 的 TikTok 链接。")
    if host not in ALLOWED_HOSTS:
        raise DownloadError("只接受 tiktok.com 的视频链接，其他网站链接不会处理。")
    if parsed.username or parsed.password:
        raise DownloadError("链接格式不正确。")
    try:
        port = parsed.port
    except ValueError as exc:
        raise DownloadError("链接端口不正确。") from exc
    if port not in (None, 80, 443):
        raise DownloadError("链接端口不受支持。")
    if not parsed.path or parsed.path == "/":
        raise DownloadError("这是 TikTok 首页，请粘贴单条视频链接。")
    netloc = host
    if port and not ((parsed.scheme == "http" and port == 80) or (parsed.scheme == "https" and port == 443)):
        netloc = f"{host}:{port}"
    return urlunsplit((parsed.scheme.lower(), netloc, parsed.path, parsed.query, ""))


def split_urls(text: str) -> list[str]:
    found = URL_IN_TEXT_RE.findall(text or "")
    if not found:
        found = [piece.strip() for piece in re.split(r"[\s,;]+", text or "") if piece.strip()]
    unique: list[str] = []
    seen: set[str] = set()
    for item in found:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique[:20]


def handle_from_info(info: dict[str, Any]) -> str:
    candidates: list[str] = []
    uploader = info.get("uploader")
    if isinstance(uploader, str) and uploader.strip():
        candidates.append(uploader)
    for key in ("uploader_url", "webpage_url", "original_url"):
        value = info.get(key)
        if isinstance(value, str):
            match = HANDLE_IN_URL_RE.search(value)
            if match:
                candidates.append(match.group(1))
    uploader_id = info.get("uploader_id")
    if isinstance(uploader_id, str) and not uploader_id.isdigit() and HANDLE_RE.fullmatch(uploader_id):
        candidates.append(uploader_id)
    for candidate in candidates:
        try:
            normalized = normalize_handle(candidate)
        except DownloadError:
            continue
        if normalized:
            return normalized
    raise DownloadError("无法确认这条视频的作者，已拒绝下载。请从原账号后台导出原片后本地导入。")


def format_is_watermarked(fmt: dict[str, Any]) -> bool:
    note = str(fmt.get("format_note") or "").lower()
    format_id = str(fmt.get("format_id") or "").lower()
    if "watermark" in note or "watermark" in format_id:
        return True
    # yt-dlp's download_addr is the platform's save endpoint and is often the
    # watermarked copy. We deliberately skip it instead of trying to remove a mark.
    if format_id.startswith("download_addr"):
        return True
    return False


def select_nonwatermarked_format(info: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
    formats = info.get("formats") or []
    candidates: list[dict[str, Any]] = []
    for fmt in formats:
        if not isinstance(fmt, dict) or not fmt.get("url"):
            continue
        vcodec = fmt.get("vcodec")
        if vcodec in (None, "none"):
            continue
        note = str(fmt.get("format_note") or "").lower()
        if "unplayable" in note or "storyboard" in note:
            continue
        if format_is_watermarked(fmt):
            continue
        candidates.append(fmt)
    if not candidates:
        raise DownloadError(
            "平台没有返回可用的无水印源片。本工具不会去除水印，请改用原账号后台导出的原片本地导入。"
        )

    def score(fmt: dict[str, Any]) -> tuple[float, float, int, int, float]:
        try:
            height = float(fmt.get("height") or 0)
            width = float(fmt.get("width") or 0)
            if not height and width:
                height = width * 16 / 9
            tbr = float(fmt.get("tbr") or 0)
            size = float(fmt.get("filesize") or fmt.get("filesize_approx") or 0)
        except (TypeError, ValueError):
            height = tbr = size = 0.0
        has_audio = 1 if fmt.get("acodec") not in (None, "none") else 0
        vcodec = str(fmt.get("vcodec") or "").lower()
        h264 = 1 if ("264" in vcodec or "avc" in vcodec) else 0
        return (height, tbr, has_audio, h264, size)

    best = max(candidates, key=score)
    format_id = str(best.get("format_id") or "")
    if not format_id or not re.fullmatch(r"[A-Za-z0-9_.+-]+", format_id):
        raise DownloadError("无法识别平台返回的无水印格式，已停止下载。")
    has_audio = best.get("acodec") not in (None, "none")
    selector = format_id if has_audio else f"{format_id}+bestaudio/{format_id}"
    return selector, best, has_audio


def _humanize_ytdlp_error(text: str, *, for_audio: bool = False) -> str:
    lowered = (text or "").lower()
    if for_audio:
        if "unsupported url" in lowered:
            return "这个链接不是受支持的 TikTok 视频链接。"
        if "private" in lowered:
            return "这条 TikTok 内容为私密内容，无法提取音轨。请改用已获授权的本地音频上传。"
        if any(word in lowered for word in ("login", "sign in", "cookies", "captcha", "verify", "logged in")):
            return "这条 TikTok 内容需要登录或验证，无法提取音轨。本工具不保存账号密码或 Cookie，请改用本地音频上传。"
        if any(word in lowered for word in ("video unavailable", "not available", "removed", "404")):
            return "这条 TikTok 内容不可用、已删除或地区受限，无法提取音轨。请改用已获授权的本地音频上传。"
        if any(word in lowered for word in ("timed out", "timeout", "network", "unable to download webpage", "connection", "getaddrinfo", "ssl")):
            return "连接 TikTok 失败或超时，请检查网络后重试。"
        return "解析 TikTok 链接失败。请稍后重试，或用本地音频上传。"
    if "unsupported url" in lowered:
        return "这个链接不是受支持的 TikTok 视频链接。"
    if "private" in lowered:
        return "该视频为私密内容。请在 TikTok Studio 后台导出原片后本地导入。"
    if any(word in lowered for word in ("login", "sign in", "cookies", "captcha", "verify", "logged in")):
        return "该视频需要登录或验证。请在 TikTok Studio 后台导出原片后本地导入，本工具不保存账号密码或 Cookie。"
    if any(word in lowered for word in ("video unavailable", "not available", "removed", "404")):
        return "视频不可用、已删除或地区受限。请改用原账号后台导出的原片本地导入。"
    if any(word in lowered for word in ("timed out", "timeout", "network", "unable to download webpage", "connection", "getaddrinfo", "ssl")):
        return "连接 TikTok 失败或超时，请检查网络后重试。"
    return "解析 TikTok 链接失败。请稍后重试，或从原账号后台导出原片后本地导入。"


def probe_info(ctx, url: str, *, for_audio: bool = False) -> dict[str, Any]:
    if not ctx.env.ytdlp:
        raise DownloadError("未检测到 yt-dlp，无法解析 TikTok 链接。请先安装 yt-dlp，或使用本地原片导入。")
    command = [
        *ctx.env.ytdlp,
        "--ignore-config",
        "--no-warnings",
        "--no-playlist",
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
        raise DownloadError("解析 TikTok 链接超时，请检查网络后重试。", str(exc)) from exc
    except OSError as exc:
        raise DownloadError("无法启动 yt-dlp，请检查安装是否完整。", str(exc)) from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()[-1000:]
        LOG.warning("yt-dlp metadata failed: %s", detail)
        raise DownloadError(_humanize_ytdlp_error(detail, for_audio=for_audio), detail)
    try:
        info = json.loads(completed.stdout)
    except ValueError as exc:
        LOG.warning("yt-dlp metadata JSON parse failed: %s", (completed.stdout or "")[:300])
        raise DownloadError("TikTok 返回了无法解析的信息，请稍后重试。", str(exc)) from exc
    if not isinstance(info, dict):
        raise DownloadError("TikTok 返回了无法解析的信息，请稍后重试。")
    if info.get("_type") == "playlist" or info.get("entries"):
        raise DownloadError("只支持单条视频链接，请一次粘贴一条视频 URL。")
    return info


def _find_downloaded_file(tmp_dir: Path) -> Path | None:
    candidates = []
    for path in tmp_dir.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() not in (".mp4", ".mov", ".mkv", ".webm", ".m4v"):
            continue
        if path.name.endswith(".part"):
            continue
        candidates.append(path)
    if not candidates:
        return None
    return max(candidates, key=lambda item: item.stat().st_size)


def _expected_handle(ctx, source: dict[str, Any]) -> str:
    """Resolve the account this import was submitted for.

    The account is snapshotted on the source when it enters the queue, so
    switching the active account in the UI never changes author validation for
    a queued or retried download.
    """
    account_id = source.get("account_id")
    if account_id:
        account = ctx.db.query_one("SELECT handle FROM accounts WHERE id = ?", (account_id,))
        if account:
            return normalize_handle(account["handle"])
    meta = loads(source.get("meta_json"), {})
    if isinstance(meta, dict) and meta.get("account_handle"):
        try:
            return normalize_handle(str(meta["account_handle"]))
        except DownloadError:
            pass
    if account_id:
        raise DownloadError("提交该链接的账号已不存在，请删除这条素材后重新导入。")
    # Compatibility for sources created by versions before multi-account support
    # and for callers that only set the legacy handle setting.
    return normalize_handle(ctx.db.get_setting("handle", ""))


def download_source(
    ctx,
    source_id: str,
    raw_url: str,
    progress_cb: Callable[[float, str], None],
    cancel_event,
    register_proc: Callable[[subprocess.Popen], None],
) -> dict[str, Any]:
    source = ctx.db.query_one("SELECT * FROM sources WHERE id = ?", (source_id,))
    if not source:
        raise DownloadError("下载任务对应的素材记录不存在。")
    tmp_dir = ctx.paths.tmp / f"import_{source_id}_{uuid.uuid4().hex[:6]}"
    try:
        url = normalize_tiktok_url(raw_url)
        own_handle = _expected_handle(ctx, source)
        if not own_handle:
            raise DownloadError("尚未绑定你的 TikTok 原账号，无法下载。请先在工作台绑定原账号。")
        if not ctx.env.ytdlp:
            raise DownloadError("未检测到 yt-dlp，无法下载 TikTok 链接。请使用本地原片导入。")

        progress_cb(0.03, "正在解析链接与作者")
        info = probe_info(ctx, url)
        author_handle = handle_from_info(info)
        if author_handle.lower() != own_handle.lower():
            ctx.db.execute(
                "UPDATE sources SET title=?, uploader=? WHERE id=?",
                (
                    clean_text(info.get("description") or info.get("title") or f"TikTok 原片 {info.get('id') or ''}", 48)
                    or "TikTok 原片",
                    author_handle,
                    source_id,
                ),
            )
            raise DownloadError(
                f"该视频作者为 @{author_handle}，与提交该链接时绑定的原账号 @{own_handle} 不一致，已拒绝下载。"
                "本工具只处理你本人原账号发布的素材。"
            )
        selector, selected, has_audio = select_nonwatermarked_format(info)

        tiktok_id = str(info.get("id") or "video")
        title = clean_text(info.get("description") or info.get("title") or f"TikTok 原片 {tiktok_id}", 48)
        if not title:
            title = f"TikTok 原片 {tiktok_id}"
        ctx.db.execute("UPDATE sources SET title=? WHERE id=?", (title, source_id))
        if cancel_event.is_set():
            raise CancelledError()

        tmp_dir.mkdir(parents=True, exist_ok=True)
        expected_total = 0.0
        for key in ("filesize", "filesize_approx"):
            try:
                expected_total = float(selected.get(key) or 0)
                if expected_total > 0:
                    break
            except (TypeError, ValueError):
                continue

        command = [
            *ctx.env.ytdlp,
            "--ignore-config",
            "--no-warnings",
            "--no-playlist",
            "--newline",
            "--no-colors",
            "--progress-template",
            "download:MC_PROGRESS|%(progress.downloaded_bytes)s|%(progress.total_bytes_estimate)s|%(progress.speed)s|%(progress.eta)s",
            "--format",
            selector,
            "--merge-output-format",
            "mp4",
            "--output",
            str(tmp_dir / "source.%(ext)s"),
            "--retries",
            "5",
            "--fragment-retries",
            "5",
            "--socket-timeout",
            "25",
            url,
        ]
        progress_cb(0.08, "正在下载无水印源片")
        proc = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=_creation_flags(),
        )
        register_proc(proc)
        if cancel_event.is_set():
            try:
                proc.terminate()
            except OSError:
                pass
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass
            raise CancelledError()
        tail: list[str] = []
        last_update = 0.0
        assert proc.stdout is not None
        try:
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if line.startswith("MC_PROGRESS|"):
                    parts = line.split("|")
                    try:
                        downloaded = float(parts[1]) if len(parts) > 1 and parts[1] not in ("NA", "None", "") else 0.0
                        total = float(parts[2]) if len(parts) > 2 and parts[2] not in ("NA", "None", "") else expected_total
                        pct = downloaded / total if total > 0 else 0.0
                        pct = max(0.0, min(1.0, pct))
                        now = time.time()
                        if now - last_update >= 0.45 or pct >= 1.0:
                            stage = f"正在下载无水印源片 · {pct * 100:.0f}%" if total > 0 else "正在下载无水印源片"
                            progress_cb(0.08 + pct * 0.82, stage)
                            last_update = now
                    except (ValueError, IndexError):
                        pass
                    continue
                if line:
                    tail.append(line)
                    if len(tail) > 60:
                        tail = tail[-60:]
            proc.wait()
        finally:
            try:
                proc.stdout.close()
            except Exception:
                pass
        if cancel_event.is_set():
            raise CancelledError()
        if proc.returncode != 0:
            detail = "\n".join(tail[-20:])[-1200:]
            LOG.warning("yt-dlp download failed: %s", detail)
            raise DownloadError(_humanize_ytdlp_error(detail), detail)

        downloaded_path = _find_downloaded_file(tmp_dir)
        if not downloaded_path:
            raise DownloadError("下载完成但没有找到视频文件，请重试或改用本地原片导入。")

        progress_cb(0.92, "正在校验无水印源片")
        if not ctx.env.ffprobe:
            raise DownloadError("未检测到 ffprobe，无法校验下载的视频。")
        media_info = media.probe_media(ctx.env.ffprobe, downloaded_path)

        final_dir = ctx.paths.library / source_id
        final_dir.mkdir(parents=True, exist_ok=True)
        final_path = final_dir / f"original{downloaded_path.suffix.lower() or '.mp4'}"
        os.replace(downloaded_path, final_path)

        thumb_path = ctx.paths.thumbs / f"{source_id}.jpg"
        thumb_ok = media.make_thumbnail(ctx.env.ffmpeg or "", final_path, thumb_path, media_info["duration"])
        digest = sha256_file(final_path)

        webpage_url = info.get("webpage_url") or url
        selected_meta = {
            "format_id": selected.get("format_id"),
            "format_note": selected.get("format_note"),
            "ext": selected.get("ext"),
            "width": selected.get("width"),
            "height": selected.get("height"),
            "vcodec": selected.get("vcodec"),
            "acodec": selected.get("acodec"),
            "tbr": selected.get("tbr"),
            "filesize": selected.get("filesize"),
            "has_audio": has_audio,
            "watermarked": False,
        }
        meta = {
            "tiktok_id": tiktok_id,
            "source_url": url,
            "webpage_url": webpage_url,
            "uploader": author_handle,
            "original_title": info.get("description") or info.get("title") or "",
            "selected_format": selected_meta,
            "watermark_free_source": True,
            "extractor": info.get("extractor"),
            "track": info.get("track"),
        }
        ctx.db.execute(
            "UPDATE sources SET title=?, origin_url=?, platform_id=?, uploader=?, path=?, thumb_path=?, duration=?, "
            "width=?, height=?, fps=?, has_audio=?, filesize=?, sha256=?, status='ready', error=NULL, meta_json=? "
            "WHERE id=?",
            (
                title,
                webpage_url,
                tiktok_id,
                author_handle,
                ctx.paths.rel(final_path),
                ctx.paths.rel(thumb_path) if thumb_ok else "",
                media_info["duration"],
                media_info["width"],
                media_info["height"],
                media_info["fps"],
                1 if media_info["has_audio"] else 0,
                media_info["filesize"],
                digest,
                dumps(meta),
                source_id,
            ),
        )
        progress_cb(1.0, "无水印源片已下载")
        return {"source_id": source_id, "title": title, "uploader": author_handle}

    except CancelledError:
        ctx.db.execute(
            "UPDATE sources SET status='failed', error=? WHERE id=? AND status='importing'",
            ("下载已取消，可点击重试。", source_id),
        )
        raise
    except Exception as exc:
        message = getattr(exc, "message", str(exc)) or "下载失败"
        ctx.db.execute(
            "UPDATE sources SET status='failed', error=? WHERE id=? AND status='importing'",
            (message[:500], source_id),
        )
        if isinstance(exc, UserFacingError):
            raise
        LOG.exception("Unexpected download failure")
        raise DownloadError("下载失败，请稍后重试或使用本地原片导入。", str(exc)) from exc
    finally:
        remove_tree(tmp_dir)
