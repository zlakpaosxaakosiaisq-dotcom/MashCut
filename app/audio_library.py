"""Audio source library: seeded public-domain tracks, local imports and random deal."""
from __future__ import annotations

import json
import logging
import os
import random
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

from . import downloader, media
from .utils import (
    UserFacingError,
    clean_text,
    new_id,
    now_iso,
    remove_tree,
    safe_unlink,
    sanitize_filename,
    sha1_file,
)

LOG = logging.getLogger("mashcut")

AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus", ".wma", ".aiff", ".aif"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".flv", ".ts"}
ALLOWED_EXTS = AUDIO_EXTS | VIDEO_EXTS
MAX_TITLE = 80
SEED_SETTING = "audio_library_seeded_v2"
MAX_URL_AUDIO_BYTES = 512 * 1024 * 1024
URL_AUDIO_TIMEOUT = 300
URL_IN_TEXT_RE = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+", re.IGNORECASE)


class AudioLibraryError(UserFacingError):
    pass


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _public(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "file": row["file"],
        "duration": row["duration"],
        "size": row["size"],
        "source": row["source"],
        "license": row.get("license") or "",
        "author": row.get("author") or "",
        "source_url": row.get("source_url") or "",
        "created_at": row["created_at"],
        "url": f"/api/audio/{row['id']}/file",
    }


def _audio_file(ctx, row: dict[str, Any]) -> Path:
    return (ctx.paths.audio / Path(row["file"]).name).resolve()


def list_tracks(ctx) -> list[dict[str, Any]]:
    rows = ctx.db.query("SELECT * FROM audio_tracks ORDER BY created_at ASC, id ASC")
    tracks = []
    for row in rows:
        if _audio_file(ctx, row).is_file():
            tracks.append(_public(row))
    return tracks


def find_track(ctx, track_id: str) -> dict[str, Any] | None:
    row = ctx.db.query_one("SELECT * FROM audio_tracks WHERE id=?", (track_id,))
    if not row:
        return None
    if not _audio_file(ctx, row).is_file():
        return None
    return _public(row)


