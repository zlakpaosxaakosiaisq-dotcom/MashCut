"""Generate original, synthetic demo footage for MashCut (no third-party content)."""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "demo" / "clips"
FONT_BOLD = "C:/Windows/Fonts/msyhbd.ttc"
FONT_REG = "C:/Windows/Fonts/msyh.ttc"

THEMES = [
    {
        "key": "sunset-road",
        "file": "demo_sunset_road.mp4",
        "title": "示例 · 落日公路",
        "subtitle": "ROAD TRIP · GOLDEN HOUR",
        "duration": 8.0,
        "colors": ["#FF9966", "#FF5E62", "#8A2E6E", "#211633"],
        "accent": "#FFE08A",
        "type": "linear",
        "speed": 0.045,
        "tones": [196.0, 246.94, 293.66],
    },
    {
        "key": "city-night",
        "file": "demo_city_night.mp4",
        "title": "示例 · 城市夜行",
        "subtitle": "CITY AFTER DARK · 08:42 PM",
        "duration": 9.0,
        "colors": ["#172A45", "#2F5D8C", "#7D5BA6", "#FF7A8A"],
        "accent": "#72F1E5",
        "type": "radial",
        "speed": 0.06,
        "tones": [164.81, 207.65, 246.94],
    },
    {
        "key": "coffee-morning",
        "file": "demo_coffee_morning.mp4",
        "title": "示例 · 咖啡时刻",
        "subtitle": "SLOW MORNING · 09:15 AM",
        "duration": 7.0,
        "colors": ["#3E2723", "#6D4C41", "#C69C7B", "#F3DDC0"],
        "accent": "#FFD28A",
        "type": "spiral",
        "speed": 0.035,
        "tones": [220.0, 277.18, 329.63],
    },
    {
        "key": "move-daily",
        "file": "demo_move_daily.mp4",
        "title": "示例 · 运动日常",
        "subtitle": "MOVE DAILY · KEEP GOING",
        "duration": 8.0,
        "colors": ["#0F2027", "#203A43", "#2C5364", "#9BE15D"],
        "accent": "#C8FF4D",
        "type": "circular",
        "speed": 0.065,
        "tones": [174.61, 220.0, 261.63],
    },
]


def rgba(hex_color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    value = hex_color.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16), alpha


def font(path: str, size: int):
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.truetype(FONT_REG, size)


def make_overlay(theme: dict, index: int, out_path: Path) -> None:
    width, height = 1080, 1920
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    accent = theme["accent"]
    accent_rgb = rgba(accent, 255)
    white = (250, 250, 246, 255)
    soft_white = (250, 250, 246, 170)

    # translucent graphic shapes
    draw.ellipse((650, 150, 1160, 660), fill=rgba(accent, 54))
    draw.ellipse((790, 290, 1040, 540), outline=rgba("#FFFFFF", 95), width=4)
    draw.rounded_rectangle((74, 74, 1006, 1846), radius=64, outline=rgba("#FFFFFF", 46), width=3)

    # index block
    draw.rounded_rectangle((96, 112, 520, 404), radius=44, fill=(8, 12, 10, 128), outline=rgba("#FFFFFF", 60), width=2)
    draw.text((132, 106), f"{index:02d}", font=font(FONT_BOLD, 184), fill=accent_rgb)
    draw.text((138, 332), "MASH CUT  /  DEMO CLIP", font=font(FONT_BOLD, 25), fill=soft_white)

    # top-right pill
    draw.rounded_rectangle((770, 116, 992, 174), radius=29, fill=(8, 12, 10, 140), outline=rgba("#FFFFFF", 60), width=2)
    draw.text((800, 128), "9:16  ·  1080P", font=font(FONT_BOLD, 24), fill=white)

    # side caption
    side_font = font(FONT_BOLD, 24)
    label = "ORIGINAL FOOTAGE  /  SYNTHETIC DEMO"
    for i, char in enumerate(label):
        draw.text((946, 760 + i * 28), char, font=side_font, fill=(255, 255, 255, 96))

    # bottom glass panel
    panel = (66, 1230, 1014, 1790)
    draw.rounded_rectangle(panel, radius=52, fill=(7, 11, 9, 148), outline=rgba("#FFFFFF", 74), width=2)
    draw.rounded_rectangle((112, 1302, 192, 1318), radius=8, fill=accent_rgb)
    draw.text((112, 1348), theme["title"], font=font(FONT_BOLD, 118), fill=white)
    draw.text((118, 1524), theme["subtitle"], font=font(FONT_BOLD, 31), fill=accent_rgb)
    draw.text((118, 1604), "合成演示素材 · 不含任何第三方内容", font=font(FONT_REG, 30), fill=(250, 250, 246, 178))

    # progress motif
    draw.rounded_rectangle((118, 1688, 908, 1700), radius=6, fill=(255, 255, 255, 46))
    draw.rounded_rectangle((118, 1688, 118 + int(790 * (0.38 + index * 0.11)), 1700), radius=6, fill=accent_rgb)

    # small corner ticks
    for x, y, dx, dy in ((128, 1908, 1, -1), (952, 1908, -1, -1), (128, 192, 1, 1), (952, 192, -1, 1)):
        draw.line((x, y, x + dx * 34, y), fill=rgba(accent, 150), width=3)
        draw.line((x, y, x, y + dy * 34), fill=rgba(accent, 150), width=3)

    image.save(out_path, "PNG")


