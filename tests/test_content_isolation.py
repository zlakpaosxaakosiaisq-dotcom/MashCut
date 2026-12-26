from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import library, remix, service  # noqa: E402
from app.service import create_context  # noqa: E402
from app.utils import UserFacingError, dumps, new_id, now_iso  # noqa: E402


def add_ready_source(ctx, account_id, handle: str, title: str, category_id: str | None, duration: float = 20.0) -> str:
    source_id = new_id("src")
    relative = f"library/{source_id}/original.mp4"
    file_path = ctx.paths.abs(relative)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"fake-media-for-isolation-planning")
    now = now_iso()
    ctx.db.execute(
        "INSERT INTO sources(id, title, kind, origin_url, platform_id, uploader, account_id, category_id, "
        "path, duration, width, height, fps, has_audio, filesize, status, rights_confirmed_at, created_at, meta_json) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            source_id,
            title,
            "url",
            f"https://www.tiktok.com/@{handle}/video/{abs(hash(source_id)) % 10**18}",
            str(abs(hash(source_id)) % 10**18),
            handle,
            account_id,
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


def fake_plan(rows, preset_key, target, seed, *args, **kwargs):
    return {
        "preset": preset_key,
        "preset_name": remix.PRESETS[preset_key]["name"],
        "target_duration": target,
        "planned_duration": target,
        "transition": 0.18,
        "shot_count": len(rows),
        "keep_audio": True,
        "title": "",
        "seed": seed,
        "shots": [],
        "source_ids": [row["id"] for row in rows],
    }


class ContentIsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mashcut_isolation_")
        self.ctx = create_context(ROOT, str(Path(self.tmp.name) / "data"), workers=1)

    def tearDown(self):
        self.ctx.jobs.shutdown()
        self.tmp.cleanup()

    def _create_batch_for_current_account(self, category_id: str):
        with mock.patch.object(remix, "plan_variant", side_effect=fake_plan), mock.patch.object(
            self.ctx.jobs, "_schedule", return_value=None
        ):
            return service.create_batch(
                self.ctx,
                {
                    "preset": "fast",
                    "target_duration": 10,
                    "count": 1,
                    "category_ids": [category_id],
                },
            )

    def test_sources_categories_discoveries_and_outputs_are_isolated(self):
        first = service.add_account(self.ctx, "first_shop")
        first_category = service.create_category(self.ctx, "主推")
        first_source = add_ready_source(self.ctx, first["id"], "first_shop", "A 账号原片", first_category["id"])
        first_discovery = service.discover_videos(self.ctx, "7412345678901234567", True)
        first_batch = self._create_batch_for_current_account(first_category["id"])["batch_id"]

        second = service.add_account(self.ctx, "second_shop")
        # The same category name is valid in another isolated account.
        second_category = service.create_category(self.ctx, "主推")
        self.assertNotEqual(first_category["id"], second_category["id"])
        second_source = add_ready_source(self.ctx, second["id"], "second_shop", "B 账号原片", second_category["id"])
        second_discovery = service.discover_videos(self.ctx, "7412345678901234568", True)
        second_batch = self._create_batch_for_current_account(second_category["id"])["batch_id"]

        state = service.build_state(self.ctx)
        self.assertEqual([source["id"] for source in state["sources"]], [second_source])
        self.assertEqual([category["id"] for category in state["categories"]], [second_category["id"]])
        self.assertEqual([batch["id"] for batch in state["batches"]], [second_batch])
        self.assertTrue(all(variant["batch_id"] == second_batch for variant in state["variants"]))
        self.assertEqual(state["discovery"]["entries"][0]["video_id"], "7412345678901234568")
        self.assertTrue(all(job["kind"] == "render" for job in state["active_jobs"]))
        self.assertEqual(state["stats"]["source_count"], 1)
        self.assertEqual(state["stats"]["variant_count"], 0)

        # Direct mutations against another account's content are rejected.
        with self.assertRaises(UserFacingError):
            service.delete_source(self.ctx, first_source)
        with self.assertRaises(UserFacingError):
            service.set_source_category(self.ctx, first_source, second_category["id"])
        with self.assertRaises(UserFacingError):
            service.cancel_batch(self.ctx, first_batch)
        with self.assertRaises(UserFacingError):
            service.update_category(self.ctx, first_category["id"], name="越权修改")
        with self.assertRaises(UserFacingError):
            service.delete_category(self.ctx, first_category["id"])
        with self.assertRaises(UserFacingError):
            service.dismiss_discovery(self.ctx, first_discovery["discovery_id"])
        with self.assertRaises(UserFacingError):
            service.save_discovery(self.ctx, first_discovery["discovery_id"], ["7412345678901234567"], "", True)

        # Switching back restores exactly the first account's workspace.
        service.activate_account(self.ctx, first["id"])
        state = service.build_state(self.ctx)
        self.assertEqual([source["id"] for source in state["sources"]], [first_source])
        self.assertEqual([category["id"] for category in state["categories"]], [first_category["id"]])
        self.assertEqual([batch["id"] for batch in state["batches"]], [first_batch])
        self.assertTrue(all(variant["batch_id"] == first_batch for variant in state["variants"]))
        self.assertEqual(state["discovery"]["id"], first_discovery["discovery_id"])
        self.assertEqual(state["stats"]["source_count"], 1)
        self.assertTrue(all(job["kind"] == "render" for job in state["active_jobs"]))

        # Category selection can never reach a source from the other account.
        with mock.patch.object(remix, "plan_variant", side_effect=fake_plan) as planner, mock.patch.object(
            self.ctx.jobs, "_schedule", return_value=None
        ):
            with self.assertRaises(UserFacingError):
                service.create_batch(
                    self.ctx,
                    {
                        "preset": "fast",
                        "target_duration": 10,
                        "count": 1,
                        "source_ids": [second_source],
                    },
                )
            planner.assert_not_called()

    def test_local_and_demo_imports_belong_to_active_account(self):
        first = service.add_account(self.ctx, "demo_owner")
        second = service.add_account(self.ctx, "other_owner")
        service.activate_account(self.ctx, first["id"])
        result = library.import_demo(self.ctx, account_id=first["id"])
        self.assertEqual(result["added"], 4)
        state = service.build_state(self.ctx)
        self.assertEqual(state["stats"]["source_count"], 4)
        self.assertTrue(all(source["account_id"] == first["id"] for source in state["sources"]))
        # Demo dedupe is scoped: another account can load its own demo set.
        service.activate_account(self.ctx, second["id"])
        self.assertEqual(service.build_state(self.ctx)["sources"], [])
        result2 = library.import_demo(self.ctx, account_id=second["id"])
        self.assertEqual(result2["added"], 4)
        self.assertEqual(service.build_state(self.ctx)["stats"]["source_count"], 4)
        self.assertTrue(all(source["account_id"] == second["id"] for source in service.build_state(self.ctx)["sources"]))

    def test_first_account_claims_unbound_content_once_and_archive_restores_it(self):
        unbound_category = service.create_category(self.ctx, "未绑定分类")
        unbound_source = add_ready_source(self.ctx, None, "", "未绑定原片", unbound_category["id"])
        self.assertEqual(service.build_state(self.ctx)["stats"]["source_count"], 1)

        first = service.add_account(self.ctx, "first_owner")
        state = service.build_state(self.ctx)
        self.assertEqual([source["id"] for source in state["sources"]], [unbound_source])
        self.assertEqual([category["id"] for category in state["categories"]], [unbound_category["id"]])
        self.assertEqual(state["sources"][0]["account_id"], first["id"])

        service.delete_account(self.ctx, first["id"])
        self.assertEqual(service.build_state(self.ctx)["sources"], [])
        second = service.add_account(self.ctx, "second_owner")
        # Archived content is not claimed by a brand-new account.
        self.assertEqual(service.build_state(self.ctx)["sources"], [])
        self.assertEqual(second["handle"], "second_owner")
        restored = service.add_account(self.ctx, "FIRST_OWNER")
        self.assertEqual(restored["id"], first["id"])
        self.assertEqual([source["id"] for source in service.build_state(self.ctx)["sources"]], [unbound_source])

    def test_category_counts_and_links_never_cross_accounts(self):
        first = service.add_account(self.ctx, "first_shop")
        first_category = service.create_category(self.ctx, "主推")
        add_ready_source(self.ctx, first["id"], "first_shop", "A 账号原片", first_category["id"])

        second = service.add_account(self.ctx, "second_shop")
        second_category = service.create_category(self.ctx, "主推")
        second_source = add_ready_source(self.ctx, second["id"], "second_shop", "B 账号原片", second_category["id"])

        # The database rejects assigning another account's category.
        with self.assertRaises(sqlite3.IntegrityError):
            self.ctx.db.execute(
                "UPDATE sources SET category_id = ? WHERE id = ?",
                (first_category["id"], second_source),
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.ctx.db.execute(
                "UPDATE sources SET category_id = ? WHERE id = ?",
                (second_category["id"], add_ready_source(self.ctx, first["id"], "first_shop", "A 账号原片二", None)),
            )

        state = service.build_state(self.ctx)
        self.assertEqual(state["categories"][0]["source_count"], 1)
        self.assertEqual(state["categories"][0]["ready_count"], 1)

        # Even if an old build left a foreign category id behind, reads must
        # never count that source toward the other account's category.
        self.ctx.db.execute("DROP TRIGGER trg_sources_category_update")
        self.ctx.db.execute(
            "UPDATE sources SET category_id = ? WHERE id = ?",
            (first_category["id"], second_source),
        )
        second_state = service.build_state(self.ctx)
        self.assertEqual(second_state["categories"][0]["source_count"], 0)
        self.assertEqual(second_state["categories"][0]["ready_count"], 0)
        self.assertEqual(second_state["categories"][0]["duration"], 0)

        service.activate_account(self.ctx, first["id"])
        first_state = service.build_state(self.ctx)
        self.assertEqual(first_state["categories"][0]["source_count"], 1)
        self.assertEqual(first_state["categories"][0]["ready_count"], 1)

    def test_active_jobs_are_scoped_but_global_count_keeps_polling(self):
        first = service.add_account(self.ctx, "first_shop")
        first_category = service.create_category(self.ctx, "分类")
        add_ready_source(self.ctx, first["id"], "first_shop", "A 原片", first_category["id"])
        self._create_batch_for_current_account(first_category["id"])
        second = service.add_account(self.ctx, "second_shop")
        state = service.build_state(self.ctx)
        self.assertEqual(state["active_jobs"], [])
        self.assertEqual(state["stats"]["active_count"], 0)
        self.assertEqual(state["stats"]["global_active_count"], 1)
        self.assertEqual(state["stats"]["variant_count"], 0)
        service.activate_account(self.ctx, first["id"])
        state = service.build_state(self.ctx)
        self.assertEqual(len(state["active_jobs"]), 1)
        self.assertEqual(state["stats"]["active_count"], 1)


class IsolationMigrationTests(unittest.TestCase):
    def test_invalid_cross_account_category_links_are_repaired_on_startup(self):
        with tempfile.TemporaryDirectory(prefix="mashcut_category_repair_") as tmp:
            data_dir = Path(tmp) / "data"
            ctx = create_context(ROOT, str(data_dir), workers=1)
            try:
                first = service.add_account(ctx, "first_owner")
                first_category = service.create_category(ctx, "主推")
                second = service.add_account(ctx, "second_owner")
                second_source = add_ready_source(ctx, second["id"], "second_owner", "B 账号原片", None)
            finally:
                ctx.jobs.shutdown()

            conn = sqlite3.connect(data_dir / "mashcut.db")
            conn.execute("DROP TRIGGER trg_sources_category_update")
            conn.execute(
                "UPDATE sources SET category_id = ? WHERE id = ?",
                (first_category["id"], second_source),
            )
            conn.commit()
            conn.close()

            repaired = create_context(ROOT, str(data_dir), workers=1)
            try:
                service.activate_account(repaired, second["id"])
                state = service.build_state(repaired)
                self.assertEqual([source["id"] for source in state["sources"]], [second_source])
                self.assertIsNone(state["sources"][0]["category_id"])
                service.activate_account(repaired, first["id"])
                first_state = service.build_state(repaired)
                self.assertEqual(first_state["categories"][0]["source_count"], 0)
                self.assertEqual(first_state["categories"][0]["ready_count"], 0)
                with self.assertRaises(sqlite3.IntegrityError):
                    repaired.db.execute(
                        "UPDATE sources SET category_id = ? WHERE id = ?",
                        (first_category["id"], second_source),
                    )
            finally:
                repaired.jobs.shutdown()

    def test_legacy_categories_are_rebuilt_and_claimed_by_the_active_account(self):
        with tempfile.TemporaryDirectory(prefix="mashcut_scope_migration_") as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            path = data_dir / "mashcut.db"
            conn = sqlite3.connect(path)
            conn.executescript(
                "CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
                "CREATE TABLE categories (id TEXT PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE, "
                "color TEXT NOT NULL DEFAULT '#c8ff4d', created_at TEXT NOT NULL);"
                "CREATE TABLE sources ("
                "id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL, "
                "origin_url TEXT, platform_id TEXT, uploader TEXT, local_name TEXT, "
                "path TEXT NOT NULL DEFAULT '', thumb_path TEXT, duration REAL NOT NULL DEFAULT 0, "
                "width INTEGER, height INTEGER, fps REAL, has_audio INTEGER NOT NULL DEFAULT 0, "
                "filesize INTEGER NOT NULL DEFAULT 0, sha256 TEXT, status TEXT NOT NULL DEFAULT 'ready', "
                "error TEXT, rights_confirmed_at TEXT, created_at TEXT NOT NULL, "
                "meta_json TEXT NOT NULL DEFAULT '{}', category_id TEXT);"
                "INSERT INTO settings VALUES ('handle', 'old_creator');"
                "INSERT INTO categories VALUES ('cat_old', '通勤', '#c8ff4d', '2026-01-01');"
                "INSERT INTO sources(id,title,kind,uploader,status,created_at,category_id) "
                "VALUES ('src_old','旧原片','local',NULL,'ready','2026-01-01','cat_old');"
            )
            conn.commit()
            conn.close()

            ctx = create_context(ROOT, str(data_dir), workers=1)
            try:
                old_account = service.get_active_account(ctx)
                self.assertEqual(old_account["handle"], "old_creator")
                state = service.build_state(ctx)
                self.assertEqual([source["id"] for source in state["sources"]], ["src_old"])
                self.assertEqual(state["sources"][0]["account_id"], old_account["id"])
                self.assertEqual([category["id"] for category in state["categories"]], ["cat_old"])
                self.assertEqual(state["categories"][0]["account_id"], old_account["id"])

                service.add_account(ctx, "new_creator")
                same_name = service.create_category(ctx, "通勤")
                self.assertNotEqual(same_name["id"], "cat_old")
                # Global UNIQUE(name) is gone, replaced by UNIQUE(account_id, name).
                indexes = ctx.db.query("PRAGMA index_list(categories)")
                unique_cols = []
                for index in indexes:
                    if int(index["unique"]):
                        unique_cols.append(tuple(row["name"] for row in ctx.db.query(f'PRAGMA index_info("{index["name"]}")')))
                self.assertIn(("account_id", "name"), unique_cols)
                self.assertNotIn(("name",), unique_cols)
            finally:
                ctx.jobs.shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=2)
