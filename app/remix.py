from __future__ import annotations

import hashlib
import json
import math
import os
import random
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from . import audio_library, media
from .utils import CancelledError, UserFacingError, clean_text, dumps, loads, now_iso, remove_tree

OUTPUT_WIDTH = 1080
OUTPUT_HEIGHT = 1920
OUTPUT_FPS = 30
MIN_TARGET = 6.0
MAX_TARGET = 30.0
AUDIO_MODES = {"original", "mute", "library", "mix"}
# 同段取片：一条成片的所有镜头都落在原片的同一个「时段」窗口里。
# 窗口尽量收紧到最长镜头的长度；素材少时按需放宽，并尽量避开原片开头。
OPENING_GUARD_RATIO = 0.2
OPENING_GUARD_MAX = 2.0
BAND_DEMAND_SLACK = 1.35
BAND_BALANCE_WEIGHT = 1.6


class RenderError(UserFacingError):
    pass


PRESETS: dict[str, dict[str, Any]] = {
    "fast": {
        "name": "快节奏卡点",
        "kicker": "FAST CUT",
        "description": "快切 · 轻微变速 · 推近",
        "shot_min": 0.9,
        "shot_max": 1.6,
        "speed_min": 1.0,
        "speed_max": 1.14,
        "transition": 0.18,
        "zoom_min": 1.05,
        "zoom_max": 1.14,
        "max_shots": 18,
        "transitions": ["fade", "smoothleft", "wipeleft", "circleopen", "dissolve"],
        "saturation": 1.06,
        "contrast": 1.03,
        "accent": "#c8ff4d",
        "avg_shot": 1.25,
        "tags": ["高密度切镜", "轻微变速", "动感推近"],
    },
    "story": {
        "name": "Vlog 叙事",
        "kicker": "SLOW STORY",
        "description": "长镜 · 柔和转场",
        "shot_min": 2.2,
        "shot_max": 4.0,
        "speed_min": 0.96,
        "speed_max": 1.04,
        "transition": 0.32,
        "zoom_min": 1.0,
        "zoom_max": 1.06,
        "max_shots": 10,
        "transitions": ["fade", "dissolve", "fadeblack"],
        "saturation": 1.0,
        "contrast": 1.0,
        "accent": "#65d9d0",
        "avg_shot": 3.1,
        "tags": ["舒缓节奏", "柔和转场", "保留氛围"],
    },
    "promo": {
        "name": "高能带货",
        "kicker": "HIGH ENERGY",
        "description": "短切 · 强节奏 · 高饱和",
        "shot_min": 0.75,
        "shot_max": 1.3,
        "speed_min": 1.02,
        "speed_max": 1.18,
        "transition": 0.12,
        "zoom_min": 1.08,
        "zoom_max": 1.18,
        "max_shots": 18,
        "transitions": ["fade", "smoothleft", "wipeleft", "circleopen"],
        "saturation": 1.08,
        "contrast": 1.04,
        "accent": "#ff8a66",
        "avg_shot": 1.025,
        "tags": ["强节奏", "推近特写", "高饱和"],
    },
}


def public_presets() -> list[dict[str, Any]]:
    return [
        {
            "key": key,
            "name": preset["name"],
            "kicker": preset["kicker"],
            "description": preset["description"],
            "accent": preset["accent"],
            "avg_shot": preset["avg_shot"],
            "tags": preset["tags"],
            "transition": preset["transition"],
            "max_shots": preset["max_shots"],
        }
        for key, preset in PRESETS.items()
    ]


def _free_max(intervals: list[tuple[float, float]]) -> float:
    return max((b - a for a, b in intervals), default=0.0)


def _take_slot(
    free: dict[str, list[tuple[float, float]]],
    source_id: str,
    need: float,
    rng: random.Random,
) -> float | None:
    intervals = free.get(source_id) or []
    eligible = [(a, b) for a, b in intervals if b - a >= need + 0.05]
    if not eligible:
        return None
    # Prefer longer remaining spans, but keep a random element so variants differ.
    eligible.sort(key=lambda item: item[1] - item[0], reverse=True)
    pool = eligible[:3]
    a, b = rng.choice(pool)
    # Anchor the slice to one edge of the span. A random middle start would
    # fragment the remaining span and waste material when the shared band is
    # tight; edge packing keeps the rest of the band usable for more shots.
    start = a if rng.random() < 0.5 else b - need
    remaining = []
    for ia, ib in intervals:
        if (ia, ib) == (a, b):
            if start - ia > 0.45:
                remaining.append((ia, start - 0.05))
            if ib - (start + need) > 0.45:
                remaining.append((start + need + 0.05, ib))
        else:
            remaining.append((ia, ib))
    free[source_id] = remaining
    return start


