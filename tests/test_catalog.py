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

from app import catalog, remix, service  # noqa: E402
from app.server import make_server  # noqa: E402
from app.service import create_context  # noqa: E402
from app.utils import UserFacingError, dumps, new_id, now_iso  # noqa: E402


def add_ready_source(ctx, account, title: str, category_id: str | None, duration: float = 20.0) -> str:
    source_id = new_id("src")
    relative = f"library/{source_id}/original.mp4"
    file_path = ctx.paths.abs(relative)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"fake-media-for-planning-only")
    now = now_iso()
    ctx.db.execute(
        "INSERT INTO sources(id, title, kind, origin_url, platform_id, uploader, account_id, category_id, "
        "path, duration, width, height, fps, has_audio, filesize, status, rights_confirmed_at, created_at, meta_json) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            source_id,
            title,
            "url",
            f"https://www.tiktok.com/@{account['handle']}/video/{abs(hash(source_id)) % 10**18}",
            str(abs(hash(source_id)) % 10**18),
            account["handle"],
            account["id"],
            category_id,
            relative,
            duration,
            1080,
            1920,
            30.0,
            1,
            file_path.stat().st_size,
            "ready",
            now,
            now,
            dumps({"watermark_free_source": True}),
        ),
    )
    return source_id


class ScanInputTests(unittest.TestCase):
    def test_fifty_raw_ids_are_read_in_order_and_deduplicated(self):
        ids = [f"{123456789012345678 + index}" for index in range(50)]
        parsed = catalog.parse_scan_input("\n".join(ids + [ids[0], ids[-1]]))
        self.assertEqual(parsed.raw_ids, ids)
        self.assertEqual(len(parsed.raw_ids), 50)
        self.assertFalse(parsed.profiles)

    def test_more_than_fifty_video_inputs_are_rejected(self):
        text = "\n".join(str(123456789012345678 + index) for index in range(51))
        with self.assertRaises(UserFacingError) as caught:
            catalog.parse_scan_input(text)
        self.assertIn("50", caught.exception.message)

    def test_profile_and_video_urls_are_recognized(self):
        profile = catalog.parse_scan_input("https://www.tiktok.com/@my_shop/?lang=zh")
        self.assertEqual(profile.profiles, [("my_shop", "https://www.tiktok.com/@my_shop")])
        self.assertEqual(profile.video_urls, [])
        self.assertEqual(catalog.parse_scan_input("@my_shop").profiles[0][0], "my_shop")

        video = catalog.parse_scan_input(
            "https://www.tiktok.com/@my_shop/video/7412345678901234567?is_from_webapp=1"
        )
        self.assertFalse(video.profiles)
        self.assertEqual(len(video.video_urls), 1)
        self.assertEqual(catalog.extract_video_id(video.video_urls[0]), "7412345678901234567")

    def test_profile_cannot_be_mixed_with_video_list_or_other_sites(self):
        with self.assertRaises(UserFacingError):
            catalog.parse_scan_input("https://www.tiktok.com/@my_shop\n7412345678901234567")
        with self.assertRaises(UserFacingError):
            catalog.parse_scan_input("https://example.com/@my_shop")

    def test_blank_input_defaults_to_the_bound_profile(self):
        for text in ("", "   ", "\n\t  \n"):
            parsed = catalog.parse_scan_input(text, default_handle="@my_shop")
            self.assertEqual(parsed.profiles, [("my_shop", "https://www.tiktok.com/@my_shop")])
            self.assertEqual(parsed.video_urls, [])
            self.assertEqual(parsed.raw_ids, [])

        # Without a bound account the parser still asks for explicit input.
        with self.assertRaises(UserFacingError) as caught:
            catalog.parse_scan_input("   ")
        self.assertIn("请粘贴", caught.exception.message)

    def test_explicit_input_ignores_the_default_profile(self):
        parsed = catalog.parse_scan_input("7412345678901234567", default_handle="my_shop")
        self.assertFalse(parsed.profiles)
        self.assertEqual(parsed.raw_ids, ["7412345678901234567"])
        with self.assertRaises(UserFacingError):
            catalog.parse_scan_input("not a video", default_handle="my_shop")


class ProfileReadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mashcut_catalog_")
        self.ctx = create_context(ROOT, str(Path(self.tmp.name) / "data"), workers=1)
        self.ctx.env.ytdlp = [sys.executable, "fake_ytdlp.py"]

    def tearDown(self):
        self.ctx.jobs.shutdown()
        self.tmp.cleanup()

    def test_profile_read_limits_to_fifty_and_builds_canonical_ids(self):
        entries = [
            {
                "id": str(7000000000000000000 + index),
                "title": f"素材 {index}",
                "duration": 12.5,
            }
            for index in range(55)
        ]
        completed = subprocess.CompletedProcess([], 0, stdout=json.dumps({"entries": entries}), stderr="")
        with mock.patch.object(catalog.subprocess, "run", return_value=completed) as run:
            result = catalog.list_profile_videos(self.ctx, "my_shop")
        self.assertEqual(len(result), 50)
        self.assertEqual(result[0]["video_id"], "7000000000000000000")
        self.assertEqual(result[0]["url"], "https://www.tiktok.com/@my_shop/video/7000000000000000000")
        self.assertEqual(result[-1]["video_id"], "7000000000000000049")
        command = run.call_args.args[0]
        self.assertIn("--flat-playlist", command)
        self.assertEqual(command[command.index("--playlist-end") + 1], "50")

    def test_profile_read_failure_is_user_facing(self):
        completed = subprocess.CompletedProcess([], 1, stdout="", stderr="ERROR: private account")
        with mock.patch.object(catalog.subprocess, "run", return_value=completed):
            with self.assertRaises(catalog.DownloadError) as caught:
                catalog.list_profile_videos(self.ctx, "my_shop")
        self.assertIn("需要登录或验证", caught.exception.message)

    def test_empty_input_reads_the_current_account_profile(self):
        first = service.add_account(self.ctx, "first_shop")
        second = service.add_account(self.ctx, "second_shop")
        entries = [
            {
                "video_id": "8300000000000000001",
                "url": "https://www.tiktok.com/@second_shop/video/8300000000000000001",
                "title": "当前账号原片",
                "duration": 9.5,
                "uploader": "second_shop",
            }
        ]
        with mock.patch.object(catalog, "list_profile_videos", return_value=entries) as read:
            result = service.discover_videos(self.ctx, "  \n\t ", True)
        read.assert_called_once_with(self.ctx, "second_shop", catalog.MAX_DISCOVERY_VIDEOS)
        self.assertEqual((result["kind"], result["total"]), ("profile", 1))
        state = service.build_state(self.ctx)
        self.assertEqual(state["discovery"]["input_kind"], "profile")
        self.assertEqual(state["discovery"]["handle"], "second_shop")
        self.assertEqual(state["discovery"]["source_url"], "https://www.tiktok.com/@second_shop")
        self.assertEqual(state["discovery"]["entries"][0]["video_id"], "8300000000000000001")
        self.assertEqual(state["sources"], [])
        self.assertEqual(
            self.ctx.db.query_one("SELECT account_id FROM discoveries WHERE id=?", (result["discovery_id"],))["account_id"],
            second["id"],
        )

        # Switching the current account switches the default profile target.
        service.activate_account(self.ctx, first["id"])
        with mock.patch.object(catalog, "list_profile_videos", return_value=entries) as read:
            result = service.discover_videos(self.ctx, "", True)
        read.assert_called_once_with(self.ctx, "first_shop", catalog.MAX_DISCOVERY_VIDEOS)
        state = service.build_state(self.ctx)
        self.assertEqual(state["discovery"]["handle"], "first_shop")
        self.assertEqual(state["discovery"]["source_url"], "https://www.tiktok.com/@first_shop")
        self.assertEqual(
            self.ctx.db.query_one("SELECT account_id FROM discoveries WHERE id=?", (result["discovery_id"],))["account_id"],
            first["id"],
        )
        self.assertEqual(self.ctx.db.query("SELECT * FROM sources"), [])

    def test_empty_default_still_requires_confirmation_and_an_account(self):
        with mock.patch.object(catalog, "list_profile_videos") as read:
            with self.assertRaises(UserFacingError) as caught:
                service.discover_videos(self.ctx, "", True)
            self.assertIn("原账号", caught.exception.message)
            read.assert_not_called()
        service.add_account(self.ctx, "my_shop")
        with mock.patch.object(catalog, "list_profile_videos") as read:
            with self.assertRaises(UserFacingError) as caught:
                service.discover_videos(self.ctx, "", False)
            self.assertIn("确认", caught.exception.message)
            read.assert_not_called()

    def test_discover_does_not_save_until_selected_and_handles_retry(self):
        account = service.add_account(self.ctx, "my_shop")
        category = service.create_category(self.ctx, "通勤")
        entries = [
            {
                "video_id": str(8100000000000000000 + index),
                "url": f"https://www.tiktok.com/@my_shop/video/{8100000000000000000 + index}",
                "title": f"原片 {index}",
                "duration": 11.0,
                "uploader": "my_shop",
            }
            for index in range(50)
        ]
        with mock.patch.object(catalog, "list_profile_videos", return_value=entries):
            result = service.discover_videos(self.ctx, "https://www.tiktok.com/@my_shop", True)
        self.assertEqual(result["total"], 50)
        self.assertEqual(self.ctx.db.query("SELECT * FROM sources"), [])
        state = service.build_state(self.ctx)
        self.assertEqual(state["discovery"]["total"], 50)
        self.assertEqual(len(state["categories"]), 1)

        submitted = []
        with mock.patch.object(self.ctx.jobs, "submit", side_effect=lambda kind, payload: submitted.append((kind, payload)) or "job_test"):
            saved = service.save_discovery(
                self.ctx,
                result["discovery_id"],
                [entries[0]["video_id"], entries[49]["video_id"]],
                category["id"],
                True,
            )
        self.assertEqual(len(saved["created"]), 2)
        self.assertEqual(len(submitted), 2)
        rows = self.ctx.db.query("SELECT * FROM sources ORDER BY created_at ASC")
        self.assertEqual({row["category_id"] for row in rows}, {category["id"]})
        self.assertEqual({row["platform_id"] for row in rows}, {entries[0]["video_id"], entries[49]["video_id"]})
        public = service.build_state(self.ctx)["discovery"]
        self.assertEqual(public["entries"][0]["library_status"], "importing")
        self.assertEqual(public["entries"][0]["category_name"], "通勤")
        self.assertEqual(public["entries"][1]["library_status"], None)

        # Re-saving an importing item is idempotent and never creates duplicates.
        with mock.patch.object(self.ctx.jobs, "submit", return_value="job_test"):
            again = service.save_discovery(self.ctx, result["discovery_id"], [entries[0]["video_id"]], "", True)
        self.assertEqual(len(again["skipped"]), 1)
        self.assertEqual(len(again["created"]), 0)

        # A failed item is retried in place instead of creating a duplicate row.
        failed_id = saved["created"][0]
        self.ctx.db.execute("UPDATE sources SET status='failed', error='网络超时' WHERE id=?", (failed_id,))
        with mock.patch.object(self.ctx.jobs, "submit", return_value="job_retry"):
            retried = service.save_discovery(self.ctx, result["discovery_id"], [entries[0]["video_id"]], "", True)
        self.assertEqual(retried["retried"], [failed_id])
        self.assertEqual(len(self.ctx.db.query("SELECT * FROM sources")), 2)
        row = self.ctx.db.query_one("SELECT * FROM sources WHERE id=?", (failed_id,))
        self.assertEqual(row["status"], "importing")
        self.assertEqual(row["account_id"], account["id"])

    def test_discover_checks_bound_owner_before_reading_or_saving(self):
        service.add_account(self.ctx, "my_shop")
        with mock.patch.object(catalog, "list_profile_videos") as read:
            with self.assertRaises(UserFacingError) as caught:
                service.discover_videos(self.ctx, "https://www.tiktok.com/@someone_else", True)
        self.assertIn("@someone_else", caught.exception.message)
        read.assert_not_called()
        with self.assertRaises(UserFacingError):
            service.discover_videos(
                self.ctx, "https://www.tiktok.com/@someone_else/video/7412345678901234567", True
            )

    def test_direct_ids_and_links_show_ids_without_downloading(self):
        service.add_account(self.ctx, "my_shop")
        first = "7412345678901234567"
        second = "7412345678901234568"
        result = service.discover_videos(
            self.ctx,
            f"https://www.tiktok.com/@my_shop/video/{first}\n{second}",
            True,
        )
        self.assertEqual(result["kind"], "links")
        self.assertEqual(result["total"], 2)
        state = service.build_state(self.ctx)
        self.assertEqual([entry["video_id"] for entry in state["discovery"]["entries"]], [first, second])
        self.assertEqual(
            state["discovery"]["entries"][1]["url"],
            f"https://www.tiktok.com/@my_shop/video/{second}",
        )
        self.assertEqual(state["sources"], [])

    def test_save_reuses_legacy_importing_source_with_query_url(self):
        account = service.add_account(self.ctx, "my_shop")
        video_id = "7412345678901234567"
        result = service.discover_videos(self.ctx, video_id, True)
        existing_id = new_id("src")
        now = now_iso()
        legacy_url = f"https://www.tiktok.com/@my_shop/video/{video_id}?is_from_webapp=1"
        self.ctx.db.execute(
            "INSERT INTO sources(id, title, kind, origin_url, uploader, account_id, status, rights_confirmed_at, created_at, meta_json) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                existing_id,
                "正在解析 TikTok 链接…",
                "url",
                legacy_url,
                "my_shop",
                account["id"],
                "importing",
                now,
                now,
                dumps({"source_url": legacy_url, "account_handle": "my_shop"}),
            ),
        )
        with mock.patch.object(self.ctx.jobs, "submit") as submit:
            saved = service.save_discovery(self.ctx, result["discovery_id"], [video_id], "", True)
        self.assertEqual(saved["created"], [])
        self.assertEqual(saved["skipped"], [existing_id])
        submit.assert_not_called()
        self.assertEqual(len(self.ctx.db.query("SELECT * FROM sources")), 1)
        state = service.build_state(self.ctx)
        self.assertEqual(state["discovery"]["entries"][0]["library_status"], "importing")

    def test_switching_account_invalidates_unsaved_discovery(self):
        service.add_account(self.ctx, "first_shop")
        result = service.discover_videos(self.ctx, "7412345678901234567", True)
        service.add_account(self.ctx, "second_shop")
        with self.assertRaises(UserFacingError) as caught:
            service.save_discovery(self.ctx, result["discovery_id"], ["7412345678901234567"], "", True)
        self.assertIn("切换", caught.exception.message)
        self.assertEqual(self.ctx.db.query("SELECT * FROM sources"), [])
        # The unsaved discovery belongs to the first account, not a shared
        # workspace: it stays hidden under the second account and can be saved
        # again after switching back.
        self.assertIsNone(service.build_state(self.ctx)["discovery"])
        first = self.ctx.db.query_one("SELECT id FROM accounts WHERE handle = 'first_shop'")
        service.activate_account(self.ctx, first["id"])
        self.assertEqual(service.build_state(self.ctx)["discovery"]["total"], 1)
        with mock.patch.object(self.ctx.jobs, "submit", return_value="job_after_switch_back"):
            saved = service.save_discovery(self.ctx, result["discovery_id"], ["7412345678901234567"], "", True)
        self.assertEqual(len(saved["created"]), 1)


class CategoryAndRenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mashcut_categories_")
        self.ctx = create_context(ROOT, str(Path(self.tmp.name) / "data"), workers=1)
        self.account = service.add_account(self.ctx, "my_shop")

    def tearDown(self):
        self.ctx.jobs.shutdown()
        self.tmp.cleanup()

    def test_category_crud_validation_and_counts(self):
        first = service.create_category(self.ctx, "  通勤  ")
        self.assertEqual(first["name"], "通勤")
        self.assertEqual(first["color"], "#c8ff4d")
        second = service.create_category(self.ctx, "运动", "#65D9D0")
        self.assertEqual(second["color"], "#65d9d0")
        with self.assertRaises(UserFacingError):
            service.create_category(self.ctx, "通勤")
        with self.assertRaises(UserFacingError):
            service.create_category(self.ctx, "x" * 21)
        with self.assertRaises(UserFacingError):
            service.create_category(self.ctx, "新分类", "red")

        source_id = add_ready_source(self.ctx, self.account, "通勤原片", first["id"])
        listed = {item["id"]: item for item in catalog.list_categories(self.ctx, self.account["id"])}
        self.assertEqual(listed[first["id"]]["ready_count"], 1)
        self.assertEqual(listed[second["id"]]["ready_count"], 0)

        renamed = service.update_category(self.ctx, first["id"], name="职场通勤", color="#ff8a66")
        self.assertEqual((renamed["name"], renamed["color"]), ("职场通勤", "#ff8a66"))
        with self.assertRaises(UserFacingError):
            service.update_category(self.ctx, first["id"], name="运动")

        service.set_source_category(self.ctx, source_id, second["id"])
        self.assertEqual(self.ctx.db.query_one("SELECT category_id FROM sources WHERE id=?", (source_id,))["category_id"], second["id"])
        service.set_source_category(self.ctx, source_id, "")
        self.assertIsNone(self.ctx.db.query_one("SELECT category_id FROM sources WHERE id=?", (source_id,))["category_id"])

        service.set_source_category(self.ctx, source_id, first["id"])
        detached = service.delete_category(self.ctx, first["id"])
        self.assertEqual(detached, 1)
        self.assertIsNone(self.ctx.db.query_one("SELECT category_id FROM sources WHERE id=?", (source_id,))["category_id"])

    def test_create_batch_uses_only_selected_style_categories(self):
        office = service.create_category(self.ctx, "通勤")
        sport = service.create_category(self.ctx, "运动")
        office_id = add_ready_source(self.ctx, self.account, "通勤原片", office["id"])
        sport_id = add_ready_source(self.ctx, self.account, "运动原片", sport["id"])
        uncategorized_id = add_ready_source(self.ctx, self.account, "未分类原片", None)
        captured: list[list[str]] = []

        def fake_plan(rows, preset_key, target, seed, *args, **kwargs):
            captured.append([row["id"] for row in rows])
            return {
                "preset": preset_key,
                "preset_name": remix.PRESETS[preset_key]["name"],
                "target_duration": target,
                "planned_duration": target,
                "transition": 0.18,
                "shot_count": 1,
                "keep_audio": True,
                "title": "",
                "seed": seed,
                "shots": [],
                "source_ids": [row["id"] for row in rows],
            }

        with mock.patch.object(remix, "plan_variant", side_effect=fake_plan), mock.patch.object(
            self.ctx.jobs, "_schedule", return_value=None
        ):
            result = service.create_batch(
                self.ctx,
                {
                    "preset": "fast",
                    "target_duration": 10,
                    "count": 1,
                    "category_ids": [office["id"]],
                },
            )
            service.create_batch(
                self.ctx,
                {
                    "preset": "fast",
                    "target_duration": 10,
                    "count": 1,
                    "category_ids": [sport["id"], "uncategorized"],
                },
            )
            service.create_batch(
                self.ctx,
                {
                    "preset": "fast",
                    "target_duration": 10,
                    "count": 1,
                    "category_ids": ["uncategorized"],
                },
            )

        self.assertEqual(captured[0], [office_id])
        self.assertEqual(set(captured[1]), {sport_id, uncategorized_id})
        self.assertEqual(captured[2], [uncategorized_id])
        batch = self.ctx.db.query_one("SELECT * FROM batches WHERE id=?", (result["batch_id"],))
        settings = json.loads(batch["settings_json"])
        self.assertEqual(settings["category_ids"], [office["id"]])
        self.assertEqual(settings["category_names"], ["通勤"])

    def test_create_batch_rejects_empty_or_unknown_category(self):
        category = service.create_category(self.ctx, "空分类")
        add_ready_source(self.ctx, self.account, "未分类原片", None)
        with self.assertRaises(UserFacingError) as caught:
            service.create_batch(
                self.ctx,
                {"preset": "fast", "target_duration": 10, "count": 1, "category_ids": [category["id"]]},
            )
        self.assertIn("所选款式分类", caught.exception.message)
        with self.assertRaises(UserFacingError):
            service.create_batch(
                self.ctx,
                {"preset": "fast", "target_duration": 10, "count": 1, "category_ids": ["cat_missing"]},
            )

    def test_batch_category_moves_many_sources_and_reports_changes(self):
        office = service.create_category(self.ctx, "通勤")
        sport = service.create_category(self.ctx, "运动")
        first = add_ready_source(self.ctx, self.account, "通勤原片", office["id"])
        second = add_ready_source(self.ctx, self.account, "未分类原片", None)
        third = add_ready_source(self.ctx, self.account, "运动原片", sport["id"])

        result = service.set_sources_category(self.ctx, [first, second, second, third], sport["id"])
        self.assertEqual(result["source_ids"], [first, second, third])
        self.assertEqual(result["updated"], 3)
        self.assertEqual(result["changed"], 2)
        self.assertEqual(result["category_id"], sport["id"])
        rows = {row["id"]: row["category_id"] for row in self.ctx.db.query("SELECT id, category_id FROM sources")}
        self.assertEqual(rows, {first: sport["id"], second: sport["id"], third: sport["id"]})

        again = service.set_sources_category(self.ctx, [first, second], sport["id"])
        self.assertEqual((again["updated"], again["changed"]), (2, 0))

        cleared = service.set_sources_category(self.ctx, [first, third], "")
        self.assertIsNone(cleared["category_id"])
        self.assertEqual((cleared["updated"], cleared["changed"]), (2, 2))
        rows = {row["id"]: row["category_id"] for row in self.ctx.db.query("SELECT id, category_id FROM sources")}
        self.assertIsNone(rows[first])
        self.assertEqual(rows[second], sport["id"])
        self.assertIsNone(rows[third])

    def test_batch_category_rejects_invalid_input_without_partial_updates(self):
        category = service.create_category(self.ctx, "通勤")
        source = add_ready_source(self.ctx, self.account, "原片", None)

        for invalid in ([], ["   "], ["src_missing"], [source, "src_missing"], "src_anything", [123]):
            with self.subTest(invalid=invalid):
                with self.assertRaises(UserFacingError):
                    service.set_sources_category(self.ctx, invalid, category["id"])  # type: ignore[arg-type]
        with self.assertRaises(UserFacingError):
            service.set_sources_category(self.ctx, [source], "cat_missing")

        row = self.ctx.db.query_one("SELECT category_id FROM sources WHERE id = ?", (source,))
        self.assertIsNone(row["category_id"])
        self.assertEqual(service.build_state(self.ctx)["categories"][0]["source_count"], 0)

    def test_batch_category_never_crosses_account_boundaries(self):
        category_a = service.create_category(self.ctx, "A 分类")
        source_a = add_ready_source(self.ctx, self.account, "A 原片", None)
        other = service.add_account(self.ctx, "other_shop")
        category_b = service.create_category(self.ctx, "B 分类")
        source_b = add_ready_source(self.ctx, other, "B 原片", None)

        with self.assertRaises(UserFacingError):
            service.set_sources_category(self.ctx, [source_b, source_a], category_b["id"])
        rows = {row["id"]: row["category_id"] for row in self.ctx.db.query("SELECT id, category_id FROM sources")}
        self.assertEqual(rows, {source_a: None, source_b: None})
        with self.assertRaises(UserFacingError):
            service.set_sources_category(self.ctx, [source_b], category_a["id"])
        self.assertIsNone(self.ctx.db.query_one("SELECT category_id FROM sources WHERE id = ?", (source_b,))["category_id"])

        service.activate_account(self.ctx, self.account["id"])
        with self.assertRaises(UserFacingError):
            service.set_sources_category(self.ctx, [source_b], category_a["id"])
        with self.assertRaises(UserFacingError):
            service.set_sources_category(self.ctx, [source_a], category_b["id"])
        result = service.set_sources_category(self.ctx, [source_a], category_a["id"])
        self.assertEqual((result["updated"], result["changed"]), (1, 1))
        rows = {row["id"]: row["category_id"] for row in self.ctx.db.query("SELECT id, category_id FROM sources")}
        self.assertEqual(rows, {source_a: category_a["id"], source_b: None})


class CatalogApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="mashcut_catalog_api_")
        cls.ctx = create_context(ROOT, str(Path(cls.tmp.name) / "data"), workers=1)
        cls.ctx.env.ytdlp = [sys.executable, "fake_ytdlp.py"]
        service.add_account(cls.ctx, "my_shop")
        cls.server = make_server(cls.ctx, "127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.token = cls.server.token
        cls.thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        cls.ctx.jobs.shutdown()
        cls.tmp.cleanup()

    def request(self, method: str, path: str, body: dict | None = None):
        headers = {"X-MC-Token": self.token}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_category_and_discovery_http_flow(self):
        status, payload = self.request("POST", "/api/categories", {"name": "通勤", "color": "#c8ff4d"})
        self.assertEqual(status, 200, payload)
        category_id = payload["category"]["id"]
        first = "7412345678901234567"
        status, payload = self.request("POST", "/api/discoveries", {"text": first, "confirm": True})
        self.assertEqual(status, 200, payload)
        discovery_id = payload["discovery_id"]
        self.assertEqual(payload["total"], 1)

        status, state = self.request("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["discovery"]["total"], 1)
        self.assertEqual(state["sources"], [])

        with mock.patch.object(self.ctx.jobs, "submit", return_value="job_api_test"):
            status, payload = self.request(
                "POST",
                f"/api/discoveries/{discovery_id}/save",
                {"video_ids": [first], "category_id": category_id, "confirm": True},
            )
        self.assertEqual(status, 200, payload)
        self.assertEqual(len(payload["created"]), 1)
        source_id = payload["created"][0]
        status, state = self.request("GET", "/api/state")
        source = next(item for item in state["sources"] if item["id"] == source_id)
        self.assertEqual(source["category_name"], "通勤")
        self.assertEqual(state["discovery"]["entries"][0]["library_status"], "importing")

        status, payload = self.request("PUT", f"/api/categories/{category_id}", {"name": "职场通勤"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["category"]["name"], "职场通勤")
        status, payload = self.request("PUT", f"/api/sources/{source_id}/category", {"category_id": ""})
        self.assertEqual(status, 200, payload)
        self.assertIsNone(payload["category_id"])
        status, payload = self.request("DELETE", f"/api/categories/{category_id}")
        self.assertEqual(status, 200, payload)

        status, payload = self.request("POST", "/api/discoveries", {"text": first, "confirm": False})
        self.assertEqual(status, 400)
        self.assertIn("确认", payload["error"])
        status, payload = self.request("POST", "/api/discoveries", {"text": "not a video", "confirm": True})
        self.assertEqual(status, 400)

        # An empty paste box is a valid request: it reads the active account's
        # own profile URL instead of failing validation.
        profile_entry = {
            "video_id": "8300000000000000001",
            "url": "https://www.tiktok.com/@my_shop/video/8300000000000000001",
            "title": "主页原片",
            "duration": 9.5,
            "uploader": "my_shop",
        }
        with mock.patch.object(catalog, "list_profile_videos", return_value=[profile_entry]) as read:
            status, payload = self.request("POST", "/api/discoveries", {"text": "   ", "confirm": True})
        self.assertEqual(status, 200, payload)
        self.assertEqual((payload["kind"], payload["total"]), ("profile", 1))
        read.assert_called_once_with(self.ctx, "my_shop", catalog.MAX_DISCOVERY_VIDEOS)
        status, state = self.request("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["discovery"]["source_url"], "https://www.tiktok.com/@my_shop")
        self.assertEqual(state["discovery"]["entries"][0]["video_id"], "8300000000000000001")


class BatchCategoryApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mashcut_batch_category_api_")
        self.ctx = create_context(ROOT, str(Path(self.tmp.name) / "data"), workers=1)
        self.account = service.add_account(self.ctx, "batch_shop")
        self.server = make_server(self.ctx, "127.0.0.1", 0)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.token = self.server.token
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.ctx.jobs.shutdown()
        self.tmp.cleanup()

    def request(self, method: str, path: str, body: dict | None = None):
        headers = {"X-MC-Token": self.token}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_batch_category_http_flow(self):
        status, payload = self.request("POST", "/api/categories", {"name": "通勤", "color": "#65d9d0"})
        self.assertEqual(status, 200, payload)
        category_id = payload["category"]["id"]
        first = add_ready_source(self.ctx, self.account, "批量一", None)
        second = add_ready_source(self.ctx, self.account, "批量二", None)

        status, payload = self.request(
            "PUT",
            "/api/sources/category",
            {"source_ids": [first, second, second], "category_id": category_id},
        )
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["source_ids"], [first, second])
        self.assertEqual((payload["updated"], payload["changed"]), (2, 2))
        self.assertEqual(payload["category_id"], category_id)
        status, state = self.request("GET", "/api/state")
        by_id = {source["id"]: source for source in state["sources"]}
        self.assertEqual(by_id[first]["category_name"], "通勤")
        self.assertEqual(by_id[second]["category_id"], category_id)
        self.assertEqual(state["categories"][0]["source_count"], 2)

        status, payload = self.request("PUT", "/api/sources/category", {"source_ids": [], "category_id": category_id})
        self.assertEqual(status, 400)
        self.assertIn("选择", payload["error"])
        status, payload = self.request(
            "PUT",
            "/api/sources/category",
            {"source_ids": [first, "src_missing"], "category_id": ""},
        )
        self.assertEqual(status, 400)
        self.assertIn("不存在", payload["error"])
        status, state = self.request("GET", "/api/state")
        by_id = {source["id"]: source for source in state["sources"]}
        self.assertEqual(by_id[first]["category_id"], category_id)
        self.assertEqual(by_id[second]["category_id"], category_id)

        status, payload = self.request(
            "PUT",
            "/api/sources/category",
            {"source_ids": [first, second], "category_id": ""},
        )
        self.assertEqual(status, 200, payload)
        self.assertIsNone(payload["category_id"])
        self.assertEqual(payload["changed"], 2)
        status, state = self.request("GET", "/api/state")
        self.assertTrue(all(source["category_id"] is None for source in state["sources"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
