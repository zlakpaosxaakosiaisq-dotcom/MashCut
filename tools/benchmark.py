"""Reproducible local render benchmark using the synthetic demo footage."""
from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import library  # noqa: E402
from app.service import create_batch, create_context  # noqa: E402


def run_case(workers: int, count: int, target: float, label: str, preset: str = "fast", audio_mode: str = "") -> dict:
    data_dir = ROOT / "_scratch" / f"bench_{label}"
    if data_dir.exists():
        shutil.rmtree(data_dir)
    ctx = create_context(ROOT, str(data_dir), workers=workers)
    try:
        library.import_demo(ctx)
        started = time.perf_counter()
        batch = create_batch(
            ctx,
            {
                "preset": preset, "target_duration": target, "count": count, "title": "周末出逃",
                "keep_audio": True, **({"audio_mode": audio_mode} if audio_mode else {}),
            },
        )
        deadline = time.time() + 300
        variants = []
        while time.time() < deadline:
            variants = ctx.db.query("SELECT * FROM variants WHERE batch_id=?", (batch["batch_id"],))
            if len(variants) == count and all(v["status"] in ("done", "failed", "cancelled") for v in variants):
                break
            time.sleep(0.15)
        wall = round(time.perf_counter() - started, 2)
        result = {
            "label": label,
            "preset": preset,
            "audio_mode": audio_mode or "original",
            "workers": workers,
            "count": count,
            "target_seconds": target,
            "wall_seconds": wall,
            "encoder": ctx.env.encoder,
            "cpu_count": __import__("os").cpu_count(),
            "variants": [
                {
                    "status": v["status"],
                    "duration": v["duration"],
                    "width": v["width"],
                    "height": v["height"],
                    "filesize": v["filesize"],
                    "render_seconds": v["render_seconds"],
                    "metrics": json.loads(v["metrics_json"] or "{}").get("render_speed"),
                }
                for v in variants
            ],
        }
        if variants and variants[0]["status"] == "done":
            result["aggregate_realtime_speed"] = round(sum(v["duration"] for v in variants) / wall, 2)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return result
    finally:
        ctx.jobs.shutdown()


def main() -> None:
    results = {
        "note": "Synthetic 1080x1920 30fps demo clips; actual speed depends on CPU/GPU, source codecs and selected options.",
        "single": run_case(1, 1, 10, "single"),
        "parallel": run_case(2, 2, 10, "parallel"),
        "story_15": run_case(1, 1, 15, "story_15", "story"),
        "promo_15": run_case(1, 1, 15, "promo_15", "promo"),
        "fast_30": run_case(1, 1, 30, "fast_30", "fast"),
        "library_10": run_case(1, 1, 10, "library_10", "fast", "library"),
    }
    out = ROOT / "docs" / "benchmark.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Saved", out)


if __name__ == "__main__":
    main()
