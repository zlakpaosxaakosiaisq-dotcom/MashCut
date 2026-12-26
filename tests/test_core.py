from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import downloader, media, remix  # noqa: E402
from app.service import create_context  # noqa: E402
from app.utils import dumps, new_id, now_iso  # noqa: E402


SAMPLE_SOURCES = [
    {"id": "s1", "title": "素材一", "duration": 8.0, "has_audio": True, "path": "a.mp4"},
    {"id": "s2", "title": "素材二", "duration": 9.0, "has_audio": True, "path": "b.mp4"},
    {"id": "s3", "title": "素材三", "duration": 7.0, "has_audio": False, "path": "c.mp4"},
    {"id": "s4", "title": "素材四", "duration": 8.0, "has_audio": True, "path": "d.mp4"},
]


class UrlAndHandleTests(unittest.TestCase):
    def test_accepts_common_tiktok_urls(self):
        self.assertEqual(
            downloader.normalize_tiktok_url("https://www.tiktok.com/@my_shop/video/1234567890?is_from_webapp=1"),
            "https://www.tiktok.com/@my_shop/video/1234567890?is_from_webapp=1",
        )
        self.assertEqual(
            downloader.normalize_tiktok_url("www.tiktok.com/@my_shop/video/123"),
            "https://www.tiktok.com/@my_shop/video/123",
        )
        self.assertEqual(
            downloader.normalize_tiktok_url("https://vm.tiktok.com/ZMabc123/"),
            "https://vm.tiktok.com/ZMabc123/",
        )
        self.assertEqual(
            downloader.normalize_tiktok_url("https://m.tiktok.com/v/123.html"),
            "https://m.tiktok.com/v/123.html",
        )

    def test_rejects_other_sites_and_unsafe_urls(self):
        for value in (
            "https://example.com/@my_shop/video/123",
            "https://tiktok.com.evil.example/@my_shop/video/123",
            "ftp://www.tiktok.com/@my_shop/video/123",
            "https://user:pass@www.tiktok.com/@my_shop/video/123",
            "https://www.tiktok.com:8443/@my_shop/video/123",
            "https://www.tiktok.com/",
            "",
        ):
            with self.subTest(value=value):
                with self.assertRaises(downloader.DownloadError):
                    downloader.normalize_tiktok_url(value)

    def test_splits_share_text_and_deduplicates(self):
        text = (
            "看看这个 https://vm.tiktok.com/ZMabc/ 还有 "
            "https://www.tiktok.com/@my_shop/video/123?x=1 "
            "https://vm.tiktok.com/ZMabc/"
        )
        urls = downloader.split_urls(text)
        self.assertEqual(
            urls,
            ["https://vm.tiktok.com/ZMabc/", "https://www.tiktok.com/@my_shop/video/123?x=1"],
        )
        self.assertEqual(len(downloader.split_urls("www.tiktok.com/@a/video/1\nwww.tiktok.com/@a/video/2")), 2)

    def test_handle_normalization_and_extraction(self):
        self.assertEqual(downloader.normalize_handle("@My_Studio"), "My_Studio")
        self.assertEqual(
            downloader.normalize_handle("https://www.tiktok.com/@my.studio?lang=zh"),
            "my.studio",
        )
        with self.assertRaises(downloader.DownloadError):
            downloader.normalize_handle("https://example.com/@someone")
        with self.assertRaises(downloader.DownloadError):
            downloader.normalize_handle("not a handle!")

        info = {
            "uploader": "my_studio",
            "uploader_url": "https://www.tiktok.com/@my_studio",
            "uploader_id": "123456789",
        }
        self.assertEqual(downloader.handle_from_info(info), "my_studio")
        info2 = {"uploader_url": "https://www.tiktok.com/@another.creator"}
        self.assertEqual(downloader.handle_from_info(info2), "another.creator")
        with self.assertRaises(downloader.DownloadError):
            downloader.handle_from_info({"uploader_id": "123456789"})


