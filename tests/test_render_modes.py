from __future__ import annotations

import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import audio_library, library, media  # noqa: E402
from app.service import create_batch, create_context  # noqa: E402


class RenderModeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mashcut_modes_")
        self.ctx = create_context(ROOT, str(Path(self.tmp.name) / "data"), workers=1)
        if not self.ctx.env.can_render:
            self.skipTest("ffmpeg/ffprobe not available")

    def tearDown(self):
        self.ctx.jobs.shutdown()
        self.tmp.cleanup()

    def wait_batch(self, batch_id: str, timeout: float = 150.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            variants = self.ctx.db.query("SELECT * FROM variants WHERE batch_id=?", (batch_id,))
            jobs = self.ctx.db.query(
                "SELECT j.* FROM jobs j JOIN variants v ON j.payload LIKE '%' || v.id || '%' WHERE v.batch_id=?",
                (batch_id,),
            )
            if variants and all(v["status"] in ("done", "failed", "cancelled") for v in variants):
                return variants, jobs
            time.sleep(0.4)
        self.fail("render batch timed out")

    def test_horizontal_silent_source_and_muted_output(self):
        library.import_demo(self.ctx)
        demo_source = self.ctx.db.query_one("SELECT * FROM sources WHERE kind='demo' ORDER BY created_at ASC LIMIT 1")
        horizontal = Path(self.tmp.name) / "horizontal_no_audio.mp4"
        command = [
            self.ctx.env.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=s=1280x720:d=4:r=30",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28", "-pix_fmt", "yuv420p", "-an", str(horizontal),
        ]
        completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(completed.returncode, 0, completed.stdout[-1000:])
        source = library.import_local_file(self.ctx, horizontal, "横屏无声素材.mp4", kind="local", rights_confirmed=True)
        self.assertEqual(source["has_audio"], 0)
        self.assertEqual((source["width"], source["height"]), (1280, 720))

        # keep_audio=True with a silent source: the silent shot gets an anullsrc track.
        batch = create_batch(
            self.ctx,
            {
                "preset": "story", "target_duration": 10, "count": 1, "title": "",
                "keep_audio": True, "source_ids": [source["id"], demo_source["id"]],
            },
        )
        variants, jobs = self.wait_batch(batch["batch_id"])
        variant = variants[0]
        self.assertEqual(variant["status"], "done", variant.get("error") or jobs)
        out_path = self.ctx.paths.abs(variant["path"])
        info = media.probe_media(self.ctx.env.ffprobe, out_path)
        self.assertEqual((info["width"], info["height"]), (1080, 1920))
        self.assertAlmostEqual(info["duration"], 10.0, delta=0.2)
        self.assertTrue(info["has_audio"])
        plan = __import__("json").loads(variant["plan_json"])
        self.assertTrue(any(not shot["has_audio"] for shot in plan["shots"]), "planner should include the silent source")

        # keep_audio=False: no audio track in the final MP4.
        batch2 = create_batch(
            self.ctx,
            {
                "preset": "fast", "target_duration": 10, "count": 1, "title": "静音成片",
                "keep_audio": False, "source_ids": [demo_source["id"]],
            },
        )
        variants2, jobs2 = self.wait_batch(batch2["batch_id"])
        variant2 = variants2[0]
        self.assertEqual(variant2["status"], "done", variant2.get("error") or jobs2)
        info2 = media.probe_media(self.ctx.env.ffprobe, self.ctx.paths.abs(variant2["path"]))
        self.assertFalse(info2["has_audio"])
        self.assertAlmostEqual(info2["duration"], 10.0, delta=0.2)
        metrics = __import__("json").loads(variant2["metrics_json"])
        self.assertFalse(metrics["keep_audio"])

    def test_random_library_audio_replace_and_mix(self):
        import json

        library.import_demo(self.ctx)
        demo_source = self.ctx.db.query_one("SELECT * FROM sources WHERE kind='demo' ORDER BY created_at ASC LIMIT 1")
        horizontal = Path(self.tmp.name) / "silent_for_audio.mp4"
        completed = subprocess.run(
            [
                self.ctx.env.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=s=1280x720:d=4:r=30",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p", "-an", str(horizontal),
            ],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(completed.returncode, 0, completed.stdout[-1000:])
        silent_source = library.import_local_file(self.ctx, horizontal, "无声画面.mp4", kind="local", rights_confirmed=True)
        self.assertEqual(silent_source["has_audio"], 0)

        # Replace mode with a silent source proves the audio track comes from the library.
        batch = create_batch(
            self.ctx,
            {
                "preset": "fast", "target_duration": 6, "count": 2, "title": "随机音源",
                "audio_mode": "library", "source_ids": [silent_source["id"]],
            },
        )
        variants, jobs = self.wait_batch(batch["batch_id"])
        self.assertEqual(len(variants), 2)
        selected = []
        for variant in variants:
            self.assertEqual(variant["status"], "done", variant.get("error") or jobs)
            plan = json.loads(variant["plan_json"])
            metrics = json.loads(variant["metrics_json"])
            self.assertEqual(plan["audio_mode"], "library")
            self.assertFalse(plan["keep_audio"])
            self.assertIsNotNone(plan["audio_source"])
            self.assertEqual(metrics["audio_mode"], "library")
            self.assertEqual(metrics["audio_source_title"], plan["audio_source"]["title"])
            selected.append(plan["audio_source"]["id"])
            info = media.probe_media(self.ctx.env.ffprobe, self.ctx.paths.abs(variant["path"]))
            self.assertTrue(info["has_audio"], "library-replaced audio must be present even when the source is silent")
            self.assertAlmostEqual(info["duration"], 6.0, delta=0.25)
            manifest = json.loads(self.ctx.paths.abs(variant["path"]).with_suffix(".manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["edit_plan"]["audio_mode"], "library")
            self.assertEqual(manifest["edit_plan"]["audio_source"]["id"], plan["audio_source"]["id"])
            self.assertTrue(manifest["edit_plan"]["audio_source"]["title"])
        self.assertEqual(len(set(selected)), 2, "two variants should receive different library tracks")

        # Mix mode keeps the original audio and adds the randomly matched track underneath.
        batch2 = create_batch(
            self.ctx,
            {
                "preset": "fast", "target_duration": 10, "count": 1, "title": "混合音源",
                "audio_mode": "mix", "source_ids": [demo_source["id"]],
            },
        )
        variants2, jobs2 = self.wait_batch(batch2["batch_id"])
        variant2 = variants2[0]
        self.assertEqual(variant2["status"], "done", variant2.get("error") or jobs2)
        plan2 = json.loads(variant2["plan_json"])
        self.assertEqual(plan2["audio_mode"], "mix")
        self.assertTrue(plan2["keep_audio"])
        self.assertIsNotNone(plan2["audio_source"])
        info2 = media.probe_media(self.ctx.env.ffprobe, self.ctx.paths.abs(variant2["path"]))
        self.assertTrue(info2["has_audio"])
        self.assertAlmostEqual(info2["duration"], 10.0, delta=0.25)
        manifest2 = json.loads(self.ctx.paths.abs(variant2["path"]).with_suffix(".manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest2["edit_plan"]["audio_mode"], "mix")
        self.assertEqual(manifest2["edit_plan"]["audio_source"]["id"], plan2["audio_source"]["id"])

    def test_short_library_track_loops_to_target(self):
        import json

        library.import_demo(self.ctx)
        demo_source = self.ctx.db.query_one("SELECT * FROM sources WHERE kind='demo' ORDER BY created_at ASC LIMIT 1")
        for track in audio_library.list_tracks(self.ctx):
            audio_library.delete_track(self.ctx, track["id"])
        tone = Path(self.tmp.name) / "short_tone.wav"
        completed = subprocess.run(
            [
                self.ctx.env.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "sine=frequency=330:duration=2.5",
                "-c:a", "pcm_s16le", str(tone),
            ],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(completed.returncode, 0, completed.stdout[-1000:])
        imported = audio_library.import_audio(self.ctx, tone, "短配音.wav", rights_confirmed=True)
        self.assertAlmostEqual(imported["track"]["duration"], 2.5, delta=0.2)
        batch = create_batch(
            self.ctx,
            {
                "preset": "fast", "target_duration": 10, "count": 1, "title": "短音源循环",
                "audio_mode": "library", "source_ids": [demo_source["id"]],
            },
        )
        variants, jobs = self.wait_batch(batch["batch_id"], timeout=150)
        variant = variants[0]
        self.assertEqual(variant["status"], "done", variant.get("error") or jobs)
        info = media.probe_media(self.ctx.env.ffprobe, self.ctx.paths.abs(variant["path"]))
        self.assertTrue(info["has_audio"])
        self.assertAlmostEqual(info["duration"], 10.0, delta=0.25)
        plan = json.loads(variant["plan_json"])
        self.assertEqual(plan["audio_source"]["title"], "短配音")


if __name__ == "__main__":
    unittest.main(verbosity=2)
