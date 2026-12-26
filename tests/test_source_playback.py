from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import service  # noqa: E402
from app.server import _video_content_type  # noqa: E402
from app.utils import now_iso  # noqa: E402


class SourcePlaybackContractTests(unittest.TestCase):
    def test_video_content_types_follow_the_imported_container(self):
        expected = {
            ".mp4": "video/mp4",
            ".m4v": "video/mp4",
            ".mov": "video/quicktime",
            ".webm": "video/webm",
            ".mkv": "video/x-matroska",
            ".avi": "video/x-msvideo",
            ".bin": "application/octet-stream",
        }
        for suffix, mime in expected.items():
            with self.subTest(suffix=suffix):
                self.assertEqual(_video_content_type(Path(f"original{suffix}")), mime)

    def test_video_url_is_only_exposed_for_ready_sources_with_a_file(self):
        def row(status: str, path: str | None) -> dict:
            return {
                "id": "src_playback",
                "title": "可播放素材",
                "kind": "local",
                "status": status,
                "path": path,
                "created_at": now_iso(),
            }

        public = service._public_source(row("ready", "library/src_playback/original.mp4"), None)
        self.assertEqual(public["video_url"], "/api/sources/src_playback/video")
        for status, path in (("importing", "library/src_playback/original.mp4"), ("failed", None), ("ready", None)):
            with self.subTest(status=status, path=path):
                self.assertIsNone(service._public_source(row(status, path), None)["video_url"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