def run(command: list[str]) -> None:
    completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    if completed.returncode != 0:
        raise RuntimeError(f"ffmpeg failed:\n{completed.stdout[-3000:]}")


def make_clip(theme: dict, index: int, overlay: Path, out: Path) -> None:
    duration = float(theme["duration"])
    colors = theme["colors"]
    gradient = (
        f"gradients=s=1080x1920:r=30:c0={colors[0]}:c1={colors[1]}:c2={colors[2]}:c3={colors[3]}:n=4:"
        f"x0=0:y0=0:x1=1080:y1=1920:speed={theme['speed']}:type={theme['type']}:d={duration}:seed={17 + index}"
    )
    tones = theme["tones"]
    audio_inputs = []
    for tone in tones:
        audio_inputs += ["-f", "lavfi", "-i", f"sine=frequency={tone}:duration={duration}:sample_rate=48000"]
    audio_labels = "".join(f"[{i + 2}:a]" for i in range(len(tones)))
    audio_filter = (
        f"{audio_labels}amix=inputs={len(tones)}:normalize=1,volume=0.42,tremolo=f=0.28:d=0.25,"
        f"aecho=0.8:0.6:140:0.22,afade=t=in:st=0:d=0.35,afade=t=out:st={duration - 0.65:.2f}:d=0.65[a]"
    )
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", gradient,
        "-loop", "1", "-framerate", "30", "-t", f"{duration}", "-i", str(overlay),
        *audio_inputs,
        "-filter_complex", f"[0:v][1:v]overlay=0:0:shortest=1,format=yuv420p[v];{audio_filter}",
        "-map", "[v]", "-map", "[a]", "-t", f"{duration}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-movflags", "+faststart",
        str(out),
    ]
    run(command)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = []
    with tempfile.TemporaryDirectory(prefix="mashcut_demo_") as tmp:
        tmp_dir = Path(tmp)
        for index, theme in enumerate(THEMES, start=1):
            overlay = tmp_dir / f"overlay_{index}.png"
            make_overlay(theme, index, overlay)
            out = OUT / theme["file"]
            print(f"Generating {out.name} ...", flush=True)
            make_clip(theme, index, overlay, out)
            manifest.append(
                {
                    "key": theme["key"],
                    "file": theme["file"],
                    "title": theme["title"],
                    "subtitle": theme["subtitle"],
                    "duration": theme["duration"],
                    "synthetic": True,
                    "note": "工具生成的合成演示素材，不含任何第三方内容。",
                }
            )
    (OUT / "demo.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Demo assets ready:", OUT)


if __name__ == "__main__":
    main()
