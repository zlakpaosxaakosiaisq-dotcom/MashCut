from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import audio_library  # noqa: E402
from app.service import create_context  # noqa: E402


class AudioLibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mashcut_audio_")
        self.ctx = create_context(ROOT, str(Path(self.tmp.name) / "data"), workers=1)
        if not self.ctx.env.ffmpeg or not self.ctx.env.ffprobe:
            self.skipTest("ffmpeg/ffprobe not available")

    def tearDown(self):
        self.ctx.jobs.shutdown()
        self.tmp.cleanup()

    def make_tone(self, name: str, frequency: float = 523.25, duration: float = 2.0) -> Path:
        path = Path(self.tmp.name) / name
        completed = subprocess.run(
            [
                self.ctx.env.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", f"sine=frequency={frequency}:duration={duration}",
                "-c:a", "pcm_s16le", str(path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertEqual(completed.returncode, 0, completed.stdout[-800:])
        return path

    def test_seeded_library_and_random_deal(self):
        tracks = audio_library.list_tracks(self.ctx)
        self.assertEqual(len(tracks), 4)
        self.assertTrue(all(track["source"] == "seed" for track in tracks))
        self.assertTrue(all(track["license"] in ("Public domain", "CC0") for track in tracks))
        self.assertTrue(all(self.ctx.paths.audio.joinpath(track["file"]).is_file() for track in tracks))
        self.assertGreater(audio_library.stats(self.ctx, tracks)["total_duration"], 100)

        first = [t["id"] for t in audio_library.pick_batch(self.ctx, 3, seed=42)]
        second = [t["id"] for t in audio_library.pick_batch(self.ctx, 3, seed=42)]
        self.assertEqual(first, second)
        self.assertEqual(len(set(first)), 3)
        four = [t["id"] for t in audio_library.pick_batch(self.ctx, 4, seed=42)]
        self.assertEqual(len(set(four)), 4)
        seven = [t["id"] for t in audio_library.pick_batch(self.ctx, 7, seed=42)]
        self.assertEqual(len(seven), 7)
        self.assertTrue(all(a != b for a, b in zip(seven, seven[1:])), seven)
        self.assertEqual(len(set(seven[:4])), 4)

        # Seeding is a one-time bootstrap; deleting all tracks must not resurrect them.
        audio_library.ensure_seeded(self.ctx)
        self.assertEqual(len(audio_library.list_tracks(self.ctx)), 4)
        for track in audio_library.list_tracks(self.ctx):
            audio_library.delete_track(self.ctx, track["id"])
        audio_library.ensure_seeded(self.ctx)
        self.assertEqual(audio_library.list_tracks(self.ctx), [])
        with self.assertRaises(audio_library.AudioLibraryError):
            audio_library.pick_batch(self.ctx, 1, seed=1)

    def test_import_dedupe_rename_scan_delete(self):
        wav = self.make_tone("我的配音.wav", 523.25, 2.0)
        result = audio_library.import_audio(self.ctx, wav, "我的配音.wav", rights_confirmed=True)
        self.assertFalse(result["duplicate"])
        track = result["track"]
        self.assertEqual(track["title"], "我的配音")
        self.assertEqual(track["source"], "upload")
        self.assertAlmostEqual(track["duration"], 2.0, delta=0.15)
        self.assertTrue(self.ctx.paths.audio.joinpath(track["file"]).is_file())
        self.assertTrue(track["file"].endswith(".m4a"))
        self.assertEqual(len(audio_library.list_tracks(self.ctx)), 5)

        duplicate_path = self.make_tone("重复.wav", 523.25, 2.0)
        duplicate = audio_library.import_audio(self.ctx, duplicate_path, "重复.wav", rights_confirmed=True)
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["track"]["id"], track["id"])
        self.assertEqual(len(audio_library.list_tracks(self.ctx)), 5)

        bad = Path(self.tmp.name) / "not_audio.mp3"
        bad.write_text("this is not audio", encoding="utf-8")
        with self.assertRaises(audio_library.AudioLibraryError):
            audio_library.import_audio(self.ctx, bad, "not_audio.mp3", rights_confirmed=True)
        self.assertEqual(len(audio_library.list_tracks(self.ctx)), 5)

        renamed = audio_library.rename_track(self.ctx, track["id"], "开场配音")
        self.assertEqual(renamed["title"], "开场配音")
        with self.assertRaises(audio_library.AudioLibraryError):
            audio_library.rename_track(self.ctx, track["id"], "   ")

        # Manual drop into data/audio + scan. Use a distinct tone so sha1 dedupe won't skip it.
        manual = self.make_tone("手放音源.wav", 440.0, 1.5)
        manual_out = self.ctx.paths.audio / "手放音源.m4a"
        subprocess.run(
            [
                self.ctx.env.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(manual), "-c:a", "aac", "-b:a", "128k", str(manual_out),
            ],
            check=True,
        )
        scanned = audio_library.scan_audio_dir(self.ctx)
        self.assertEqual(scanned["added"], 1)
        self.assertEqual(scanned["count"], 6)
        self.assertEqual(audio_library.scan_audio_dir(self.ctx)["added"], 0)
        scanned_track = next(t for t in audio_library.list_tracks(self.ctx) if t["file"] == "手放音源.m4a")
        self.assertEqual(scanned_track["source"], "scan")

        audio_library.delete_track(self.ctx, track["id"])
        self.assertFalse(self.ctx.paths.audio.joinpath(track["file"]).exists())
        self.assertEqual(len(audio_library.list_tracks(self.ctx)), 5)

    def test_video_upload_extracts_audio(self):
        video = ROOT / "demo" / "clips" / "demo_coffee_morning.mp4"
        copy_path = Path(self.tmp.name) / "带音轨的视频.mp4"
        shutil.copy2(video, copy_path)
        result = audio_library.import_audio(self.ctx, copy_path, "带音轨的视频.mp4", rights_confirmed=True)
        self.assertFalse(result["duplicate"])
        self.assertGreater(result["track"]["duration"], 6.5)
        self.assertEqual(result["track"]["source"], "upload")
        self.assertEqual(len(audio_library.list_tracks(self.ctx)), 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
