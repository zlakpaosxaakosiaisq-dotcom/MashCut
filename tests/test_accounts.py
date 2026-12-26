from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import downloader, service  # noqa: E402
from app.db import Database  # noqa: E402
from app.server import make_server  # noqa: E402
from app.service import create_context  # noqa: E402
from app.utils import UserFacingError, dumps, loads, new_id, now_iso  # noqa: E402


def insert_url_source(ctx, account_id: str | None, handle: str, status: str = "ready") -> str:
    source_id = new_id("src")
    now = now_iso()
    meta = {"source_url": f"https://www.tiktok.com/@{handle}/video/{source_id[-8:]}", "account_handle": handle}
    ctx.db.execute(
        "INSERT INTO sources(id,title,kind,origin_url,uploader,account_id,status,rights_confirmed_at,created_at,meta_json) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            source_id,
            "测试原片",
            "url",
            meta["source_url"],
            handle,
            account_id,
            status,
            now,
            now,
            dumps(meta),
        ),
    )
    return source_id


class AccountServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mashcut_accounts_")
        self.ctx = create_context(ROOT, str(Path(self.tmp.name) / "data"), workers=1)

    def tearDown(self):
        self.ctx.jobs.shutdown()
        self.tmp.cleanup()

    def test_add_switch_rename_and_delete_accounts(self):
        first = service.add_account(self.ctx, "@Studio_One", "  美区主号  ", "  美区  ")
        self.assertEqual(first["handle"], "Studio_One")
        self.assertEqual(first["name"], "美区主号")
        self.assertEqual(first["group_name"], "美区")
        self.assertEqual(service.get_active_account(self.ctx)["id"], first["id"])

        second = service.add_account(self.ctx, "studio_two")
        state = service.build_state(self.ctx)
        self.assertEqual(state["settings"]["handle"], "studio_two")
        self.assertEqual(state["settings"]["active_account_id"], second["id"])
        self.assertEqual(state["stats"]["account_count"], 2)
        self.assertEqual([a["handle"] for a in state["accounts"]], ["studio_two", "Studio_One"])
        self.assertEqual([a["active"] for a in state["accounts"]], [True, False])

        with self.assertRaises(UserFacingError):
            service.add_account(self.ctx, "STUDIO_ONE")

        service.activate_account(self.ctx, first["id"])
        self.assertEqual(self.ctx.db.get_setting("handle"), "Studio_One")
        self.assertEqual(self.ctx.db.get_setting("active_account_id"), first["id"])

        renamed = service.update_account(self.ctx, first["id"], "  靴子主号  ")
        self.assertEqual(renamed["name"], "靴子主号")
        self.assertEqual(renamed["group_name"], "美区")
        renamed = service.update_account(self.ctx, first["id"], "  靴子主号  ", "  东南亚  ")
        self.assertEqual(renamed["group_name"], "东南亚")

        source_id = insert_url_source(self.ctx, first["id"], "Studio_One")
        accounts = {item["id"]: item for item in service.list_accounts(self.ctx)}
        self.assertEqual(accounts[first["id"]]["source_count"], 1)
        self.assertEqual(accounts[first["id"]]["ready_count"], 1)
        self.assertEqual(accounts[second["id"]]["source_count"], 0)

        active = service.delete_account(self.ctx, first["id"])
        self.assertEqual(active["id"], second["id"])
        self.assertEqual(self.ctx.db.get_setting("handle"), "studio_two")
        row = self.ctx.db.query_one("SELECT * FROM sources WHERE id = ?", (source_id,))
        self.assertIsNotNone(row)
        self.assertEqual(row["account_id"], first["id"])
        archived = self.ctx.db.query_one("SELECT archived_at FROM accounts WHERE id = ?", (first["id"],))
        self.assertTrue(archived["archived_at"])
        self.assertEqual(service.build_state(self.ctx)["sources"], [])

        # Re-adding the same handle restores the archived workspace and its content.
        restored = service.add_account(self.ctx, "studio_one", "恢复主号")
        self.assertEqual(restored["id"], first["id"])
        self.assertEqual(restored["name"], "恢复主号")
        state = service.build_state(self.ctx)
        self.assertEqual([source["id"] for source in state["sources"]], [source_id])
        self.assertIsNone(self.ctx.db.query_one("SELECT archived_at FROM accounts WHERE id = ?", (first["id"],))["archived_at"])

        self.assertEqual(service.delete_account(self.ctx, first["id"])["id"], second["id"])
        self.assertIsNone(service.delete_account(self.ctx, second["id"]))
        self.assertEqual(self.ctx.db.get_setting("handle"), "")
        self.assertEqual(self.ctx.db.get_setting("active_account_id"), "")
        self.assertEqual(service.list_accounts(self.ctx), [])

    def test_cannot_delete_account_with_importing_source(self):
        account = service.add_account(self.ctx, "busy_account")
        source_id = insert_url_source(self.ctx, account["id"], "busy_account", status="importing")
        with self.assertRaises(UserFacingError) as caught:
            service.delete_account(self.ctx, account["id"])
        self.assertIn("正在下载", caught.exception.message)
        self.ctx.db.execute("UPDATE sources SET status='failed' WHERE id=?", (source_id,))
        service.delete_account(self.ctx, account["id"])

    def test_url_import_snapshots_submitting_account(self):
        first = service.add_account(self.ctx, "first_shop")
        second = service.add_account(self.ctx, "second_shop")
        submitted = []

        def fake_submit(kind, payload):
            submitted.append((kind, payload))
            return new_id("job")

        with mock.patch.object(self.ctx.jobs, "submit", side_effect=fake_submit):
            service.activate_account(self.ctx, first["id"])
            result = service.add_url_sources(
                self.ctx,
                "https://www.tiktok.com/@first_shop/video/1111111111111111111",
                True,
            )
            service.add_url_sources(
                self.ctx,
                "https://www.tiktok.com/@first_shop/video/2222222222222222222",
                True,
            )
            service.activate_account(self.ctx, second["id"])
            service.add_url_sources(
                self.ctx,
                "https://www.tiktok.com/@second_shop/video/3333333333333333333",
                True,
            )

        rows = {row["origin_url"]: row for row in self.ctx.db.query("SELECT * FROM sources WHERE kind='url'")}
        self.assertEqual(rows["https://www.tiktok.com/@first_shop/video/1111111111111111111"]["account_id"], first["id"])
        self.assertEqual(rows["https://www.tiktok.com/@first_shop/video/2222222222222222222"]["account_id"], first["id"])
        self.assertEqual(rows["https://www.tiktok.com/@second_shop/video/3333333333333333333"]["account_id"], second["id"])
        self.assertEqual(len(result["created"]), 1)
        self.assertEqual(len(submitted), 3)
        self.assertTrue(all(kind == "import_url" for kind, _ in submitted))

    def test_download_uses_submitting_account_after_switch_or_delete(self):
        first = service.add_account(self.ctx, "original_owner")
        second = service.add_account(self.ctx, "new_active_account")
        source_id = insert_url_source(self.ctx, first["id"], "original_owner", status="importing")
        row = self.ctx.db.query_one("SELECT * FROM sources WHERE id=?", (source_id,))
        self.assertEqual(downloader._expected_handle(self.ctx, row), "original_owner")

        # Switching the active account must not change validation for a queued job.
        self.assertEqual(service.get_active_account(self.ctx)["id"], second["id"])
        info = {"id": "1", "uploader": "original_owner", "description": "x", "formats": []}
        with mock.patch.object(downloader, "probe_info", return_value=info):
            with self.assertRaises(downloader.DownloadError) as caught:
                downloader.download_source(
                    self.ctx,
                    source_id,
                    row["origin_url"],
                    lambda *_: None,
                    mock.Mock(is_set=lambda: False),
                    lambda *_: None,
                )
        # It passed author validation (failure is only because the fake info has
        # no downloadable formats), proving the snapshot account was used.
        self.assertIn("无水印源", caught.exception.message)

        # Archiving the account keeps both the snapshot and the isolated content.
        self.ctx.db.execute("UPDATE sources SET status='failed' WHERE id=?", (source_id,))
        service.delete_account(self.ctx, first["id"])
        row = self.ctx.db.query_one("SELECT * FROM sources WHERE id=?", (source_id,))
        self.assertEqual(row["account_id"], first["id"])
        self.assertEqual(downloader._expected_handle(self.ctx, row), "original_owner")
        self.assertEqual(service.build_state(self.ctx)["sources"], [])

    def test_account_limit(self):
        for index in range(service.MAX_ACCOUNTS):
            service.add_account(self.ctx, f"account_{index:02d}")
        with self.assertRaises(UserFacingError) as caught:
            service.add_account(self.ctx, "one_too_many")
        self.assertIn("最多", caught.exception.message)