class FormatSelectionTests(unittest.TestCase):
    def test_skips_watermarked_and_download_addr_formats(self):
        info = {
            "formats": [
                {
                    "format_id": "download_addr-0", "format_note": "Download video", "url": "https://x/1",
                    "vcodec": "h264", "acodec": "aac", "height": 1080,
                },
                {
                    "format_id": "play_addr", "format_note": "Direct video, watermarked", "url": "https://x/2",
                    "vcodec": "h264", "acodec": "aac", "height": 1080,
                },
                {
                    "format_id": "play_addr_h264", "format_note": "Direct video", "url": "https://x/3",
                    "vcodec": "h264", "acodec": "aac", "height": 540, "tbr": 900,
                },
                {
                    "format_id": "h264_1080p_1", "format_note": "Playback video", "url": "https://x/4",
                    "vcodec": "h264", "acodec": "none", "height": 1080, "tbr": 1500,
                },
            ]
        }
        selector, selected, has_audio = downloader.select_nonwatermarked_format(info)
        self.assertEqual(selected["format_id"], "h264_1080p_1")
        self.assertEqual(selector, "h264_1080p_1+bestaudio/h264_1080p_1")
        self.assertFalse(has_audio)

    def test_prefers_combined_audio_when_resolution_ties(self):
        info = {
            "formats": [
                {"format_id": "v1080", "format_note": "Playback video", "url": "https://x/1", "vcodec": "h264", "acodec": "none", "height": 1080, "tbr": 1000},
                {"format_id": "a1080", "format_note": "Direct video", "url": "https://x/2", "vcodec": "h264", "acodec": "aac", "height": 1080, "tbr": 1000},
            ]
        }
        selector, selected, has_audio = downloader.select_nonwatermarked_format(info)
        self.assertEqual(selected["format_id"], "a1080")
        self.assertEqual(selector, "a1080")
        self.assertTrue(has_audio)

    def test_stops_when_only_watermarked_or_save_endpoint_exists(self):
        info = {
            "formats": [
                {"format_id": "download_addr-0", "format_note": "Download video, watermarked", "url": "https://x/1", "vcodec": "h264", "acodec": "aac", "height": 1080},
                {"format_id": "play_addr", "format_note": "Direct video, watermarked", "url": "https://x/2", "vcodec": "h264", "acodec": "aac", "height": 1080},
            ]
        }
        with self.assertRaises(downloader.DownloadError) as ctx:
            downloader.select_nonwatermarked_format(info)
        self.assertIn("不会去除水印", ctx.exception.message)

    def test_no_video_formats_raises(self):
        with self.assertRaises(downloader.DownloadError):
            downloader.select_nonwatermarked_format({"formats": [{"format_id": "audio", "vcodec": "none", "url": "https://x"}]})


class DownloadGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mashcut_guard_")
        self.ctx = create_context(ROOT, str(Path(self.tmp.name) / "data"), workers=1)
        self.ctx.db.set_setting("handle", "my_shop")
        self.source_id = new_id("src")
        self.ctx.db.execute(
            "INSERT INTO sources(id,title,kind,origin_url,uploader,status,rights_confirmed_at,created_at,meta_json) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (self.source_id, "待下载", "url", "https://www.tiktok.com/@my_shop/video/1", "my_shop", "importing", now_iso(), now_iso(), dumps({})),
        )

    def tearDown(self):
        self.ctx.jobs.shutdown()
        self.tmp.cleanup()

    def _call(self):
        return downloader.download_source(
            self.ctx,
            self.source_id,
            "https://www.tiktok.com/@my_shop/video/1",
            lambda *_: None,
            mock.Mock(is_set=lambda: False),
            lambda *_: None,
        )

    def test_refuses_other_creators_before_download(self):
        info = {"id": "1", "uploader": "someone_else", "description": "x", "formats": []}
        with mock.patch.object(downloader, "probe_info", return_value=info):
            with self.assertRaises(downloader.DownloadError) as ctx:
                self._call()
        self.assertIn("不一致", ctx.exception.message)
        row = self.ctx.db.query_one("SELECT * FROM sources WHERE id=?", (self.source_id,))
        self.assertEqual(row["status"], "failed")
        self.assertIn("不一致", row["error"])
        self.assertEqual(row["path"], "")

    def test_refuses_when_no_watermark_free_format_is_available(self):
        info = {
            "id": "1",
            "uploader": "my_shop",
            "description": "own video",
            "formats": [
                {"format_id": "download_addr-0", "format_note": "Download video, watermarked", "url": "https://x", "vcodec": "h264", "acodec": "aac", "height": 1080}
            ],
        }
        with mock.patch.object(downloader, "probe_info", return_value=info):
            with self.assertRaises(downloader.DownloadError) as ctx:
                self._call()
        self.assertIn("不会去除水印", ctx.exception.message)
        row = self.ctx.db.query_one("SELECT * FROM sources WHERE id=?", (self.source_id,))
        self.assertEqual(row["status"], "failed")


