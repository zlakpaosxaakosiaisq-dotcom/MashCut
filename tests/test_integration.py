from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import media  # noqa: E402
from app.server import make_server  # noqa: E402
from app.service import create_context  # noqa: E402


class Client:
    def __init__(self, base_url: str, token: str):
        self.base_url = base_url
        self.token = token

    def request(self, method: str, path: str, *, json_body=None, raw_body: bytes | None = None,
                auth: bool = True, headers: dict[str, str] | None = None) -> tuple[int, dict, bytes]:
        hdrs = dict(headers or {})
        if auth:
            hdrs["X-MC-Token"] = self.token
        data = raw_body
        if json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(self.base_url + path, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                return response.status, dict(response.headers.items()), response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers.items()), exc.read()

    def json(self, method: str, path: str, **kwargs) -> tuple[int, dict]:
        status, _, body = self.request(method, path, **kwargs)
        return status, json.loads(body.decode("utf-8"))


class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="mashcut_integration_", ignore_cleanup_errors=True)
        cls.ctx = create_context(ROOT, str(Path(cls.tmp.name) / "data"), workers=2)
        cls.server = make_server(cls.ctx, "127.0.0.1", 0)
        port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        cls.thread.start()
        cls.client = Client(cls.base_url, cls.server.token)

    @classmethod
    def tearDownClass(cls):
        try:
            for job in cls.ctx.db.query("SELECT id FROM jobs WHERE status IN ('queued','running')"):
                cls.ctx.jobs.cancel(job["id"])
            time.sleep(0.8)
            cls.server.shutdown()
            cls.server.server_close()
            cls.thread.join(timeout=5)
            cls.ctx.jobs.shutdown()
        finally:
            cls.tmp.cleanup()

    def wait_for(self, predicate, timeout: float = 240.0, interval: float = 0.5):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            status, state = self.client.json("GET", "/api/state")
            self.assertEqual(status, 200)
            last = state
            if predicate(state):
                return state
            time.sleep(interval)
        self.fail(f"timed out waiting for state; last stats={last.get('stats') if last else None}")

    def test_full_local_workflow(self):
        if not self.ctx.env.can_render:
            self.skipTest("ffmpeg/ffprobe not available")

        # health and shell
        status, payload = self.client.json("GET", "/api/health", auth=False)
        self.assertEqual(status, 200)
        self.assertEqual(payload["app"], "mashcut")
        status, headers, html = self.client.request("GET", "/", auth=False)
        self.assertEqual(status, 200)
        text = html.decode("utf-8")
        self.assertIn('name="mc-token"', text)
        self.assertNotIn("__MC_TOKEN__", text)
        self.assertIn("mc_token=", headers.get("Set-Cookie", ""))
        self.assertIn("default-src 'self'", headers.get("Content-Security-Policy", ""))

        # auth boundary
        status, payload = self.client.json("GET", "/api/state", auth=False)
        self.assertEqual(status, 403)
        status, payload = self.client.json("POST", "/api/settings", json_body={"handle": "demo_creator"}, auth=False)
        self.assertEqual(status, 403)

        status, state = self.client.json("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["settings"]["handle"], "")
        self.assertTrue(state["stats"]["demo_available"])
        self.assertGreaterEqual(len(state["presets"]), 3)

        # bind account
        status, payload = self.client.json("PUT", "/api/settings", json_body={"handle": "@demo_creator"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["handle"], "demo_creator")
        status, payload = self.client.json("PUT", "/api/settings", json_body={"handle": "https://example.com/@someone"})
        self.assertEqual(status, 400)

        # rights gate and URL validation (no network download is attempted)
        status, payload = self.client.json("POST", "/api/sources/urls", json_body={"text": "https://www.tiktok.com/@demo_creator/video/123", "confirm": False})
        self.assertEqual(status, 400)
        self.assertIn("勾选", payload["error"])
        status, payload = self.client.json("POST", "/api/sources/urls", json_body={"text": "https://example.com/@demo_creator/video/123", "confirm": True})
        self.assertEqual(status, 400)
        self.assertIn("tiktok.com", payload["error"])

        # synthetic demo sources
        status, payload = self.client.json("POST", "/api/demo/load")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["added"], 4)
        status, state = self.client.json("GET", "/api/state")
        self.assertEqual(state["stats"]["source_count"], 4)
        self.assertEqual(state["audio_stats"]["count"], 4)
        self.assertTrue(all(track["source"] == "seed" for track in state["audio_tracks"]))
        self.assertTrue(all(track["url"].startswith("/api/audio/") for track in state["audio_tracks"]))
        self.assertTrue(all(source["status"] == "ready" for source in state["sources"]))
        self.assertTrue(all(source["rights_confirmed_at"] for source in state["sources"]))
        self.assertTrue(all(source["watermark_free"] for source in state["sources"]))
        self.assertTrue(all(source["video_url"] for source in state["sources"]))
        source = state["sources"][0]

        # Ready sources are playable in the browser: Range/seek, HEAD and full GET.
        status, headers, chunk = self.client.request("GET", source["video_url"], headers={"Range": "bytes=0-1023"})
        self.assertEqual(status, 206)
        self.assertEqual(len(chunk), 1024)
        self.assertEqual(headers.get("Content-Type"), "video/mp4")
        self.assertEqual(headers.get("Accept-Ranges"), "bytes")
        self.assertIn("bytes 0-1023/", headers.get("Content-Range", ""))
        status, headers, whole = self.client.request("GET", source["video_url"])
        self.assertEqual(status, 200)
        self.assertEqual(len(whole), source["filesize"])
        status, headers, _ = self.client.request("HEAD", source["video_url"])
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "video/mp4")
        self.assertEqual(headers.get("Content-Length"), str(source["filesize"]))
        status, headers, _ = self.client.request("GET", source["video_url"], headers={"Range": "bytes=999999999-"})
        self.assertEqual(status, 416)
        status, payload = self.client.json("POST", "/api/demo/load")
        self.assertEqual(payload["added"], 0)
        self.assertEqual(payload["skipped"], 4)

        # local upload goes through raw streaming endpoint
        demo_file = ROOT / "demo" / "clips" / "demo_move_daily.mp4"
        raw = demo_file.read_bytes()
        status, headers, body = self.client.request(
            "POST",
            "/api/sources/local?filename=" + urllib.parse.quote("我的原片.mp4") + "&confirm=1",
            raw_body=raw,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(status, 200, body[:300])
        uploaded = json.loads(body.decode("utf-8"))
        self.assertTrue(uploaded["source_id"].startswith("src_"))
        status, state = self.client.json("GET", "/api/state")
        self.assertEqual(state["stats"]["source_count"], 5)
        local_sources = [s for s in state["sources"] if s["kind"] == "local"]
        self.assertEqual(len(local_sources), 1)
        self.assertEqual(local_sources[0]["title"], "我的原片")
        self.assertEqual(local_sources[0]["duration"], 8.0)

        # audio library HTTP: upload a video's audio, rename, Range preview, delete
        status, headers, audio_body = self.client.request(
            "POST",
            "/api/audio/upload?filename=" + urllib.parse.quote("我的上传配乐.mp4") + "&confirm=1",
            raw_body=raw,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(status, 200, audio_body[:300])
        uploaded_audio = json.loads(audio_body.decode("utf-8"))
        self.assertFalse(uploaded_audio["duplicate"])
        uploaded_track = uploaded_audio["track"]
        self.assertTrue(uploaded_track["id"].startswith("aud_"))
        self.assertEqual(uploaded_track["source"], "upload")
        status, state = self.client.json("GET", "/api/state")
        self.assertEqual(state["audio_stats"]["count"], 5)
        status, payload = self.client.json(
            "POST", "/api/audio/rename",
            json_body={"id": uploaded_track["id"], "title": "改名为上传配乐"},
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["track"]["title"], "改名为上传配乐")
        status, headers, audio_chunk = self.client.request(
            "GET", uploaded_track["url"], headers={"Range": "bytes=0-1023"}
        )
        self.assertEqual(status, 206)
        self.assertEqual(len(audio_chunk), 1024)
        self.assertEqual(headers.get("Content-Type"), "audio/mp4")
        status, payload = self.client.json("DELETE", f"/api/audio/{uploaded_track['id']}")
        self.assertEqual(status, 200, payload)
        status, state = self.client.json("GET", "/api/state")
        self.assertEqual(state["audio_stats"]["count"], 4)

        # render two variants in parallel
        status, payload = self.client.json(
            "POST", "/api/render",
            json_body={"preset": "fast", "target_duration": 10, "count": 2, "title": "周末出逃", "audio_mode": "library"},
        )
        self.assertEqual(status, 200, payload)
        batch_id = payload["batch_id"]
        variant_ids = payload["variant_ids"]
        self.assertEqual(len(variant_ids), 2)

        state = self.wait_for(
            lambda s: all(
                v["status"] not in ("queued", "running") for v in s["variants"] if v["batch_id"] == batch_id
            ) and not any(b["id"] == batch_id and b["status"] == "running" for b in s["batches"]),
            timeout=240,
        )
        batch = next(b for b in state["batches"] if b["id"] == batch_id)
        self.assertEqual(batch["status"], "done", batch)
        variants = sorted([v for v in state["variants"] if v["batch_id"] == batch_id], key=lambda v: v["title"])
        self.assertEqual(len(variants), 2)
        self.assertTrue(all(v["status"] == "done" for v in variants), variants)

        signatures = set()
        audio_ids = set()
        for variant in variants:
            self.assertAlmostEqual(variant["duration"], 10.0, delta=0.2)
            self.assertEqual(variant["width"], 1080)
            self.assertEqual(variant["height"], 1920)
            self.assertAlmostEqual(variant["fps"], 30.0, delta=0.1)
            self.assertGreater(variant["filesize"], 100_000)
            self.assertIsNotNone(variant["render_seconds"])
            self.assertGreater(variant["render_seconds"], 0.1)
            self.assertTrue(variant["video_url"])
            self.assertTrue(variant["cover_url"])
            self.assertTrue(variant["manifest_url"])
            signatures.add(variant["metrics"]["edit_signature"])
            self.assertEqual(variant["plan"]["audio_mode"], "library")
            self.assertFalse(variant["plan"]["keep_audio"])
            self.assertIsNotNone(variant["plan"]["audio_source"])
            self.assertEqual(variant["metrics"]["audio_mode"], "library")
            self.assertEqual(variant["metrics"]["audio_source_id"], variant["plan"]["audio_source"]["id"])
            audio_ids.add(variant["plan"]["audio_source"]["id"])
            self.assertGreaterEqual(variant["metrics"]["shot_count"], 2)
            self.assertGreaterEqual(variant["metrics"]["source_count"], 1)
            self.assertNotIn("_path", json.dumps(variant["plan"], ensure_ascii=False))

            # file and codecs
            row = self.ctx.db.query_one("SELECT * FROM variants WHERE id=?", (variant["id"],))
            out_path = self.ctx.paths.abs(row["path"])
            self.assertTrue(out_path.is_file())
            info = media.probe_media(self.ctx.env.ffprobe, out_path)
            self.assertAlmostEqual(info["duration"], 10.0, delta=0.2)
            self.assertEqual((info["width"], info["height"]), (1080, 1920))
            self.assertTrue(info["has_audio"])
            self.assertTrue(out_path.with_suffix(".manifest.json").is_file())

            # range request for browser seeking
            status, headers, chunk = self.client.request("GET", variant["video_url"], headers={"Range": "bytes=0-1023"})
            self.assertEqual(status, 206)
            self.assertEqual(len(chunk), 1024)
            self.assertEqual(headers.get("Content-Type"), "video/mp4")
            self.assertIn("bytes 0-1023/", headers.get("Content-Range", ""))
            status, headers, _ = self.client.request("GET", variant["video_url"], headers={"Range": "bytes=999999999-"})
            self.assertEqual(status, 416)

            status, headers, cover = self.client.request("GET", variant["cover_url"])
            self.assertEqual(status, 200)
            self.assertEqual(headers.get("Content-Type"), "image/jpeg")
            self.assertGreater(len(cover), 1000)

            status, headers, manifest_raw = self.client.request("GET", variant["manifest_url"])
            self.assertEqual(status, 200)
            manifest = json.loads(manifest_raw.decode("utf-8"))
            self.assertEqual(manifest["tool"], "MashCut")
            self.assertIn("rights_attestation", manifest)
            self.assertIn("不下载、不搬运他人作品", " ".join(manifest["compliance_notes"]))
            self.assertEqual(manifest["edit_plan"]["audio_mode"], "library")
            self.assertEqual(manifest["edit_plan"]["audio_source"]["id"], variant["plan"]["audio_source"]["id"])
            self.assertTrue(manifest["edit_plan"]["audio_source"]["title"])
            self.assertTrue(manifest["sources"])
            self.assertTrue(all(source["rights_confirmed_at"] for source in manifest["sources"]))
            self.assertTrue(all(source["sha256"] for source in manifest["sources"]))
            self.assertEqual(len(manifest["edit_plan"]["shots"]), variant["metrics"]["shot_count"])
            self.assertIsNotNone(manifest["edit_plan"]["band"])
            self.assertEqual(manifest["edit_plan"]["band"], variant["plan"]["band"])
            band = manifest["edit_plan"]["band"]
            for shot in manifest["edit_plan"]["shots"]:
                self.assertGreaterEqual(shot["start"], band["start"] - 0.002)
                self.assertLessEqual(shot["start"] + shot["src_len"], band["end"] + 0.002)
            self.assertNotIn("_path", json.dumps(manifest, ensure_ascii=False))
            def has_private_key(value):
                if isinstance(value, dict):
                    return any(str(k).startswith("_") or has_private_key(v) for k, v in value.items())
                if isinstance(value, list):
                    return any(has_private_key(v) for v in value)
                return False
            self.assertFalse(has_private_key(manifest), "manifest must not contain internal private keys")
            for shot in manifest["edit_plan"]["shots"]:
                self.assertTrue(any(source["id"] == shot["source_id"] for source in manifest["sources"]))
                self.assertGreater(shot["out_len"], 0.3)

        self.assertEqual(len(signatures), 2, "two variants should have different edit signatures")
        self.assertEqual(len(audio_ids), 2, "two variants should receive different library tracks")

        # downloadable response
        first = variants[0]
        status, headers, payload_bytes = self.client.request("GET", first["video_url"] + "?download=1")
        self.assertEqual(status, 200)
        self.assertIn("attachment", headers.get("Content-Disposition", ""))
        self.assertEqual(len(payload_bytes), first["filesize"])

        # cancellation path
        status, cancel_payload = self.client.json(
            "POST", "/api/render",
            json_body={"preset": "story", "target_duration": 20, "count": 3, "title": "取消测试", "keep_audio": False},
        )
        self.assertEqual(status, 200, cancel_payload)
        cancel_batch_id = cancel_payload["batch_id"]
        status, cancel_result = self.client.json("POST", f"/api/batches/{cancel_batch_id}/cancel")
        self.assertEqual(status, 200, cancel_result)
        self.assertGreaterEqual(cancel_result["cancelled"], 1)
        state = self.wait_for(
            lambda s: all(v["status"] not in ("queued", "running") for v in s["variants"] if v["batch_id"] == cancel_batch_id)
            and not any(b["id"] == cancel_batch_id and b["status"] == "running" for b in s["batches"])
            and s["stats"]["active_count"] == 0,
            timeout=30,
        )
        cancelled_variants = [v for v in state["variants"] if v["batch_id"] == cancel_batch_id]
        self.assertTrue(cancelled_variants)
        self.assertTrue(all(v["status"] in ("cancelled", "done", "failed") for v in cancelled_variants))
        self.assertTrue(any(v["status"] == "cancelled" for v in cancelled_variants))
        self.assertEqual(state["stats"]["active_count"], 0)

        # delete a done variant and its files
        second = variants[1]
        status, _ = self.client.json("DELETE", f"/api/variants/{second['id']}")
        self.assertEqual(status, 200)
        status, state = self.client.json("GET", "/api/state")
        self.assertFalse(any(v["id"] == second["id"] for v in state["variants"]))
        self.assertFalse(self.ctx.paths.outputs.joinpath(batch_id, second["id"] + ".mp4").exists())

        # source in completed history can be removed without breaking the remaining output
        status, _ = self.client.json("DELETE", f"/api/sources/{uploaded['source_id']}")
        self.assertEqual(status, 200)
        status, state = self.client.json("GET", "/api/state")
        self.assertEqual(state["stats"]["source_count"], 4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
