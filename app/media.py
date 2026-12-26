from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from .utils import UserFacingError


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


class MediaError(UserFacingError):
    pass


def _parse_fraction(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        if "/" in value:
            numerator, denominator = value.split("/", 1)
            denominator_f = float(denominator)
            return float(numerator) / denominator_f if denominator_f else 0.0
        return float(value)
    except (TypeError, ValueError, ZeroDivisionError):
        return 0.0


def probe_media(ffprobe: str, path: Path) -> dict[str, Any]:
    if not ffprobe:
        raise MediaError("未找到 ffprobe，无法读取视频信息。")
    command = [
        ffprobe,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            creationflags=_creation_flags(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise MediaError("读取视频信息失败，请确认 ffprobe 可正常运行。", str(exc)) from exc
    if completed.returncode != 0:
        detail = (completed.stderr or "").strip()[-300:]
        raise MediaError("这个文件不是可读取的视频，或文件已损坏。", detail)
    try:
        data = json.loads(completed.stdout)
    except ValueError as exc:
        raise MediaError("ffprobe 返回了无法解析的结果。", str(exc)) from exc

    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not video:
        raise MediaError("文件里没有视频轨道。")

    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    rotation = 0
    for side in video.get("side_data_list") or []:
        if "rotation" in side:
            try:
                rotation = int(float(side["rotation"]))
                break
            except (TypeError, ValueError):
                pass
    if not rotation:
        try:
            rotation = int(float((video.get("tags") or {}).get("rotate") or 0))
        except (TypeError, ValueError):
            rotation = 0
    if abs(rotation) % 180 == 90:
        width, height = height, width

    duration = 0.0
    for candidate in (
        (data.get("format") or {}).get("duration"),
        video.get("duration"),
    ):
        try:
            duration = float(candidate)
            if duration > 0:
                break
        except (TypeError, ValueError):
            continue
    if duration <= 0:
        raise MediaError("无法读取视频时长。")

    fps = _parse_fraction(video.get("avg_frame_rate")) or _parse_fraction(video.get("r_frame_rate"))
    try:
        filesize = int((data.get("format") or {}).get("size") or path.stat().st_size)
    except (TypeError, ValueError, OSError):
        filesize = 0

    return {
        "duration": round(duration, 3),
        "width": width,
        "height": height,
        "fps": round(fps, 3) if fps else 30.0,
        "has_audio": bool(audio),
        "filesize": filesize,
        "video_codec": video.get("codec_name"),
        "audio_codec": audio.get("codec_name") if audio else None,
        "rotation": rotation,
    }


def probe_audio(ffprobe: str, path: Path) -> dict[str, Any]:
    """Read duration / audio stream info for audio files and videos with an audio track."""
    if not ffprobe:
        raise MediaError("未找到 ffprobe，无法读取音源信息。")
    command = [
        ffprobe,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            creationflags=_creation_flags(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise MediaError("读取音源信息失败，请确认 ffprobe 可正常运行。", str(exc)) from exc
    if completed.returncode != 0:
        detail = (completed.stderr or "").strip()[-300:]
        raise MediaError("这个文件不是可读取的音频或视频，或文件已损坏。", detail)
    try:
        data = json.loads(completed.stdout)
    except ValueError as exc:
        raise MediaError("ffprobe 返回了无法解析的结果。", str(exc)) from exc
    streams = data.get("streams") or []
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    duration = 0.0
    for candidate in (
        (data.get("format") or {}).get("duration"),
        audio.get("duration") if audio else None,
    ):
        try:
            duration = float(candidate)
            if duration > 0:
                break
        except (TypeError, ValueError):
            continue
    try:
        size = int((data.get("format") or {}).get("size") or path.stat().st_size)
    except (TypeError, ValueError, OSError):
        size = 0
    return {
        "has_audio": bool(audio),
        "has_video": bool(video),
        "duration": round(duration, 3) if duration > 0 else 0.0,
        "size": size,
        "audio_codec": audio.get("codec_name") if audio else None,
        "channels": audio.get("channels") if audio else None,
        "sample_rate": audio.get("sample_rate") if audio else None,
    }


def make_thumbnail(ffmpeg: str, video: Path, output: Path, duration: float = 0.0) -> bool:
    if not ffmpeg:
        return False
    output.parent.mkdir(parents=True, exist_ok=True)
    attempts = []
    if duration > 1.0:
        attempts.append(min(max(duration * 0.22, 0.2), 1.5))
    attempts.append(0.0)
    for at in attempts:
        command = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-ss",
            f"{at:.3f}",
            "-i",
            str(video),
            "-frames:v",
            "1",
            "-vf",
            "scale=480:-2:force_original_aspect_ratio=decrease",
            "-q:v",
            "3",
            str(output),
        ]
        try:
            completed = subprocess.run(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=45,
                creationflags=_creation_flags(),
            )
            if completed.returncode == 0 and output.is_file() and output.stat().st_size > 0:
                return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


_FONT_CANDIDATES = [
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


def _load_font(size: int):
    from PIL import ImageFont

    for candidate in _FONT_CANDIDATES:
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _wrap_text(draw, text: str, font, max_width: int, max_lines: int = 2) -> list[str]:
    tokens = re.findall(r"[A-Za-z0-9_]+(?:\s+)?|.", text.strip())
    lines: list[str] = []
    current = ""
    index = 0
    while index < len(tokens):
        token = " " if tokens[index] == "\n" else tokens[index]
        candidate = current + token
        if draw.textlength(candidate, font=font) <= max_width or not current:
            current = candidate
            index += 1
            continue
        lines.append(current.rstrip())
        current = ""
        if len(lines) >= max_lines:
            last = lines[-1]
            while last and draw.textlength(last + "…", font=font) > max_width:
                last = last[:-1]
            lines[-1] = last.rstrip() + "…"
            return lines
    if current and len(lines) < max_lines:
        lines.append(current.rstrip())
    return lines


def render_title_card(text: str, output: Path) -> bool:
    """Render a transparent, platform-safe title card PNG with Pillow."""
    try:
        from PIL import Image, ImageDraw, ImageFilter

        text = re.sub(r"\s+", " ", text or "").strip()[:40]
        if not text:
            return False
        canvas_w = 980
        panel_w = 940
        margin = 20
        top = 16
        label_font = _load_font(23)
        text_font = _load_font(62)
        probe = Image.new("RGBA", (canvas_w, 400), (0, 0, 0, 0))
        probe_draw = ImageDraw.Draw(probe)
        max_text_width = panel_w - 108
        lines = _wrap_text(probe_draw, text, text_font, max_text_width, max_lines=2)
        if not lines:
            return False
        label_h = 34
        gap = 12
        line_h = 82
        panel_h = 44 + label_h + gap + len(lines) * line_h + 28
        canvas_h = panel_h + 48

        shadow = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        shadow_draw = ImageDraw.Draw(shadow)
        shadow_draw.rounded_rectangle(
            (margin, top + 12, margin + panel_w, top + 12 + panel_h),
            radius=30,
            fill=(0, 0, 0, 150),
        )
        shadow = shadow.filter(ImageFilter.GaussianBlur(14))
        image = Image.alpha_composite(Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0)), shadow)
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle(
            (margin, top, margin + panel_w, top + panel_h),
            radius=30,
            fill=(9, 13, 10, 224),
            outline=(255, 255, 255, 34),
            width=2,
        )
        draw.rounded_rectangle(
            (margin + 26, top + 30, margin + 35, top + panel_h - 30),
            radius=4,
            fill=(200, 255, 77, 255),
        )
        draw.text((margin + 58, top + 34), "MASH CUT  /  原创混剪", font=label_font, fill=(200, 255, 77, 255))
        y = top + 34 + label_h + gap
        for line in lines:
            draw.text((margin + 58, y), line, font=text_font, fill=(246, 249, 242, 255))
            y += line_h
        output.parent.mkdir(parents=True, exist_ok=True)
        image.save(output, "PNG")
        return True
    except Exception:
        return False