class PlannerTests(unittest.TestCase):
    def test_all_presets_and_targets_produce_valid_timelines(self):
        for preset_key, preset in remix.PRESETS.items():
            for target in (10, 15, 20, 30):
                with self.subTest(preset=preset_key, target=target):
                    plan = remix.plan_variant(SAMPLE_SOURCES, preset_key, target, seed=42, keep_audio=True, title="周末出逃")
                    shots = plan["shots"]
                    self.assertGreaterEqual(len(shots), 2)
                    self.assertLessEqual(len(shots), preset["max_shots"])
                    total = sum(shot["out_len"] for shot in shots) - (len(shots) - 1) * preset["transition"]
                    self.assertAlmostEqual(total, target, places=2)
                    self.assertAlmostEqual(plan["planned_duration"], target, places=2)
                    self.assertGreaterEqual(len({shot["source_id"] for shot in shots}), min(len(SAMPLE_SOURCES), len(shots)))
                    for i, shot in enumerate(shots):
                        source = next(item for item in SAMPLE_SOURCES if item["id"] == shot["source_id"])
                        self.assertGreaterEqual(shot["start"], 0)
                        self.assertLessEqual(shot["start"] + shot["src_len"], source["duration"] + 1e-6)
                        self.assertGreaterEqual(shot["speed"], preset["speed_min"] - 1e-4)
                        self.assertLessEqual(shot["speed"], preset["speed_max"] + 1e-4)
                        self.assertGreaterEqual(shot["zoom"], preset["zoom_min"] - 1e-4)
                        self.assertLessEqual(shot["zoom"], preset["zoom_max"] + 1e-4)
                        if i < len(shots) - 1:
                            self.assertIn(shot["transition"], preset["transitions"])
                        else:
                            self.assertEqual(shot["transition"], "")
                    if len(shots) > 1:
                        for a, b in zip(shots, shots[1:]):
                            self.assertNotEqual(a["source_id"], b["source_id"])

    def test_seed_is_deterministic_and_variants_differ(self):
        a = remix.plan_variant(SAMPLE_SOURCES, "fast", 15, seed=123, keep_audio=True, title="")
        b = remix.plan_variant(SAMPLE_SOURCES, "fast", 15, seed=123, keep_audio=True, title="")
        c = remix.plan_variant(SAMPLE_SOURCES, "fast", 15, seed=124, keep_audio=True, title="")
        self.assertEqual(a["shots"], b["shots"])
        self.assertEqual(a["band"], b["band"])
        signature = lambda plan: [(s["source_id"], s["start"], s["speed"], s["zoom"]) for s in plan["shots"]]
        self.assertNotEqual(signature(a), signature(c))

    def test_shots_share_one_time_band_and_avoid_openings(self):
        sources = [
            {"id": f"m{i:02d}", "title": f"素材{i}", "duration": 10.0 + (i % 3) * 0.1, "has_audio": True, "path": f"{i}.mp4"}
            for i in range(20)
        ]
        for preset_key, preset in remix.PRESETS.items():
            for target in (10, 15, 20, 30):
                with self.subTest(preset=preset_key, target=target):
                    plan = remix.plan_variant(sources, preset_key, target, seed=42)
                    band = plan["band"]
                    self.assertIsNotNone(band)
                    self.assertGreaterEqual(band["start"], band["opening_guard"] - 1e-6)
                    self.assertGreaterEqual(band["start"], 2.0 - 1e-6, "band must stay out of the opening hook")
                    self.assertLessEqual(band["end"], 10.0)
                    for shot in plan["shots"]:
                        self.assertGreaterEqual(shot["start"], band["start"] - 0.002)
                        self.assertLessEqual(shot["start"] + shot["src_len"], band["end"] + 0.002)
                        self.assertGreaterEqual(shot["start"], 2.0 - 1e-6, "no shot may come from the opening hook")
                    self.assertLessEqual(
                        band["end"] - band["start"],
                        max(shot["out_len"] for shot in plan["shots"]) * preset["speed_max"] + 0.12,
                        "with plenty of sources the shared band should stay tight",
                    )
                    self.assertEqual(
                        len({shot["source_id"] for shot in plan["shots"]}),
                        len(plan["shots"]),
                        "a large pool should yield one shot per source inside the shared band",
                    )

    def test_shared_band_varies_by_seed(self):
        sources = [
            {"id": f"m{i:02d}", "title": f"素材{i}", "duration": 10.0, "has_audio": True, "path": f"{i}.mp4"}
            for i in range(20)
        ]
        a = remix.plan_variant(sources, "fast", 15, seed=123)
        b = remix.plan_variant(sources, "fast", 15, seed=124)
        self.assertNotEqual(a["band"], b["band"])
        self.assertNotEqual(a["shots"], b["shots"])

    def test_band_holds_even_when_material_is_reused(self):
        for preset_key in remix.PRESETS:
            for target in (10, 15, 20, 30):
                with self.subTest(preset=preset_key, target=target):
                    plan = remix.plan_variant(SAMPLE_SOURCES, preset_key, target, seed=42)
                    band = plan["band"]
                    self.assertIsNotNone(band)
                    for shot in plan["shots"]:
                        self.assertGreaterEqual(shot["start"], band["start"] - 0.002)
                        self.assertLessEqual(shot["start"] + shot["src_len"], band["end"] + 0.002)

    def test_no_overlap_when_enough_material_is_available(self):
        plan = remix.plan_variant(SAMPLE_SOURCES, "fast", 15, seed=7, keep_audio=True, title="")
        by_source: dict[str, list[tuple[float, float]]] = {}
        for shot in plan["shots"]:
            by_source.setdefault(shot["source_id"], []).append((shot["start"], shot["start"] + shot["src_len"]))
        for sid, ranges in by_source.items():
            ranges.sort()
            for (a_start, a_end), (b_start, b_end) in zip(ranges, ranges[1:]):
                self.assertLessEqual(a_end, b_start + 1e-4, f"overlap in {sid}: {(a_start, a_end)} vs {(b_start, b_end)}")

    def test_too_short_source_is_rejected(self):
        with self.assertRaises(Exception):
            remix.plan_variant([{"id": "tiny", "title": "tiny", "duration": 0.5, "has_audio": False}], "fast", 10, 1)

    def test_filtergraph_uses_transition_after_each_shot(self):
        plan = remix.plan_variant(SAMPLE_SOURCES, "fast", 15, seed=99, keep_audio=True, title="标题")
        for shot in plan["shots"]:
            shot["_path"] = str(ROOT / "demo" / "clips" / "demo_city_night.mp4")
            shot["_duration"] = 9.0
        graph, inputs, has_audio = remix.build_filtergraph(plan, len(plan["shots"]))
        self.assertTrue(has_audio)
        self.assertEqual(graph.count("xfade=transition="), len(plan["shots"]) - 1)
        self.assertEqual(graph.count("acrossfade="), len(plan["shots"]) - 1)
        self.assertNotIn("transition=:", graph)
        self.assertIn(f"transition={plan['shots'][0]['transition']}", graph)
        self.assertIn(f"transition={plan['shots'][-2]['transition']}", graph)
        self.assertIn("overlay=(W-w)/2:132", graph)
        self.assertEqual(len(inputs), len(plan["shots"]) * 6)

    def test_filtergraph_without_audio_or_title(self):
        plan = remix.plan_variant(SAMPLE_SOURCES, "story", 15, seed=5, keep_audio=False, title="")
        for shot in plan["shots"]:
            shot["_path"] = str(ROOT / "demo" / "clips" / "demo_city_night.mp4")
            shot["_duration"] = 9.0
        graph, _, has_audio = remix.build_filtergraph(plan, None)
        self.assertFalse(has_audio)
        self.assertNotIn("acrossfade", graph)
        self.assertNotIn("anullsrc", graph)
        self.assertNotIn("[titlecard]", graph)

    def test_library_and_mix_audio_filtergraphs(self):
        track = {"id": "aud_test", "title": "测试配乐", "file": "test.m4a", "duration": 120.0}
        library_plan = remix.plan_variant(
            SAMPLE_SOURCES, "fast", 15, seed=42, keep_audio=False, title="",
            audio_mode="library", audio_source=track,
        )
        self.assertEqual(library_plan["audio_mode"], "library")
        self.assertFalse(library_plan["keep_audio"])
        self.assertEqual(library_plan["audio_source"]["id"], "aud_test")
        for shot in library_plan["shots"]:
            shot["_path"] = str(ROOT / "demo" / "clips" / "demo_city_night.mp4")
            shot["_duration"] = 9.0
        n = len(library_plan["shots"])
        graph, _, has_audio = remix.build_filtergraph(library_plan, None, n)
        self.assertTrue(has_audio)
        self.assertIn(f"[{n}:a]", graph)
        self.assertIn("volume=1.0000", graph)
        self.assertNotIn("acrossfade", graph)
        self.assertNotIn("amix=", graph)
        self.assertEqual(graph.count("xfade=transition="), n - 1)

        mix_plan = remix.plan_variant(
            SAMPLE_SOURCES, "fast", 15, seed=42, keep_audio=True, title="",
            audio_mode="mix", audio_source=track,
        )
        self.assertEqual(mix_plan["audio_mode"], "mix")
        self.assertTrue(mix_plan["keep_audio"])
        for shot in mix_plan["shots"]:
            shot["_path"] = str(ROOT / "demo" / "clips" / "demo_city_night.mp4")
            shot["_duration"] = 9.0
        graph2, _, has_audio2 = remix.build_filtergraph(mix_plan, None, n)
        self.assertTrue(has_audio2)
        self.assertIn("acrossfade=", graph2)
        self.assertIn("amix=inputs=2", graph2)
        self.assertIn("alimiter=limit=0.95", graph2)
        self.assertIn("volume=0.2200", graph2)

        with self.assertRaises(remix.UserFacingError):
            remix.plan_variant(SAMPLE_SOURCES, "fast", 15, 1, audio_mode="library", audio_source=None)
        with self.assertRaises(ValueError):
            remix.build_filtergraph(library_plan, None, None)


class TitleCardTests(unittest.TestCase):
    def test_renders_transparent_chinese_title_card(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "title.png"
            ok = media.render_title_card("周末的城市漫游", out)
            self.assertTrue(ok)
            self.assertTrue(out.is_file())
            image = Image.open(out)
            self.assertEqual(image.mode, "RGBA")
            self.assertGreater(image.size[0], 900)
            alpha = image.getchannel("A")
            self.assertGreater(alpha.getextrema()[1], 200)
            self.assertEqual(alpha.getpixel((0, 0)), 0)

    def test_empty_title_is_not_rendered(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(media.render_title_card("   ", Path(tmp) / "x.png"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
