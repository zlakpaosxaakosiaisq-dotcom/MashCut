from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _run_version(command: list[str], timeout: float = 12) -> str | None:
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_creation_flags(),
        )
        if completed.returncode != 0:
            return None
        lines = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
        return lines[0] if lines else None
    except (OSError, subprocess.SubprocessError):
        return None


ENCODER_LABELS = {
    "h264_nvenc": "NVIDIA NVENC 硬件编码",
    "h264_qsv": "Intel Quick Sync 硬件编码",
    "h264_amf": "AMD AMF 硬件编码",
    "libx264": "CPU · libx264 多线程编码",
}


def _encoder_args(encoder: str) -> list[str]:
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "24", "-pix_fmt", "yuv420p"]
    if encoder == "h264_qsv":
        return ["-c:v", "h264_qsv", "-preset", "medium", "-global_quality", "24", "-pix_fmt", "nv12"]
    if encoder == "h264_amf":
        return ["-c:v", "h264_amf", "-quality", "speed", "-qp_i", "24", "-qp_p", "24", "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "24", "-pix_fmt", "yuv420p"]


def _encoder_works(ffmpeg: str, encoder: str, timeout: float = 15) -> bool:
    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=360x640:d=0.35:r=30",
        "-an",
        *_encoder_args(encoder),
        "-f",
        "null",
        "-",
    ]
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            creationflags=_creation_flags(),
        )
        return completed.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@dataclass
class RuntimeEnv:
    ffmpeg: str | None = None
    ffprobe: str | None = None
    ytdlp: list[str] | None = None
    ytdlp_exe: str | None = None
    ffmpeg_version: str | None = None
    ffprobe_version: str | None = None
    ytdlp_version: str | None = None
    encoder: str = "libx264"
    encoder_label: str = ENCODER_LABELS["libx264"]
    errors: list[str] = field(default_factory=list)

    @property
    def can_render(self) -> bool:
        return bool(self.ffmpeg and self.ffprobe)

    @property
    def can_download(self) -> bool:
        return bool(self.ytdlp)

    def public(self) -> dict[str, Any]:
        return {
            "ffmpeg": bool(self.ffmpeg),
            "ffprobe": bool(self.ffprobe),
            "ytdlp": bool(self.ytdlp),
            "ffmpeg_version": self.ffmpeg_version,
            "ytdlp_version": self.ytdlp_version,
            "encoder": self.encoder,
            "encoder_label": self.encoder_label,
            "hardware_encoder": self.encoder != "libx264",
            "can_render": self.can_render,
            "can_download": self.can_download,
            "errors": self.errors,
        }


def _find_binary(root: Path, name: str) -> str | None:
    exe = f"{name}.exe" if os.name == "nt" else name
    bundled = root / "bin" / exe
    if bundled.is_file():
        return str(bundled)
    return shutil.which(name)


def discover_runtime(root: Path) -> RuntimeEnv:
    env = RuntimeEnv()
    env.ffmpeg = _find_binary(root, "ffmpeg")
    env.ffprobe = _find_binary(root, "ffprobe")

    ytdlp_path = _find_binary(root, "yt-dlp")
    if ytdlp_path:
        env.ytdlp = [ytdlp_path]
        env.ytdlp_exe = ytdlp_path
    elif importlib.util.find_spec("yt_dlp"):
        env.ytdlp = [sys.executable, "-m", "yt_dlp"]
        env.ytdlp_exe = sys.executable
    else:
        env.errors.append("未找到 yt-dlp，TikTok 链接下载不可用；本地原片导入仍可使用。")

    if env.ffmpeg:
        env.ffmpeg_version = _run_version([env.ffmpeg, "-version"])
    else:
        env.errors.append("未找到 ffmpeg，无法生成混剪成片。")
    if env.ffprobe:
        env.ffprobe_version = _run_version([env.ffprobe, "-version"])
    elif env.ffmpeg:
        env.errors.append("未找到 ffprobe，无法读取视频信息。")
    if env.ytdlp:
        env.ytdlp_version = _run_version([*env.ytdlp, "--version"])

    if env.ffmpeg:
        forced = (os.environ.get("MC_ENCODER") or "").strip()
        candidates = [forced] if forced in ENCODER_LABELS else ["h264_nvenc", "h264_qsv", "h264_amf", "libx264"]
        chosen = "libx264"
        for candidate in candidates:
            if _encoder_works(env.ffmpeg, candidate):
                chosen = candidate
                break
        env.encoder = chosen
        env.encoder_label = ENCODER_LABELS.get(chosen, chosen)
    return env