def stats(ctx, tracks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    tracks = list_tracks(ctx) if tracks is None else tracks
    return {
        "count": len(tracks),
        "total_duration": round(sum(float(t["duration"] or 0) for t in tracks), 2),
        "total_size": sum(int(t["size"] or 0) for t in tracks),
        "dir": str(ctx.paths.audio),
    }


def track_path(ctx, track: dict[str, Any]) -> Path | None:
    file_name = Path(str(track.get("file") or "")).name
    if not file_name:
        return None
    full = (ctx.paths.audio / file_name).resolve()
    try:
        full.relative_to(ctx.paths.audio.resolve())
    except ValueError:
        return None
    return full if full.is_file() else None


def _unique_name(ctx, stem: str, ext: str = ".m4a") -> str:
    base = sanitize_filename(stem, "音源", 70) or "音源"
    name = f"{base}{ext}"
    n = 2
    while (ctx.paths.audio / name).exists():
        name = f"{base}-{n}{ext}"
        n += 1
    return name


def _probe(ctx, path: Path) -> dict[str, Any]:
    if not ctx.env.ffprobe:
        raise AudioLibraryError("未检测到 ffprobe，无法读取音源信息。请先安装 ffmpeg。")
    try:
        return media.probe_audio(ctx.env.ffprobe, path)
    except UserFacingError as exc:
        raise AudioLibraryError(exc.message) from exc


def _url_audio_metadata(info: dict[str, Any], url: str) -> tuple[str, str, str]:
    """Return display title, author and canonical source URL for a TikTok track."""
    uploader = clean_text(str(info.get("uploader") or "").strip().lstrip("@"), 120)
    artist = clean_text(str(info.get("artist") or ""), 120)
    track = clean_text(str(info.get("track") or ""), MAX_TITLE)
    description = clean_text(str(info.get("description") or info.get("title") or ""), MAX_TITLE)
    video_id = clean_text(str(info.get("id") or ""), 40)
    if track and track.casefold() not in {"original sound", "original audio", "原声", "原聲"}:
        title = track
    elif description:
        title = description
    elif track:
        title = f"{track} · @{uploader}" if uploader else f"{track} · TikTok"
    else:
        title = f"TikTok 音源 {video_id}" if video_id else "TikTok 音源"
    author = artist or (f"@{uploader}" if uploader else "")
    webpage_url = str(info.get("webpage_url") or "").strip()
    try:
        source_url = downloader.normalize_tiktok_url(webpage_url) if webpage_url else url
    except UserFacingError:
        source_url = url
    return title, author, source_url


def _tiktok_audio_url(raw_url: str) -> str:
    """Accept a URL, a bare host/path, or the URL inside copied share text."""
    raw = str(raw_url or "").strip()
    if not raw:
        raise AudioLibraryError("请粘贴一条 TikTok 视频链接。")
    found = [
        match.rstrip(".,;:!?)]}>，。；：！？）】》")
        for match in URL_IN_TEXT_RE.findall(raw)
    ]
    unique = list(dict.fromkeys(item for item in found if item))
    if len(unique) > 1:
        raise AudioLibraryError("一次只能导入一条 TikTok 视频链接。")
    try:
        return downloader.normalize_tiktok_url(unique[0] if unique else raw)
    except UserFacingError as exc:
        raise AudioLibraryError(exc.message) from exc


def _find_downloaded_audio(tmp_dir: Path) -> Path | None:
    candidates: list[Path] = []
    for path in tmp_dir.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in ALLOWED_EXTS:
            continue
        if path.name.endswith(".part"):
            continue
        candidates.append(path)
    if not candidates:
        return None
    return max(candidates, key=lambda item: item.stat().st_size)


def _download_tiktok_audio(ctx, url: str, tmp_dir: Path) -> Path:
    if not ctx.env.ytdlp:
        raise AudioLibraryError("未检测到 yt-dlp，无法从 TikTok 链接导入音源。请安装 yt-dlp，或改用本地音频上传。")
    command = [
        *ctx.env.ytdlp,
        "--ignore-config",
        "--no-warnings",
        "--no-playlist",
        "--format",
        "bestaudio/best",
        "--output",
        str(tmp_dir / "audio.%(ext)s"),
        "--max-filesize",
        "512M",
        "--retries",
        "3",
        "--fragment-retries",
        "3",
        "--socket-timeout",
        "25",
        url,
    ]
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=URL_AUDIO_TIMEOUT,
            creationflags=_creation_flags(),
        )
    except subprocess.TimeoutExpired as exc:
        raise AudioLibraryError("下载 TikTok 音轨超时，请检查网络后重试。") from exc
    except OSError as exc:
        raise AudioLibraryError("无法启动 yt-dlp，请检查安装是否完整。", str(exc)) from exc
    output = completed.stdout or ""
    too_large = "larger than max-filesize" in output.lower()
    if completed.returncode != 0:
        detail = output.strip()[-1200:]
        LOG.warning("yt-dlp audio download failed: %s", detail)
        if too_large:
            raise AudioLibraryError("这条 TikTok 内容的媒体文件超过 512 MB，无法导入音源库。")
        raise AudioLibraryError(downloader._humanize_ytdlp_error(detail, for_audio=True), detail)
    downloaded = _find_downloaded_audio(tmp_dir)
    if not downloaded:
        if too_large:
            raise AudioLibraryError("这条 TikTok 内容的媒体文件超过 512 MB，无法导入音源库。")
        raise AudioLibraryError("没有从该链接取得可用音轨。该内容可能是图文、直播或无音轨视频，请更换链接或上传本地音频。")
    if downloaded.stat().st_size > MAX_URL_AUDIO_BYTES:
        raise AudioLibraryError("这条 TikTok 内容的媒体文件超过 512 MB，无法导入音源库。")
    return downloaded


def import_from_url(ctx, raw_url: str, *, rights_confirmed: bool = False) -> dict[str, Any]:
    """Extract a TikTok video's soundtrack and import it as an AAC M4A track."""
    if not rights_confirmed:
        raise AudioLibraryError("请先勾选音源授权确认，再导入 TikTok 链接音源。")
    if not ctx.env.ffmpeg or not ctx.env.ffprobe:
        raise AudioLibraryError("未检测到 ffmpeg / ffprobe，无法导入音源。请先安装 ffmpeg。")
    if not ctx.env.ytdlp:
        raise AudioLibraryError("未检测到 yt-dlp，无法从 TikTok 链接导入音源。请安装 yt-dlp，或改用本地音频上传。")
    url = _tiktok_audio_url(raw_url)
    try:
        info = downloader.probe_info(ctx, url, for_audio=True)
    except UserFacingError as exc:
        raise AudioLibraryError(exc.message) from exc
    title, author, source_url = _url_audio_metadata(info, url)
    tmp_dir = ctx.paths.tmp / f"audio_url_{uuid.uuid4().hex[:10]}"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        downloaded = _download_tiktok_audio(ctx, url, tmp_dir)
        return import_audio(
            ctx,
            downloaded,
            downloaded.name,
            title=title,
            rights_confirmed=True,
            source="tiktok",
            author=author,
            source_url=source_url,
        )
    finally:
        remove_tree(tmp_dir)


