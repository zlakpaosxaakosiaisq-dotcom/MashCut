from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import audio_library  # noqa: E402
from app.server import make_server  # noqa: E402
from app.service import create_context  # noqa: E402


URL = "https://www.tiktok.com/@sound_creator/video/7412345678901234567"
FAKE_YTDLP = r'''
import json
import shutil
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
mode = sys.argv[1]
args = sys.argv[2:]
media = Path(r"__MEDIA__")
silent = Path(r"__SILENT__")
log = Path(r"__LOG__")
with log.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps({"mode": mode, "args": args}, ensure_ascii=False) + "\n")

if "--dump-single-json" in args:
    if mode == "probe-private":
        print("ERROR: Video is private", file=sys.stderr)
        raise SystemExit(1)
    if mode == "playlist":
        print(json.dumps({"_type": "playlist", "entries": [{"id": "1"}]}))
        raise SystemExit(0)
    info = {
        "id": "7412345678901234567",
        "title": "TikTok video",
        "description": "原创配乐 · 夏日通勤",
        "track": "original sound",
        "artist": "",
        "uploader": "sound_creator",
        "uploader_url": "https://www.tiktok.com/@sound_creator",
        "webpage_url": "__URL__",
        "extractor": "TikTok",
        "formats": [],
    }
    if mode == "track":
        info.update({"track": "Summer Commute", "artist": "DJ Test", "description": "另一个描述"})
    print(json.dumps(info, ensure_ascii=False))
    raise SystemExit(0)

if mode == "download-unavailable":
    print("ERROR: Video unavailable", file=sys.stderr)
    raise SystemExit(1)

output = args[args.index("--output") + 1]
destination = Path(output.replace("%(ext)s", "m4a"))
shutil.copyfile(silent if mode == "no-audio" else media, destination)
print("Downloaded", flush=True)
'''


class AudioUrlImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mashcut_audio_url_")
        self.root = Path(self.tmp.name)
        self.ctx = create_context(ROOT, str(self.root / "data"), workers=1)
        if not self.ctx.env.ffmpeg or not self.ctx.env.ffprobe:
            self.skipTest("ffmpeg/ffprobe not available")
        self.media = self.root / "source.m4a"
        self.silent = self.root / "silent.mp4"
        self._ffmpeg([
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2.5",
            "-c:a", "aac", "-b:a", "128k", str(self.media),
        ])
        self._ffmpeg([
            "-f", "lavfi", "-i", "color=c=black:s=64x64:d=0.8:r=10",
            "-an", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(self.silent),
        ])
        self.log = self.root / "ytdlp_calls.jsonl"
        self.script = self.root / "fake_ytdlp.py"
        self.script.write_text(
            FAKE_YTDLP.replace("__MEDIA__", str(self.media))
            .replace("__SILENT__", str(self.silent))
            .replace("__LOG__", str(self.log))
            .replace("__URL__", URL),
            encoding="utf-8",
        )
        self.use_fake("normal")

    def tearDown(self):
        self.ctx.jobs.shutdown()
        self.tmp.cleanup()

    def _ffmpeg(self, args: list[str]) -> None:
        completed = subprocess.run(
            [self.ctx.env.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertEqual(completed.returncode, 0, completed.stdout[-1000:])

    def use_fake(self, mode: str) -> None:
        self.ctx.env.ytdlp = [sys.executable, str(self.script), mode]
        self.ctx.env.ytdlp_exe = sys.executable

    def calls(self) -> list[dict]:
        if not self.log.is_file():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def track_count(self) -> int:
        return len(audio_library.list_tracks(self.ctx))

    def test_share_text_import_metadata_dedupe_and_temp_cleanup(self):
        before = self.track_count()
        share_text = f"这个声音太好听了 {URL}?is_from_webapp=1，快来听"
        result = audio_library.import_from_url(self.ctx, share_text, rights_confirmed=True)
        self.assertFalse(result["duplicate"])
        track = result["track"]
        self.assertEqual(track["title"], "原创配乐 · 夏日通勤")
        self.assertEqual(track["author"], "@sound_creator")
        self.assertEqual(track["source"], "tiktok")
        self.assertEqual(track["license"], "")
        self.assertEqual(track["source_url"], URL)
        self.assertEqual(track["url"], f"/api/audio/{track['id']}/file")
        self.assertAlmostEqual(track["duration"], 2.5, delta=0.2)
        self.assertTrue(track["file"].endswith(".m4a"))
        self.assertTrue(self.ctx.paths.audio.joinpath(track["file"]).is_file())
        self.assertEqual(self.track_count(), before + 1)

        calls = self.calls()
        self.assertEqual(len(calls), 2)
        probe, download = calls
        self.assertIn("--dump-single-json", probe["args"])
        self.assertIn("--ignore-config", probe["args"])
        self.assertIn("--no-playlist", probe["args"])
        self.assertIn("--ignore-config", download["args"])
        self.assertEqual(download["args"][download["args"].index("--format") + 1], "bestaudio/best")
        self.assertEqual(download["args"][download["args"].index("--max-filesize") + 1], "512M")
        self.assertIn(f"{URL}?is_from_webapp=1", download["args"])
        self.assertFalse(any(arg.lower().startswith("--cookies") for arg in download["args"]))
        self.assertEqual(list(self.ctx.paths.tmp.glob("audio_url_*")), [])

        duplicate = audio_library.import_from_url(self.ctx, URL, rights_confirmed=True)
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["track"]["id"], track["id"])
        self.assertIn("原创配乐 · 夏日通勤", duplicate["message"])
        self.assertEqual(self.track_count(), before + 1)
        self.assertEqual(len(self.calls()), 4)
        self.assertEqual(list(self.ctx.paths.tmp.glob("audio_url_*")), [])

    def test_rights_gate_and_url_validation(self):
        with self.assertRaises(audio_library.AudioLibraryError) as caught:
            audio_library.import_from_url(self.ctx, URL, rights_confirmed=False)
        self.assertIn("勾选", caught.exception.message)

        self.assertEqual(
            audio_library._tiktok_audio_url("复制打开 https://vm.tiktok.com/ZMabc123/，看看这个声音"),
            "https://vm.tiktok.com/ZMabc123/",
        )
        self.assertEqual(
            audio_library._tiktok_audio_url("www.tiktok.com/@sound_creator/video/123"),
            "https://www.tiktok.com/@sound_creator/video/123",
        )
        invalid_cases = [
            ("https://example.com/@sound_creator/video/1", "tiktok.com"),
            ("https://www.tiktok.com/", "首页"),
            (f"{URL}\n{URL.replace('7412345678901234567', '7412345678901234568')}", "一次只能导入一条"),
        ]
        for value, expected in invalid_cases:
            with self.subTest(value=value):
                with self.assertRaises(audio_library.AudioLibraryError) as caught:
                    audio_library.import_from_url(self.ctx, value, rights_confirmed=True)
                self.assertIn(expected, caught.exception.message)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.track_count(), 4)

    def test_named_track_and_artist_take_priority(self):
        self.use_fake("track")
        result = audio_library.import_from_url(self.ctx, URL, rights_confirmed=True)
        track = result["track"]
        self.assertEqual(track["title"], "Summer Commute")
        self.assertEqual(track["author"], "DJ Test")
        self.assertEqual(track["source"], "tiktok")
        self.assertEqual(track["source_url"], URL)

    def test_failures_are_user_facing_and_leave_library_unchanged(self):
        before = self.track_count()
        cases = [
            ("probe-private", 1, "私密"),
            ("playlist", 1, "只支持单条"),
            ("download-unavailable", 2, "不可用"),
            ("no-audio", 2, "没有可用的音轨"),
        ]
        for mode, expected_calls, expected in cases:
            with self.subTest(mode=mode):
                self.log.unlink(missing_ok=True)
                self.use_fake(mode)
                with self.assertRaises(audio_library.AudioLibraryError) as caught:
                    audio_library.import_from_url(self.ctx, URL, rights_confirmed=True)
                self.assertIn(expected, caught.exception.message)
                self.assertEqual(len(self.calls()), expected_calls)
                self.assertEqual(self.track_count(), before)
                self.assertEqual(list(self.ctx.paths.tmp.glob("audio_url_*")), [])

        self.use_fake("normal")
        with mock.patch.object(audio_library, "MAX_URL_AUDIO_BYTES", 100):
            with self.assertRaises(audio_library.AudioLibraryError) as caught:
                audio_library.import_from_url(self.ctx, URL, rights_confirmed=True)
        self.assertIn("超过", caught.exception.message)
        self.assertEqual(self.track_count(), before)
        self.assertEqual(list(self.ctx.paths.tmp.glob("audio_url_*")), [])

    def test_missing_ytdlp_has_clear_error(self):
        self.ctx.env.ytdlp = None
        with self.assertRaises(audio_library.AudioLibraryError) as caught:
            audio_library.import_from_url(self.ctx, URL, rights_confirmed=True)
        self.assertIn("yt-dlp", caught.exception.message)
        self.assertEqual(self.calls(), [])

    def test_http_endpoint_imports_dedupes_and_serves_audio(self):
        server = make_server(self.ctx, "127.0.0.1", 0)
        port = server.server_address[1]
        base_url = f"http://127.0.0.1:{port}"
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()

        def request(method: str, path: str, body: dict | None = None) -> tuple[int, dict, bytes]:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
            headers = {"X-MC-Token": server.token}
            if data is not None:
                headers["Content-Type"] = "application/json"
            req = urllib.request.Request(base_url + path, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=30) as response:
                    return response.status, dict(response.headers.items()), response.read()
            except urllib.error.HTTPError as exc:
                return exc.code, dict(exc.headers.items()), exc.read()

        try:
            status, _, body = request("POST", "/api/audio/url", {"url": URL, "confirm": False})
            self.assertEqual(status, 400)
            self.assertIn("勾选", json.loads(body)["error"])

            status, _, body = request("POST", "/api/audio/url", {"url": "https://example.com/audio", "confirm": True})
            self.assertEqual(status, 400)
            self.assertIn("tiktok.com", json.loads(body)["error"])

            before = self.track_count()
            status, _, body = request("POST", "/api/audio/url", {"url": URL, "confirm": True})
            self.assertEqual(status, 200, body[:300])
            payload = json.loads(body)
            self.assertTrue(payload["ok"])
            self.assertFalse(payload["duplicate"])
            track = payload["track"]
            self.assertEqual(track["source"], "tiktok")
            self.assertEqual(track["title"], "原创配乐 · 夏日通勤")
            self.assertEqual(self.track_count(), before + 1)

            status, headers, audio_bytes = request("GET", track["url"])
            self.assertEqual(status, 200)
            self.assertEqual(headers.get("Content-Type"), "audio/mp4")
            self.assertGreater(len(audio_bytes), 1000)

            status, _, state_bytes = request("GET", "/api/state")
            self.assertEqual(status, 200)
            state = json.loads(state_bytes)
            self.assertTrue(any(item["id"] == track["id"] and item["source"] == "tiktok" for item in state["audio_tracks"]))

            status, _, body = request("POST", "/api/audio/url", {"url": URL, "confirm": True})
            self.assertEqual(status, 200)
            duplicate = json.loads(body)
            self.assertTrue(duplicate["duplicate"])
            self.assertEqual(duplicate["track"]["id"], track["id"])
            self.assertEqual(self.track_count(), before + 1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