def _choose_shared_band(
    sources: list[dict[str, Any]],
    preset: dict[str, Any],
    durations: list[float],
    rng: random.Random,
) -> dict[str, float] | None:
    """Pick one source-time window ("时段") shared by every shot of a variant.

    Sources from the same account are usually different takes of similar
    material. Cutting shot 1 from one source's opening, shot 2 from another's
    middle and shot 3 from a third's opening produces a string of unrelated
    intros. Instead, the whole variant is cut from the same period of its
    sources (for example each source's 3.1s–5.0s), never from multiple
    openings at once.

    The window starts after an opening guard (roughly the first 20% of a
    source, capped at 2 seconds) whenever the material allows it. With many
    sources the window is only as long as the longest shot; with only a few
    sources it widens just enough to supply the planned shots without
    overlapping.
    """
    if not durations:
        return None
    ordered = sorted((float(source["duration"]) for source in sources), reverse=True)
    pool = ordered[: max(1, min(len(ordered), len(durations)))]
    reference = pool[-1]
    margin = min(0.12, reference * 0.08)
    opening_guard = round(min(OPENING_GUARD_MAX, reference * OPENING_GUARD_RATIO), 3)
    longest_need = max(durations) * float(preset["speed_max"]) + 0.06
    average_speed = (float(preset["speed_min"]) + float(preset["speed_max"])) / 2.0
    demand = sum(durations) * average_speed / max(1, len(sources)) * BAND_DEMAND_SLACK
    room = reference - 2 * margin
    band_len = min(room, max(longest_need, demand))
    if band_len < longest_need:
        return None
    latest = reference - margin - band_len
    if latest < margin - 1e-9:
        return None
    low = min(opening_guard, latest)
    start = low if latest - low <= 0.05 else rng.uniform(low, latest)
    start = max(margin, start)
    return {
        "start": round(start, 3),
        "end": round(start + band_len, 3),
        "opening_guard": opening_guard,
    }