def import_audio(
    ctx,
    temp_path: Path,
    filename: str,
    *,
    title: str | None = None,
    rights_confirmed: bool = True,
    source: str = "upload",
    license_text: str = "",
    author: str = "",
    source_url: str = "",
) -> dict[str, Any]:
    """Import an audio file or a video's audio track as AAC 192k M4A, dedupe by sha1."""
    if not rights_confirmed:
        raise AudioLibraryError("请先勾选音源授权确认，再上传音源。")
    temp_path = Path(temp_path)
    if not temp_path.is_file():
        raise AudioLibraryError("没有收到音频文件，请重试。")
    original_name = sanitize_filename(Path(filename).name, "音源.mp3", 120)
    ext = Path(original_name).suffix.lower()
    if ext not in ALLOWED_EXTS:
        safe_unlink(temp_path)
        raise AudioLibraryError("仅支持 MP3、M4A、AAC、WAV、FLAC、OGG、OPUS 等音频，或带音轨的视频文件。")
    if not ctx.env.ffmpeg or not ctx.env.ffprobe:
        safe_unlink(temp_path)
        raise AudioLibraryError("未检测到 ffmpeg / ffprobe，无法导入音源。请先安装 ffmpeg。")
    display_title = clean_text(title or Path(original_name).stem, MAX_TITLE) or "未命名音源"
    output_tmp = ctx.paths.tmp / f"audio_out_{uuid.uuid4().hex}.m4a"
    try:
        info = _probe(ctx, temp_path)
        if not info.get("has_audio"):
            raise AudioLibraryError("这个文件里没有可用的音轨。")
        if float(info.get("duration") or 0) <= 0:
            raise AudioLibraryError("无法读取音源时长，请换一个文件。")
        command = [
            ctx.env.ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(temp_path),
            "-vn",
            "-sn",
            "-dn",
            "-map",
            "0:a:0",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(output_tmp),
        ]
        try:
            completed = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=300,
                creationflags=_creation_flags(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise AudioLibraryError("音源转码失败，请确认文件可正常播放。", str(exc)) from exc
        if completed.returncode != 0 or not output_tmp.is_file():
            detail = (completed.stdout or "").strip()[-600:]
            LOG.warning("Audio transcode failed: %s", detail)
            raise AudioLibraryError("音源转码失败，请确认文件可正常播放。", detail)
        out_info = _probe(ctx, output_tmp)
        if not out_info.get("has_audio"):
            raise AudioLibraryError("音源转码后没有音轨，请换一个文件。")
        digest = sha1_file(output_tmp)
        duplicate = ctx.db.query_one("SELECT * FROM audio_tracks WHERE sha1=?", (digest,))
        if duplicate:
            safe_unlink(output_tmp)
            return {
                "duplicate": True,
                "track": _public(duplicate),
                "message": f"内容重复，音源库里已有「{duplicate['title']}」。",
            }
        final_name = _unique_name(ctx, display_title, ".m4a")
        final_path = ctx.paths.audio / final_name
        os.replace(output_tmp, final_path)
        track_id = new_id("aud")
        now = now_iso()
        ctx.db.execute(
            "INSERT INTO audio_tracks(id, file, title, duration, size, sha1, source, license, author, source_url, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                track_id,
                final_name,
                display_title,
                float(out_info.get("duration") or info.get("duration") or 0),
                final_path.stat().st_size,
                digest,
                source,
                clean_text(license_text, 120),
                clean_text(author, 120),
                clean_text(source_url, 500),
                now,
            ),
        )
        row = ctx.db.query_one("SELECT * FROM audio_tracks WHERE id=?", (track_id,))
        return {"duplicate": False, "track": _public(row)}  # type: ignore[arg-type]
    except Exception:
        safe_unlink(output_tmp)
        raise
    finally:
        safe_unlink(temp_path)


def _seed_manifest(ctx) -> list[dict[str, Any]]:
    manifest_path = ctx.paths.assets_audio / "library.json"
    if not manifest_path.is_file():
        return []
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        LOG.exception("Could not read seed audio manifest")
        return []


def import_seed_tracks(ctx) -> int:
    added = 0
    for item in _seed_manifest(ctx):
        file_name = str(item.get("file") or "")
        source = ctx.paths.assets_audio / file_name
        if not source.is_file():
            LOG.warning("Seed audio file missing: %s", source)
            continue
        digest = sha1_file(source)
        duplicate = ctx.db.query_one("SELECT id FROM audio_tracks WHERE sha1=?", (digest,))
        if duplicate:
            continue
        title = clean_text(str(item.get("title") or source.stem), MAX_TITLE) or source.stem
        final_name = _unique_name(ctx, title, ".m4a")
        final_path = ctx.paths.audio / final_name
        shutil.copy2(source, final_path)
        duration = float(item.get("duration") or 0)
        if duration <= 0:
            try:
                duration = float(_probe(ctx, final_path).get("duration") or 0)
            except UserFacingError:
                duration = 0.0
        ctx.db.execute(
            "INSERT INTO audio_tracks(id, file, title, duration, size, sha1, source, license, author, source_url, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                new_id("aud"),
                final_name,
                title,
                duration,
                final_path.stat().st_size,
                digest,
                "seed",
                clean_text(str(item.get("license") or ""), 120),
                clean_text(str(item.get("author") or ""), 120),
                clean_text(str(item.get("source_url") or ""), 500),
                now_iso(),
            ),
        )
        added += 1
    return added


