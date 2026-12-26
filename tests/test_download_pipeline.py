from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import downloader  # noqa: E402
from app.service import create_context  # noqa: E402
from app.utils import dumps, loads, new_id, now_iso  # noqa: E402


FAKE_YTDLP = r'''
import json, shutil, sys
sys.stdout.reconfigure(encoding="utf-8")
MEDIA = r"__MEDIA__"
args = sys.argv[1:]
if "--dump-single-json" in args:
    print(json.dumps({
        "id": "987654321",
        "title": "my original clip",
        "description": "我的原创片段 · 周末出逃",
        "uploader": "my_shop",
        "uploader_url": "https://www.tiktok.com/@my_shop",
        "uploader_id": "123456789",
        "webpage_url": "https://www.tiktok.com/@my_shop/video/987654321",
        "extractor": "TikTok",
        "formats": [
            {"format_id": "download_addr-0", "format_note": "Download video, watermarked", "url": "https://example.invalid/1", "vcodec": "h264", "acodec": "aac", "height": 1080, "tbr": 3000},
            {"format_id": "play_addr", "format_note": "Direct video, watermarked", "url": "https://example.invalid/2", "vcodec": "h264", "acodec": "aac", "height": 1080, "tbr": 3000},
            {"format_id": "play_addr_h264", "format_note": "Direct video", "url": "https://example.invalid/3", "vcodec": "h264", "acodec": "aac", "height": 1080, "tbr": 1800, "filesize": 1024},
            {"format_id": "h264_720p_1", "format_note": "Playback video", "url": "https://example.invalid/4", "vcodec": "h264", "acodec": "none", "height": 720, "tbr": 1200}
        ]
    }, ensure_ascii=False))
else:
    out = args[args.index("--output") + 1]
    dest = out.replace("%(ext)s", "mp4")
    shutil.copyfile(MEDIA, dest)
    print("MC_PROGRESS|512|1024|NA|NA", flush=True)
    print("MC_PROGRESS|1024|1024|NA|NA", flush=True)
'''


class DownloadPipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mashcut_download_")
        self.root = Path(self.tmp.name)
        self.ctx = create_context(ROOT, str(self.root / "data"), workers=1)
        self.ctx.db.set_setting("handle", "my_shop")
        media_path = ROOT / "demo" / "clips" / "demo_sunset_road.mp4"
        script_path = self.root / "fake_ytdlp.py"
        script_path.write_text(FAKE_YTDLP.replace("__MEDIA__", str(media_path)), encoding="utf-8")
        self.ctx.env.ytdlp = [sys.executable, str(script_path)]
        self.ctx.env.ytdlp_exe = sys.executable
        self.source_id = new_id("src")
        now = now_iso()
        self.ctx.db.execute(
            "INSERT INTO sources(id,title,kind,origin_url,uploader,status,rights_confirmed_at,created_at,meta_json) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (self.source_id, "正在解析 TikTok 链接…", "url", "https://www.tiktok.com/@my_shop/video/987654321", "my_shop", "importing", now, now, dumps({"source_url": "https://www.tiktok.com/@my_shop/video/987654321"})),
        )

    def tearDown(self):
        self.ctx.jobs.shutdown()
        self.tmp.cleanup()

    def test_download_source_with_fake_ytdlp_validates_and_imports(self):
        progress = []
        result = downloader.download_source(
            self.ctx,
            self.source_id,
            "https://www.tiktok.com/@my_shop/video/987654321",
            lambda p, s: progress.append((p, s)),
            type("Event", (), {"is_set": lambda self: False})(),
            lambda proc: None,
        )
        self.assertEqual(result["source_id"], self.source_id)
        self.assertEqual(result["uploader"], "my_shop")
        row = self.ctx.db.query_one("SELECT * FROM sources WHERE id=?", (self.source_id,))
        self.assertEqual(row["status"], "ready")
        self.assertEqual(row["uploader"], "my_shop")
        self.assertEqual(row["title"], "我的原创片段 · 周末出逃")
        self.assertEqual(row["platform_id"], "987654321")
        self.assertEqual(row["origin_url"], "https://www.tiktok.com/@my_shop/video/987654321")
        self.assertAlmostEqual(row["duration"], 8.0, places=2)
        self.assertEqual(row["width"], 1080)
        self.assertEqual(row["height"], 1920)
        self.assertEqual(row["has_audio"], 1)
        self.assertTrue(row["sha256"])
        self.assertTrue(row["rights_confirmed_at"])
        file_path = self.ctx.paths.abs(row["path"])
        self.assertTrue(file_path.is_file())
        self.assertGreater(file_path.stat().st_size, 100_000)
        self.assertTrue(self.ctx.paths.abs(row["thumb_path"]).is_file())
        meta = loads(row["meta_json"], {})
        self.assertTrue(meta["watermark_free_source"])
        self.assertFalse(meta["selected_format"]["watermarked"])
        self.assertEqual(meta["selected_format"]["format_id"], "play_addr_h264")
        self.assertNotIn("download_addr", json.dumps(meta))
        self.assertGreaterEqual(len(progress), 2)
        self.assertEqual(progress[-1][0], 1.0)
        # temp import directory was cleaned up
        self.assertEqual([p for p in self.ctx.paths.tmp.iterdir() if p.name.startswith("import_")], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