def plan_variant(
    sources: list[dict[str, Any]],
    preset_key: str,
    target_duration: float,
    seed: int,
    keep_audio: bool = True,
    title: str = "",
    audio_mode: str | None = None,
    audio_source: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if preset_key not in PRESETS:
        raise UserFacingError("不支持的混剪风格。")
    if not sources:
        raise UserFacingError("请先导入至少一条可用素材。")
    target = float(target_duration)
    if not math.isfinite(target) or target < MIN_TARGET or target > MAX_TARGET:
        raise UserFacingError(f"目标时长需在 {MIN_TARGET:.0f}–{MAX_TARGET:.0f} 秒之间。")
    for source in sources:
        if float(source.get("duration") or 0) <= 0.8:
            raise UserFacingError(f"素材「{source.get('title') or '未命名'}」太短，至少需要 0.8 秒。")
    if audio_mode is None:
        audio_mode = "original" if keep_audio else "mute"
    if audio_mode not in AUDIO_MODES:
        raise UserFacingError("不支持的成片音源模式。")
    if audio_mode in ("library", "mix") and not isinstance(audio_source, dict):
        raise UserFacingError("缺少随机匹配的音源信息。")
    if audio_mode in ("original", "mute"):
        audio_source = None
    use_source_audio = audio_mode in ("original", "mix")

    preset = PRESETS[preset_key]
    rng = random.Random(int(seed))
    transition = float(preset["transition"])
    avg_visual = (preset["shot_min"] + preset["shot_max"]) / 2
    shot_count = max(2, min(int(preset["max_shots"]), round(target / (avg_visual + transition))))
    total_d = target + (shot_count - 1) * transition

    weights = [rng.uniform(0.86, 1.14) for _ in range(shot_count)]
    weight_sum = sum(weights)
    durations = [total_d * w / weight_sum for w in weights]
    min_d = transition + 0.38
    for _ in range(24):
        low = [i for i, value in enumerate(durations) if value < min_d]
        if not low:
            break
        deficit = sum(min_d - durations[i] for i in low)
        for i in low:
            durations[i] = min_d
        high = [i for i, value in enumerate(durations) if value > min_d + 0.01]
        pool = sum(durations[i] - min_d for i in high)
        if pool <= 0:
            break
        for i in high:
            durations[i] -= deficit * (durations[i] - min_d) / pool

    band = _choose_shared_band(sources, preset, durations, rng)
    base_free: dict[str, list[tuple[float, float]]] = {}
    for source in sources:
        duration = float(source["duration"])
        margin = min(0.12, duration * 0.08)
        if band is not None:
            a = max(margin, float(band["start"]))
            b = min(duration - margin, float(band["end"]))
            base_free[source["id"]] = [(a, b)] if b - a > 0.01 else []
        else:
            base_free[source["id"]] = [(margin, max(margin + 0.01, duration - margin))]
    free: dict[str, list[tuple[float, float]]] = {
        sid: list(intervals) for sid, intervals in base_free.items()
    }

    used_ids: set[str] = set()
    used_counts: dict[str, int] = {source["id"]: 0 for source in sources}
    shots: list[dict[str, Any]] = []
    previous_source = ""
    previous_transition = ""
    cursor = 0.0
    for index, out_len in enumerate(durations):
        chosen: tuple[dict[str, Any], float, float, float] | None = None
        fallback_chosen: tuple[dict[str, Any], float, float, float] | None = None
        for allow_reset in (False, True):
            candidates = []
            for source in sources:
                sid = source["id"]
                if allow_reset and _free_max(free[sid]) < 0.01:
                    free[sid] = list(base_free[sid])
                speed = rng.uniform(preset["speed_min"], preset["speed_max"])
                need = out_len * speed
                max_available = _free_max(free[sid])
                if allow_reset:
                    max_available = max(max_available, _free_max(base_free[sid]))
                if max_available < need + 0.05:
                    continue
                unused_bonus = 4.0 if sid not in used_ids else 0.0
                avoid_bonus = 1.0 if sid != previous_source else 0.0
                scarcity_bonus = 0.75 / (1 + used_counts[sid])
                random_bonus = rng.random() * 1.2
                score = unused_bonus + avoid_bonus + scarcity_bonus + random_bonus
                if band is not None:
                    # Inside a shared band every source offers only a little
                    # material, so spread the shots evenly over the sources
                    # before falling back to reusing a source's band.
                    score -= BAND_BALANCE_WEIGHT * used_counts[sid]
                candidates.append((score, source, speed, need))
            if not candidates:
                continue
            not_previous = [item for item in candidates if item[1]["id"] != previous_source]
            if not_previous:
                candidates = not_previous
            candidates.sort(key=lambda item: item[0], reverse=True)
            for _, source, speed, need in candidates:
                sid = source["id"]
                if allow_reset and _free_max(free[sid]) < need + 0.05:
                    free[sid] = list(base_free[sid])
                start = _take_slot(free, sid, need, rng)
                if start is not None:
                    option = (source, speed, need, start)
                    if previous_source and sid == previous_source:
                        if fallback_chosen is None:
                            fallback_chosen = option
                        continue
                    chosen = option
                    break
            if chosen:
                break
        if not chosen and fallback_chosen:
            chosen = fallback_chosen
        if not chosen:
            raise UserFacingError(
                "素材时长不足，无法生成目标时长的成片。请降低目标时长，或再添加一条原片。"
            )
        source, speed, src_len, start = chosen
        sid = source["id"]
        zoom = rng.uniform(preset["zoom_min"], preset["zoom_max"])
        phase = rng.uniform(0.0, math.tau)
        transition_name = ""
        if index < shot_count - 1:
            options = [name for name in preset["transitions"] if name != previous_transition] or preset["transitions"]
            transition_name = rng.choice(options)
            previous_transition = transition_name
        shot = {
            "index": index,
            "source_id": sid,
            "source_title": source.get("title") or "未命名素材",
            "start": round(start, 3),
            "src_len": round(src_len, 4),
            "out_len": round(out_len, 4),
            "speed": round(speed, 4),
            "zoom": round(zoom, 4),
            "phase": round(phase, 3),
            "transition": transition_name,
            "has_audio": bool(source.get("has_audio")),
            "timeline_start": round(cursor, 3),
        }
        cursor += out_len - transition
        shots.append(shot)
        used_ids.add(sid)
        used_counts[sid] = used_counts.get(sid, 0) + 1
        previous_source = sid

    planned_duration = sum(float(shot["out_len"]) for shot in shots) - (len(shots) - 1) * transition
    return {
        "preset": preset_key,
        "preset_name": preset["name"],
        "target_duration": round(target, 3),
        "planned_duration": round(planned_duration, 3),
        "transition": transition,
        "shot_count": len(shots),
        "keep_audio": bool(use_source_audio),
        "audio_mode": audio_mode,
        "audio_source": audio_source,
        "title": clean_text(title, 32),
        "seed": int(seed),
        "band": band,
        "shots": shots,
        "source_ids": sorted(used_ids),
        "created_by": "MashCut",
    }


def build_filtergraph(
    plan: dict[str, Any],
    title_input_index: int | None,
    library_input_index: int | None = None,
) -> tuple[str, list[str], bool]:
    """Return (filtergraph, input args, has_audio_chain).

    ``library_input_index`` is the ffmpeg input index of the matched audio-library
    file, appended by the renderer after all shot inputs and the optional title
    card. It is required for ``audio_mode`` values ``library`` and ``mix``.
    """
    preset = PRESETS[plan["preset"]]
    shots = plan["shots"]
    transition = float(plan["transition"])
    target = float(plan["target_duration"])
    mode = plan.get("audio_mode") or ("original" if plan.get("keep_audio", True) else "mute")
    if mode not in AUDIO_MODES:
        raise UserFacingError("不支持的成片音源模式。")
    use_source_audio = mode in ("original", "mix")
    has_audio = mode in ("original", "mix", "library")
    if mode in ("library", "mix") and library_input_index is None:
        raise ValueError("library_input_index is required for a library audio mode")
    inputs: list[str] = []
    lines: list[str] = []

    for index, shot in enumerate(shots):
        source_path = shot["_path"]
        start = float(shot["start"])
        src_len = float(shot["src_len"])
        source_duration = float(shot.get("_duration") or 0)
        input_len = src_len + 0.45
        if source_duration > 0:
            input_len = min(input_len, max(0.1, source_duration - start))
        inputs.extend(
            [
                "-ss",
                f"{start:.3f}",
                "-t",
                f"{input_len:.3f}",
                "-i",
                str(source_path),
            ]
        )

    for index, shot in enumerate(shots):
        src_len = float(shot["src_len"])
        out_len = float(shot["out_len"])
        speed = float(shot["speed"])
        zoom = float(shot["zoom"])
        phase = float(shot["phase"])
        scale_w = int(math.ceil(OUTPUT_WIDTH * zoom / 2.0) * 2)
        scale_h = int(math.ceil(OUTPUT_HEIGHT * zoom / 2.0) * 2)
        crop_x = f"(iw-{OUTPUT_WIDTH})*0.5+(iw-{OUTPUT_WIDTH})*0.18*sin(t*0.55+{phase})"
        crop_y = f"(ih-{OUTPUT_HEIGHT})*0.5+(ih-{OUTPUT_HEIGHT})*0.12*sin(t*0.5+{phase})"
        lines.append(
            f"[{index}:v]trim=duration={src_len:.4f},setpts=(PTS-STARTPTS)/{speed:.4f},fps={OUTPUT_FPS},"
            f"tpad=stop_mode=clone:stop_duration=0.3,trim=duration={out_len:.4f},setpts=PTS-STARTPTS,"
            f"scale={scale_w}:{scale_h}:force_original_aspect_ratio=increase,"
            f"crop={OUTPUT_WIDTH}:{OUTPUT_HEIGHT}:x='{crop_x}':y='{crop_y}',"
            f"eq=saturation={preset['saturation']}:contrast={preset['contrast']},format=yuv420p[v{index}]"
        )
        if use_source_audio:
            if shot.get("has_audio"):
                lines.append(
                    f"[{index}:a]atrim=duration={src_len:.4f},asetpts=PTS-STARTPTS,atempo={speed:.4f},"
                    f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"apad=whole_dur={out_len:.4f},atrim=duration={out_len:.4f},asetpts=PTS-STARTPTS[a{index}]"
                )
            else:
                lines.append(
                    f"anullsrc=r=48000:cl=stereo,atrim=duration={out_len:.4f},asetpts=PTS-STARTPTS,"
                    f"aformat=sample_fmts=fltp:channel_layouts=stereo[a{index}]"
                )

    if len(shots) == 1:
        video_chain = "v0"
    else:
        video_chain = "v0"
        accumulated = float(shots[0]["out_len"])
        for index in range(1, len(shots)):
            offset = accumulated - transition
            label = "vchain" if index == len(shots) - 1 else f"vx{index}"
            transition_name = shots[index - 1].get("transition") or "fade"
            lines.append(
                f"[{video_chain}][v{index}]xfade=transition={transition_name}:"
                f"duration={transition:.4f}:offset={offset:.4f}[{label}]"
            )
            video_chain = label
            accumulated = accumulated + float(shots[index]["out_len"]) - transition

    if use_source_audio:
        if len(shots) == 1:
            audio_chain = "a0"
        else:
            audio_chain = "a0"
            for index in range(1, len(shots)):
                label = "achain" if index == len(shots) - 1 else f"ax{index}"
                lines.append(f"[{audio_chain}][a{index}]acrossfade=d={transition:.4f}:c1=tri:c2=tri[{label}]")
                audio_chain = label
        source_audio_label = "aout" if mode == "original" else "orig_audio"
        lines.append(
            f"[{audio_chain}]apad=pad_dur=0.5,atrim=duration={target:.4f},asetpts=PTS-STARTPTS[{source_audio_label}]"
        )

    if mode in ("library", "mix"):
        fade_out_start = max(0.0, target - 0.9)
        music_volume = 1.0 if mode == "library" else 0.22
        music_label = "aout" if mode == "library" else "musicbed"
        lines.append(
            f"[{library_input_index}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"atrim=duration={target:.4f},asetpts=PTS-STARTPTS,volume={music_volume:.4f},"
            f"afade=t=in:st=0:d=0.35,afade=t=out:st={fade_out_start:.4f}:d=0.9[{music_label}]"
        )
        if mode == "mix":
            lines.append(
                "[orig_audio][musicbed]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
                "alimiter=limit=0.95[aout]"
            )

    lines.append(
        f"[{video_chain}]tpad=stop_mode=clone:stop_duration=0.5,trim=duration={target:.4f},setpts=PTS-STARTPTS[vbase]"
    )
    if title_input_index is not None:
        lines.append(
            f"[{title_input_index}:v]format=rgba,fade=t=in:st=0:d=0.25:alpha=1,"
            f"fade=t=out:st=2.8:d=0.35:alpha=1[titlecard]"
        )
        lines.append(
            f"[vbase][titlecard]overlay=(W-w)/2:132:enable='between(t,0,3.2)':format=auto[vout]"
        )
    else:
        lines.append("[vbase]null[vout]")

    return ";\n".join(lines), inputs, has_audio


def _encoder_output_args(encoder: str, has_audio: bool) -> list[str]:
    if encoder == "h264_nvenc":
        video = [
            "-c:v", "h264_nvenc", "-preset", "p4", "-tune", "hq", "-rc", "vbr", "-cq", "21",
            "-b:v", "0", "-maxrate", "20M", "-bufsize", "40M", "-pix_fmt", "yuv420p",
            "-r", str(OUTPUT_FPS), "-g", "60",
        ]
    elif encoder == "h264_qsv":
        video = [
            "-c:v", "h264_qsv", "-preset", "medium", "-global_quality", "21",
            "-pix_fmt", "nv12", "-r", str(OUTPUT_FPS), "-g", "60",
        ]
    elif encoder == "h264_amf":
        video = [
            "-c:v", "h264_amf", "-quality", "balanced", "-rc", "cqp", "-qp_i", "21", "-qp_p", "23",
            "-pix_fmt", "yuv420p", "-r", str(OUTPUT_FPS), "-g", "60",
        ]
    else:
        video = [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-profile:v", "high",
            "-pix_fmt", "yuv420p", "-r", str(OUTPUT_FPS), "-g", "60", "-threads", "0",
        ]
    if has_audio:
        return [*video, "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2"]
    return [*video, "-an"]


def _looks_like_encoder_failure(detail: str) -> bool:
    lowered = (detail or "").lower()
    needles = (
        "nvenc", "nvcuda", "cuda", "qsv", "mfx", "amf", "encoder", "driver",
        "no capable devices", "initialization failed", "device creation failed",
    )
    return any(needle in lowered for needle in needles)


def _source_row(ctx, source_id: str) -> dict[str, Any]:
    row = ctx.db.query_one("SELECT * FROM sources WHERE id = ?", (source_id,))
    if not row:
        raise RenderError("生成计划引用的素材已不存在，请重新生成。")
    return row


def _write_manifest(ctx, variant: dict[str, Any], batch: dict[str, Any], plan: dict[str, Any], metrics: dict[str, Any]) -> str:
    sources = []
    for sid in plan.get("source_ids", []):
        row = _source_row(ctx, sid)
        segments = [
            {
                "start": shot["start"],
                "end": round(shot["start"] + shot["src_len"], 3),
                "speed": shot["speed"],
                "timeline_start": shot["timeline_start"],
            }
            for shot in plan["shots"]
            if shot["source_id"] == sid
        ]
        sources.append(
            {
                "id": sid,
                "title": row["title"],
                "kind": row["kind"],
                "origin_url": row["origin_url"],
                "uploader": row["uploader"],
                "sha256": row["sha256"],
                "rights_confirmed_at": row["rights_confirmed_at"],
                "segments": segments,
            }
        )
    manifest = {
        "tool": "MashCut",
        "version": "1.0.0",
        "generated_at": now_iso(),
        "variant": {
            "id": variant["id"],
            "title": variant["title"],
            "batch_id": batch["id"],
            "duration": variant.get("duration"),
            "width": variant.get("width"),
            "height": variant.get("height"),
            "fps": variant.get("fps"),
            "filesize": variant.get("filesize"),
            "encoder": variant.get("encoder"),
            "render_seconds": variant.get("render_seconds"),
            "output_file": variant.get("path"),
        },
        "edit_plan": {
            "preset": plan["preset"],
            "preset_name": plan["preset_name"],
            "target_duration": plan["target_duration"],
            "planned_duration": plan["planned_duration"],
            "transition": plan["transition"],
            "keep_audio": plan["keep_audio"],
            "audio_mode": plan.get("audio_mode") or ("original" if plan.get("keep_audio", True) else "mute"),
            "audio_source": plan.get("audio_source"),
            "title_overlay": plan["title"],
            "seed": plan["seed"],
            "band": plan.get("band"),
            "shot_count": plan["shot_count"],
            "shots": [
                {key: value for key, value in shot.items() if not str(key).startswith("_")}
                for shot in plan["shots"]
            ],
        },
        "metrics": metrics,
        "sources": sources,
        "rights_attestation": (
            "用户已确认：以上素材来自本人运营的 TikTok 原账号，或已取得权利人的明确授权；"
            "所用音源为内置公版 / CC0 曲目、用户本地音源，或用户确认已获授权的 TikTok 链接音轨；"
            "工具仅在本地处理用户导入的文件。"
        ),
        "compliance_notes": [
            "仅导入本人原账号发布的内容或已获授权的原片，不下载、不搬运他人作品。",
            "仅使用平台返回的无水印版本；不执行任何去水印、去 DRM 或绕过访问控制的操作。",
            "音源来自内置 Public domain / CC0 曲目、用户本地音源，或用户确认拥有使用权的 TikTok 链接音轨；不抓取其他站点或未授权音频。",
            "保留原声或使用用户上传音源前，请确认音乐、声音与配音的使用权；必要时关闭原声或更换为已授权音源。",
            "成片差异来自镜头选择、顺序、时长、速度、裁剪与转场，不承诺平台流量或“过原创”检测结果。",
            "发布前请人工复核内容、字幕、商品宣称与最新平台规则。",
        ],
    }
    manifest_path = ctx.paths.abs(variant["path"]).with_suffix(".manifest.json")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest_path.name


def render_variant(
    ctx,
    variant_id: str,
    progress_cb: Callable[[float, str], None],
    cancel_event,
    register_proc: Callable[[subprocess.Popen], None],
) -> dict[str, Any]:
    variant = ctx.db.query_one("SELECT * FROM variants WHERE id = ?", (variant_id,))
    if not variant:
        raise RenderError("找不到要生成的成片任务。")
    batch = ctx.db.query_one("SELECT * FROM batches WHERE id = ?", (variant["batch_id"],))
    if not batch:
        raise RenderError("找不到对应的混剪批次。")
    plan = loads(variant["plan_json"], {})
    if not plan.get("shots"):
        raise RenderError("混剪计划为空，请重新生成。")
    if not ctx.env.ffmpeg or not ctx.env.ffprobe:
        raise RenderError("未检测到 ffmpeg / ffprobe，无法生成成片。请安装后重启工具。")

    tmp_dir = ctx.paths.tmp / f"render_{variant_id}"
    remove_tree(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_output = tmp_dir / "output.mp4"
    started = time.time()
    ctx.db.execute(
        "UPDATE variants SET status='running', started_at=?, error=NULL WHERE id=?",
        (now_iso(), variant_id),
    )
    progress_cb(0.04, "正在准备镜头")

    try:
        source_cache: dict[str, dict[str, Any]] = {}
        for shot in plan["shots"]:
            sid = shot["source_id"]
            if sid not in source_cache:
                row = _source_row(ctx, sid)
                source_cache[sid] = row
            row = source_cache[sid]
            source_path = ctx.paths.abs(row["path"])
            if not source_path.is_file():
                raise RenderError(f"素材文件缺失：{row['title']}。请重新导入该素材。")
            shot["_path"] = str(source_path)
            shot["_duration"] = float(row["duration"])

        audio_mode = plan.get("audio_mode") or ("original" if plan.get("keep_audio", True) else "mute")
        library_path: Path | None = None
        if audio_mode in ("library", "mix"):
            library_path = audio_library.track_path(ctx, plan.get("audio_source") or {})
            if not library_path:
                raise RenderError("随机匹配的音源文件缺失，请重新生成或在「音源库」中补充音源。")

        title_path: Path | None = None
        if plan.get("title"):
            title_path = tmp_dir / "title.png"
            if not media.render_title_card(plan["title"], title_path):
                title_path = None

        title_index = len(plan["shots"]) if title_path else None
        library_index = None
        if library_path:
            library_index = len(plan["shots"]) + (1 if title_path else 0)
        filtergraph, inputs, has_audio = build_filtergraph(
            plan, title_index, library_index
        )
        if title_path:
            inputs.extend(["-loop", "1", "-framerate", str(OUTPUT_FPS), "-t", "3.25", "-i", str(title_path)])
        if library_path:
            inputs.extend(["-stream_loop", "-1", "-i", str(library_path)])

        filter_path = tmp_dir / "filter.txt"
        filter_path.write_text(filtergraph, encoding="utf-8")
        target = float(plan["target_duration"])

        encoders = [ctx.env.encoder]
        if ctx.env.encoder != "libx264":
            encoders.append("libx264")
        last_error: RenderError | None = None
        final_encoder = encoders[0]

        for attempt, encoder in enumerate(encoders):
            if cancel_event.is_set():
                raise CancelledError()
            if tmp_output.exists():
                tmp_output.unlink()
            command = [
                ctx.env.ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-loglevel",
                "error",
                "-y",
                *inputs,
            ]
            # File-backed options require a newer ffmpeg; short graphs work everywhere.
            if len(filtergraph) < 26000:
                command += ["-filter_complex", filtergraph]
            else:
                command += ["-/filter_complex", str(filter_path)]
            command += ["-map", "[vout]"]
            if has_audio:
                command += ["-map", "[aout]"]
            command += _encoder_output_args(encoder, has_audio)
            command += [
                "-t",
                f"{target:.4f}",
                "-movflags",
                "+faststart",
                "-max_muxing_queue_size",
                "4096",
                "-progress",
                "pipe:1",
                "-nostats",
                str(tmp_output),
            ]

            proc = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
            register_proc(proc)
            if cancel_event.is_set():
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:
                    try:
                        proc.kill()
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
            last_progress = 0.06
            try:
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    line = raw_line.strip()
                    if line:
                        tail.append(line)
                        if len(tail) > 80:
                            tail = tail[-80:]
                    if line.startswith("out_time_us="):
                        value = line.split("=", 1)[1].strip()
                        if value.isdigit():
                            seconds = int(value) / 1_000_000.0
                            pct = max(0.0, min(1.0, seconds / target))
                            last_progress = max(last_progress, 0.06 + pct * 0.9)
                    elif line.startswith("speed="):
                        speed_value = line.split("=", 1)[1].strip()
                        now = time.time()
                        if now - last_update >= 0.65:
                            label = f"正在合成画面 · {speed_value}" if speed_value not in ("N/A", "") else "正在合成画面"
                            progress_cb(last_progress, label)
                            last_update = now
                    if cancel_event.is_set() and proc.poll() is not None:
                        break
                proc.wait()
            finally:
                if proc.poll() is None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=3)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                try:
                    if proc.stdout:
                        proc.stdout.close()
                except Exception:
                    pass
            if cancel_event.is_set():
                raise CancelledError()
            if proc.returncode == 0 and tmp_output.is_file() and tmp_output.stat().st_size > 1000:
                final_encoder = encoder
                last_error = None
                break
            detail = "\n".join(tail[-18:])[-1200:]
            error = RenderError("视频合成失败，请检查素材格式或查看日志。", detail)
            last_error = error
            if attempt + 1 < len(encoders) and _looks_like_encoder_failure(detail):
                progress_cb(0.08, "硬件编码不可用，已切换 CPU 编码重试")
                continue
            break

        if last_error is not None:
            raise last_error
        if not tmp_output.is_file():
            raise RenderError("视频合成未生成输出文件，请重试。")

        progress_cb(0.97, "正在校验成片")
        info = media.probe_media(ctx.env.ffprobe, tmp_output)
        if info["duration"] < target - 0.25:
            raise RenderError("成片时长异常，请重试或更换素材。")
        if info["width"] <= 0 or info["height"] <= 0:
            raise RenderError("成片尺寸异常，请重试。")

        final_dir = ctx.paths.outputs / batch["id"]
        final_dir.mkdir(parents=True, exist_ok=True)
        final_path = final_dir / f"{variant_id}.mp4"
        cover_path = final_dir / f"{variant_id}.jpg"
        os.replace(tmp_output, final_path)
        media.make_thumbnail(ctx.env.ffmpeg, final_path, cover_path, info["duration"])
        render_seconds = round(time.time() - started, 2)

        shots = plan["shots"]
        used_sources = sorted({shot["source_id"] for shot in shots})
        transitions = [shot["transition"] for shot in shots if shot.get("transition")]
        signature_source = dumps(
            {
                "seed": plan["seed"],
                "shots": [
                    (s["source_id"], s["start"], s["src_len"], s["out_len"], s["speed"], s["zoom"])
                    for s in shots
                ],
                "transitions": transitions,
                "audio_source_id": (plan.get("audio_source") or {}).get("id"),
            }
        )
        metrics = {
            "shot_count": len(shots),
            "source_count": len(used_sources),
            "average_shot_seconds": round(sum(float(s["out_len"]) for s in shots) / len(shots), 2),
            "cut_count": max(0, len(shots) - 1),
            "transition_count": len(transitions),
            "speed_min": min(float(s["speed"]) for s in shots),
            "speed_max": max(float(s["speed"]) for s in shots),
            "transitions_used": sorted(set(transitions)),
            "title_overlay": bool(plan.get("title")),
            "keep_audio": bool(plan.get("keep_audio")),
            "audio_mode": plan.get("audio_mode") or ("original" if plan.get("keep_audio", True) else "mute"),
            "audio_source_id": (plan.get("audio_source") or {}).get("id"),
            "audio_source_title": (plan.get("audio_source") or {}).get("title"),
            "encoder": final_encoder,
            "render_seconds": render_seconds,
            "render_speed": round(target / render_seconds, 2) if render_seconds > 0 else None,
            "edit_signature": hashlib.sha256(signature_source.encode("utf-8")).hexdigest()[:16],
            "shot_sources": [
                {
                    "index": s["index"],
                    "source_id": s["source_id"],
                    "source_title": s["source_title"],
                    "start": s["start"],
                    "src_len": s["src_len"],
                    "out_len": s["out_len"],
                    "speed": s["speed"],
                    "transition": s["transition"],
                }
                for s in shots
            ],
        }
        relative_path = ctx.paths.rel(final_path)
        relative_cover = ctx.paths.rel(cover_path) if cover_path.is_file() else ""
        ctx.db.execute(
            "UPDATE variants SET status='done', path=?, cover_path=?, duration=?, width=?, height=?, fps=?, "
            "filesize=?, metrics_json=?, render_seconds=?, encoder=?, finished_at=?, error=NULL WHERE id=?",
            (
                relative_path,
                relative_cover,
                info["duration"],
                info["width"],
                info["height"],
                info["fps"],
                info["filesize"],
                dumps(metrics),
                render_seconds,
                final_encoder,
                now_iso(),
                variant_id,
            ),
        )
        updated_variant = ctx.db.query_one("SELECT * FROM variants WHERE id = ?", (variant_id,))
        _write_manifest(ctx, updated_variant, batch, plan, metrics)
        progress_cb(1.0, "成片已完成")
        return {"variant_id": variant_id, "path": relative_path, "render_seconds": render_seconds}

    except CancelledError:
        ctx.db.execute(
            "UPDATE variants SET status='cancelled', finished_at=?, error=NULL WHERE id=?",
            (now_iso(), variant_id),
        )
        raise
    except Exception as exc:
        message = getattr(exc, "message", str(exc)) or "视频合成失败"
        ctx.db.execute(
            "UPDATE variants SET status='failed', error=?, finished_at=? WHERE id=?",
            (message[:500], now_iso(), variant_id),
        )
        if isinstance(exc, UserFacingError):
            raise
        raise RenderError("视频合成失败，请重试或更换素材。", str(exc)) from exc
    finally:
        remove_tree(tmp_dir)