def ensure_seeded(ctx) -> None:
    """First run copies the bundled public-domain / CC0 tracks into the user's library."""
    if ctx.db.get_setting(SEED_SETTING, "") == "1":
        return
    try:
        added = import_seed_tracks(ctx)
        if added:
            LOG.info("Seeded %s audio tracks", added)
    except Exception:
        LOG.exception("Audio library seeding failed")
    finally:
        ctx.db.set_setting(SEED_SETTING, "1")


def scan_audio_dir(ctx) -> dict[str, int]:
    ctx.paths.audio.mkdir(parents=True, exist_ok=True)
    known_files = {row["file"] for row in ctx.db.query("SELECT file FROM audio_tracks")}
    known_hashes = {row["sha1"] for row in ctx.db.query("SELECT sha1 FROM audio_tracks WHERE sha1 IS NOT NULL")}
    added = 0
    for path in sorted(ctx.paths.audio.iterdir()):
        if not path.is_file() or path.suffix.lower() not in AUDIO_EXTS or path.name in known_files:
            continue
        try:
            info = _probe(ctx, path)
        except UserFacingError:
            continue
        if not info.get("has_audio"):
            continue
        digest = sha1_file(path)
        if digest in known_hashes:
            continue
        ctx.db.execute(
            "INSERT INTO audio_tracks(id, file, title, duration, size, sha1, source, license, author, source_url, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                new_id("aud"),
                path.name,
                clean_text(path.stem, MAX_TITLE) or path.stem,
                float(info.get("duration") or 0),
                path.stat().st_size,
                digest,
                "scan",
                "",
                "",
                "",
                now_iso(),
            ),
        )
        known_files.add(path.name)
        known_hashes.add(digest)
        added += 1
    return {"added": added, "count": len(list_tracks(ctx))}


def rename_track(ctx, track_id: str, new_title: str) -> dict[str, Any]:
    title = clean_text(str(new_title or ""), MAX_TITLE)
    if not title:
        raise AudioLibraryError("新名称不能为空。")
    row = ctx.db.query_one("SELECT * FROM audio_tracks WHERE id=?", (track_id,))
    if not row:
        raise AudioLibraryError("音源不存在或已删除。")
    ctx.db.execute("UPDATE audio_tracks SET title=? WHERE id=?", (title, track_id))
    row = ctx.db.query_one("SELECT * FROM audio_tracks WHERE id=?", (track_id,))
    return _public(row)  # type: ignore[arg-type]


def delete_track(ctx, track_id: str) -> None:
    row = ctx.db.query_one("SELECT * FROM audio_tracks WHERE id=?", (track_id,))
    if not row:
        raise AudioLibraryError("音源不存在或已删除。")
    path = _audio_file(ctx, row)
    safe_unlink(path)
    ctx.db.execute("DELETE FROM audio_tracks WHERE id=?", (track_id,))


def plan_track(track: dict[str, Any]) -> dict[str, Any]:
    """The compact track record stored in an edit plan / manifest."""
    return {
        "id": track["id"],
        "title": track["title"],
        "file": track["file"],
        "duration": round(float(track.get("duration") or 0), 3),
        "sha1": track.get("sha1") or "",
        "source": track.get("source") or "",
        "license": track.get("license") or "",
        "author": track.get("author") or "",
        "source_url": track.get("source_url") or "",
    }


def pick_batch(ctx, count: int, seed: int) -> list[dict[str, Any]]:
    """Shuffle-deal audio tracks: no repeats while the deck lasts, reproducible by seed.

    Mirrors the ADS music library's seeded shuffle-deal: a fresh shuffled deck per
    round; if the request exceeds the library size, reshuffle a new round and avoid
    an immediate repeat at the round boundary.
    """
    tracks = list_tracks(ctx)
    if not tracks:
        raise AudioLibraryError("音源库是空的，请先到「音源库」上传音频，或粘贴 TikTok 链接导入。")
    n = max(0, int(count or 0))
    picked: list[dict[str, Any]] = []
    deck: list[dict[str, Any]] = []
    last_id: str | None = None
    round_index = 0
    for _ in range(n):
        if not deck:
            deck = tracks[:]
            random.Random(int(seed) + round_index * 7919).shuffle(deck)
            round_index += 1
            if len(deck) > 1 and last_id and deck[0]["id"] == last_id:
                deck.append(deck.pop(0))
        track = deck.pop(0)
        picked.append(track)
        last_id = track["id"]
    return picked