class AccountMigrationTests(unittest.TestCase):
    def test_legacy_single_handle_is_promoted_and_sources_linked(self):
        with tempfile.TemporaryDirectory(prefix="mashcut_migration_") as tmp:
            path = Path(tmp) / "legacy.db"
            conn = sqlite3.connect(path)
            conn.executescript(
                "CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
                "CREATE TABLE sources ("
                "id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL, "
                "origin_url TEXT, platform_id TEXT, uploader TEXT, local_name TEXT, "
                "path TEXT NOT NULL DEFAULT '', thumb_path TEXT, duration REAL NOT NULL DEFAULT 0, "
                "width INTEGER, height INTEGER, fps REAL, has_audio INTEGER NOT NULL DEFAULT 0, "
                "filesize INTEGER NOT NULL DEFAULT 0, sha256 TEXT, status TEXT NOT NULL DEFAULT 'ready', "
                "error TEXT, rights_confirmed_at TEXT, created_at TEXT NOT NULL, "
                "meta_json TEXT NOT NULL DEFAULT '{}');"
                "INSERT INTO settings VALUES ('handle', 'old_creator');"
                "INSERT INTO sources(id,kind,uploader,created_at) VALUES ('src_one', 'url', 'old_creator', '2026-01-01');"
                "INSERT INTO sources(id,kind,uploader,created_at) VALUES ('src_two', 'url', 'other_creator', '2026-01-01');"
                "INSERT INTO sources(id,kind,uploader,created_at) VALUES ('src_three', 'local', NULL, '2026-01-01');"
            )
            conn.commit()
            conn.close()
            db = Database(path)
            accounts = db.query("SELECT * FROM accounts")
            self.assertEqual(len(accounts), 1)
            self.assertEqual(accounts[0]["handle"], "old_creator")
            self.assertEqual(db.get_setting("active_account_id"), accounts[0]["id"])
            rows = {row["id"]: row for row in db.query("SELECT id, account_id FROM sources")}
            self.assertEqual(rows["src_one"]["account_id"], accounts[0]["id"])
            self.assertEqual(rows["src_two"]["account_id"], accounts[0]["id"])
            self.assertEqual(rows["src_three"]["account_id"], accounts[0]["id"])
            self.assertEqual(db.get_setting("content_scope_version"), "1")
            # Opening the migrated database again must be idempotent.
            db2 = Database(path)
            self.assertEqual(len(db2.query("SELECT * FROM accounts")), 1)

    def test_existing_accounts_gain_an_empty_group_column(self):
        with tempfile.TemporaryDirectory(prefix="mashcut_group_migration_") as tmp:
            path = Path(tmp) / "old_accounts.db"
            conn = sqlite3.connect(path)
            conn.execute(
                "CREATE TABLE accounts ("
                "id TEXT PRIMARY KEY, handle TEXT NOT NULL COLLATE NOCASE UNIQUE, "
                "name TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, "
                "last_used_at TEXT NOT NULL, archived_at TEXT)"
            )
            conn.execute(
                "INSERT INTO accounts(id, handle, name, created_at, last_used_at) "
                "VALUES('acc_old', 'old_shop', '旧账号', '2026-01-01', '2026-01-01')"
            )
            conn.commit()
            conn.close()
            db = Database(path)
            account = db.query_one("SELECT handle, group_name FROM accounts WHERE id = 'acc_old'")
            self.assertEqual(account["handle"], "old_shop")
            self.assertEqual(account["group_name"], "")


class AccountApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="mashcut_account_api_")
        cls.ctx = create_context(ROOT, str(Path(cls.tmp.name) / "data"), workers=1)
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

    def request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        auth: bool = True,
        extra_headers: dict[str, str] | None = None,
    ):
        import urllib.error
        import urllib.request

        headers = {"X-MC-Token": self.token} if auth else {}
        if extra_headers:
            headers.update(extra_headers)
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

    def test_account_crud_routes_and_legacy_settings_endpoint(self):
        status, state = self.request("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["accounts"], [])
        self.assertEqual(state["settings"]["handle"], "")
        self.assertEqual(state["limits"]["max_accounts"], service.MAX_ACCOUNTS)

        status, payload = self.request("POST", "/api/accounts", {"handle": "alpha", "name": "主号"}, auth=False)
        self.assertEqual(status, 403)

        status, payload = self.request(
            "POST",
            "/api/accounts",
            {"handle": "@alpha", "name": "主号", "group": "美区"},
        )
        self.assertEqual(status, 200, payload)
        alpha_id = payload["account"]["id"]
        self.assertEqual(payload["account"]["group"], "美区")
        status, payload = self.request("POST", "/api/accounts", {"handle": "beta", "name": "备用"})
        self.assertEqual(status, 200, payload)
        beta_id = payload["account"]["id"]
        status, payload = self.request("POST", "/api/accounts", {"handle": "ALPHA"})
        self.assertEqual(status, 400)
        self.assertIn("已在账号列表", payload["error"])

        status, state = self.request("GET", "/api/state")
        self.assertEqual(state["settings"]["handle"], "beta")
        self.assertEqual(state["settings"]["active_account_id"], beta_id)
        self.assertEqual(state["accounts"][0]["id"], beta_id)
        self.assertTrue(state["accounts"][0]["active"])

        status, payload = self.request("POST", f"/api/accounts/{alpha_id}/activate")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["handle"], "alpha")
        status, state = self.request("GET", "/api/state")
        self.assertEqual(state["settings"]["handle"], "alpha")
        self.assertEqual(state["accounts"][0]["id"], alpha_id)

        status, payload = self.request(
            "PUT",
            f"/api/accounts/{alpha_id}",
            {"name": "靴子主号", "group": "美区重点"},
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["account"]["name"], "靴子主号")
        self.assertEqual(payload["account"]["group"], "美区重点")
        status, state = self.request("GET", "/api/state")
        alpha = next(item for item in state["accounts"] if item["id"] == alpha_id)
        self.assertEqual(alpha["group"], "美区重点")

        # Legacy settings endpoint still works and now adds/activates an account.
        status, payload = self.request("PUT", "/api/settings", {"handle": "@gamma"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["handle"], "gamma")
        status, state = self.request("GET", "/api/state")
        self.assertEqual(len(state["accounts"]), 3)
        self.assertEqual(state["settings"]["handle"], "gamma")

        status, payload = self.request("DELETE", f"/api/accounts/{alpha_id}")
        self.assertEqual(status, 200, payload)
        status, state = self.request("GET", "/api/state")
        self.assertEqual([a["handle"] for a in state["accounts"] if not a["active"]], ["beta"])
        self.assertEqual(state["settings"]["handle"], "gamma")

        status, payload = self.request("POST", "/api/accounts/acc_missing/activate")
        self.assertEqual(status, 400)
        self.assertIn("不存在", payload["error"])

    def test_stale_account_header_cannot_write_to_new_active_account(self):
        status, payload = self.request("POST", "/api/accounts", {"handle": "scope_a"})
        self.assertEqual(status, 200, payload)
        account_a = payload["account"]["id"]
        status, payload = self.request(
            "POST",
            "/api/categories",
            {"name": "A 款"},
            extra_headers={"X-MC-Account": account_a},
        )
        self.assertEqual(status, 200, payload)
        category_a = payload["category"]["id"]

        status, payload = self.request("POST", "/api/accounts", {"handle": "scope_b"})
        self.assertEqual(status, 200, payload)
        account_b = payload["account"]["id"]

        # A delayed request from the tab still showing account A must not
        # create a category in account B after another tab switched accounts.
        status, payload = self.request(
            "POST",
            "/api/categories",
            {"name": "误建分类"},
            extra_headers={"X-MC-Account": account_a},
        )
        self.assertEqual(status, 409, payload)
        status, state = self.request("GET", "/api/state")
        self.assertEqual(state["settings"]["active_account_id"], account_b)
        self.assertEqual(state["categories"], [])

        # Audio is the intentional shared resource, so its writes are exempt.
        status, payload = self.request(
            "POST",
            "/api/audio/scan",
            {},
            extra_headers={"X-MC-Account": account_a},
        )
        self.assertEqual(status, 200, payload)

        # A request carrying the correct scope still succeeds.
        status, payload = self.request(
            "POST",
            "/api/categories",
            {"name": "B 款"},
            extra_headers={"X-MC-Account": account_b},
        )
        self.assertEqual(status, 200, payload)
        status, payload = self.request(
            "POST",
            f"/api/accounts/{account_a}/activate",
            extra_headers={"X-MC-Account": account_b},
        )
        self.assertEqual(status, 200, payload)
        status, state = self.request("GET", "/api/state")
        self.assertEqual([item["id"] for item in state["categories"]], [category_a])

        self.request("DELETE", f"/api/accounts/{account_a}")
        self.request("DELETE", f"/api/accounts/{account_b}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
