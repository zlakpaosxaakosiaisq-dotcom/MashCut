"""Drive the real audio library UI with a fake yt-dlp and capture screenshots."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.server import make_server  # noqa: E402
from app.service import create_context  # noqa: E402

SHOTS = ROOT / "docs" / "screenshots"
REPORT = ROOT / "docs" / "audio-url-ui-report.json"
URL = "https://www.tiktok.com/@sound_creator/video/7412345678901234567"
SHARE_TEXT = f"这个声音太适合通勤了 {URL}?is_from_webapp=1，快来听"

FAKE_YTDLP = r'''
import json
import shutil
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
args = sys.argv[1:]
media = Path(r"__MEDIA__")
if "--dump-single-json" in args:
    print(json.dumps({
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
    }, ensure_ascii=False))
else:
    output = args[args.index("--output") + 1]
    destination = Path(output.replace("%(ext)s", "m4a"))
    shutil.copyfile(media, destination)
'''


def wait_eval(page, expression: str, timeout: float = 30_000, interval: float = 0.2) -> None:
    """Poll with CDP evaluate (Playwright's wait_for_function uses eval, blocked by CSP)."""
    deadline = time.time() + timeout / 1000.0
    last_error = None
    while time.time() < deadline:
        try:
            if page.evaluate(expression):
                return
        except Exception as exc:
            last_error = exc
        page.wait_for_timeout(int(interval * 1000))
    raise TimeoutError(f"condition not met: {expression} ({last_error})")


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mashcut_audio_ui_", ignore_cleanup_errors=True) as tmp_name:
        tmp = Path(tmp_name)
        ctx = create_context(ROOT, str(tmp / "data"), workers=1)
        if not ctx.env.ffmpeg or not ctx.env.ffprobe:
            print("ffmpeg/ffprobe not available")
            return 1

        media = tmp / "source.m4a"
        subprocess.run(
            [
                ctx.env.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=2.5",
                "-c:a", "aac", "-b:a", "128k", str(media),
            ],
            check=True,
        )
        fake = tmp / "fake_ytdlp.py"
        fake.write_text(FAKE_YTDLP.replace("__MEDIA__", str(media)).replace("__URL__", URL), encoding="utf-8")
        ctx.env.ytdlp = [sys.executable, str(fake)]
        ctx.env.ytdlp_exe = sys.executable

        server = make_server(ctx, "127.0.0.1", 0)
        port = server.server_address[1]
        url = f"http://127.0.0.1:{port}"
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()

        console_errors: list[str] = []
        page_errors: list[str] = []
        failed_requests: list[str] = []
        http_errors: list[dict] = []
        report: dict = {}
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(channel="chrome", headless=True)
                context = browser.new_context(
                    viewport={"width": 1440, "height": 1000},
                    device_scale_factor=1,
                    color_scheme="dark",
                    locale="zh-CN",
                )
                page = context.new_page()
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
                page.on("pageerror", lambda exc: page_errors.append(str(exc)))
                page.on("requestfailed", lambda req: failed_requests.append(f"{req.method} {req.url} :: {req.failure}"))
                page.on(
                    "response",
                    lambda res: http_errors.append({"status": res.status, "url": res.url}) if res.status >= 400 else None,
                )

                page.goto(url, wait_until="networkidle")
                page.wait_for_selector("#loadingScreen.hide", state="attached", timeout=15000)
                page.wait_for_timeout(350)
                page.click('.sidebar .nav-item[data-nav="audio"]')
                page.wait_for_selector("#view-audio:not([hidden])", timeout=5000)
                wait_eval(page, "document.querySelectorAll('#audioGrid .audio-card').length === 4", timeout=5000)
                report["seeded_tracks"] = page.locator("#audioGrid .audio-title").all_inner_texts()
                report["desktop_overflow_initial"] = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")

                # Empty input -> clear inline error, without calling the server.
                page.click("#audioUrlImportBtn")
                wait_eval(page, "!document.querySelector('#audioUrlStatus').hidden && document.querySelector('#audioUrlStatus').textContent.includes('请先粘贴')", timeout=3000)
                report["empty_url_error"] = page.locator("#audioUrlStatus").inner_text()

                # Rights confirmation is required before any request is sent.
                page.fill("#audioUrlInput", SHARE_TEXT)
                page.click("#audioUrlImportBtn")
                wait_eval(page, "document.querySelector('#audioUrlStatus').textContent.includes('勾选')", timeout=3000)
                report["no_rights_error"] = page.locator("#audioUrlStatus").inner_text()
                report["input_kept_after_rights_error"] = page.input_value("#audioUrlInput") == SHARE_TEXT
                report["count_after_rights_error"] = page.locator("#audioGrid .audio-card").count()

                page.click("#audioRightsLabel")
                wait_eval(page, "document.querySelector('#audioRightsCheck').checked === true", timeout=3000)
                page.click("#audioUrlImportBtn")
                wait_eval(
                    page,
                    "document.querySelectorAll('#audioGrid .audio-card').length === 5 && document.querySelector('#audioUrlStatus').textContent.includes('已从 TikTok 导入')",
                    timeout=30000,
                )
                report["after_import_count"] = page.locator("#audioGrid .audio-card").count()
                imported = page.locator("#audioGrid .audio-card", has=page.locator(".audio-title", has_text="原创配乐 · 夏日通勤"))
                report["imported_title"] = imported.locator(".audio-title").inner_text()
                report["imported_tags"] = imported.locator(".audio-tag").all_inner_texts()
                report["imported_author"] = imported.locator(".audio-tag").nth(1).inner_text()
                report["imported_source_href"] = imported.locator("a.audio-tag").get_attribute("href")
                report["success_status"] = page.locator("#audioUrlStatus").inner_text()
                report["input_cleared_after_success"] = page.input_value("#audioUrlInput") == ""
                report["button_ready_after_success"] = page.evaluate(
                    "(() => { const b = document.querySelector('#audioUrlImportBtn'); return {disabled: b.disabled, text: b.textContent, loading: b.classList.contains('loading')}; })()"
                )
                page.wait_for_timeout(3600)
                page.screenshot(path=str(SHOTS / "21-audio-url-import.png"), full_page=True)
                print("21-audio-url-import captured")

                # Mobile: the URL field and submit button stack without horizontal scrolling.
                page.set_viewport_size({"width": 390, "height": 844})
                page.wait_for_timeout(450)
                page.evaluate("window.scrollTo({top: 0, behavior: 'instant'})")
                page.wait_for_timeout(250)
                report["mobile_overflow"] = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
                report["mobile_url_row_direction"] = page.evaluate(
                    "getComputedStyle(document.querySelector('.audio-url-row')).flexDirection"
                )
                report["mobile_button_width"] = page.evaluate(
                    "Math.round(document.querySelector('#audioUrlImportBtn').getBoundingClientRect().width)"
                )
                page.screenshot(path=str(SHOTS / "21-audio-url-import-mobile.png"), full_page=True)
                print("21-audio-url-import-mobile captured")
                page.set_viewport_size({"width": 1440, "height": 1000})
                page.wait_for_timeout(400)

                # Enter submits too; a duplicate never adds another card.
                page.fill("#audioUrlInput", URL)
                page.press("#audioUrlInput", "Enter")
                wait_eval(page, "document.querySelector('#audioUrlStatus').textContent.includes('已有同一段音轨')", timeout=30000)
                report["duplicate_status"] = page.locator("#audioUrlStatus").inner_text()
                report["count_after_duplicate"] = page.locator("#audioGrid .audio-card").count()

                # Other sites are rejected and the URL stays in the input for editing.
                invalid_url = "https://example.com/@sound_creator/video/7412345678901234567"
                page.fill("#audioUrlInput", invalid_url)
                page.click("#audioUrlImportBtn")
                wait_eval(page, "document.querySelector('#audioUrlStatus').textContent.includes('tiktok.com')", timeout=10000)
                report["invalid_url_error"] = page.locator("#audioUrlStatus").inner_text()
                report["invalid_url_kept"] = page.input_value("#audioUrlInput") == invalid_url
                report["count_after_invalid_url"] = page.locator("#audioGrid .audio-card").count()

                # The imported M4A is playable through the existing in-page preview.
                imported.locator('[data-action="play-audio"]').click()
                wait_eval(
                    page,
                    "(() => { const a = document.querySelector('#audioPreview'); return a.readyState >= 1 && a.duration > 0; })()",
                    timeout=15000,
                )
                report["preview"] = page.evaluate(
                    "(() => { const a = document.querySelector('#audioPreview'); return {duration: a.duration, readyState: a.readyState}; })()"
                )
                report["preview"]["title"] = imported.locator(".audio-title").inner_text()
                imported.locator('[data-action="play-audio"]').click()
                wait_eval(page, "document.querySelector('#audioPreview').paused === true", timeout=5000)
                report["preview_stopped"] = page.evaluate("document.querySelector('#audioPreview').paused === true")
                report["desktop_overflow_final"] = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
                browser.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            ctx.jobs.shutdown()

        report["console_errors"] = console_errors
        report["page_errors"] = page_errors
        report["failed_requests"] = failed_requests
        report["http_errors"] = http_errors
        report["unexpected_console_errors"] = [item for item in console_errors if "status of 400" not in item]
        expected_http_error = any(item["status"] == 400 and item["url"].endswith("/api/audio/url") for item in http_errors)
        report["ok"] = (
            not report["unexpected_console_errors"]
            and not page_errors
            and not failed_requests
            and expected_http_error
            and len(http_errors) == 1
            and report.get("after_import_count") == 5
            and report.get("count_after_duplicate") == 5
            and report.get("count_after_invalid_url") == 5
            and report.get("desktop_overflow_final", 1) <= 0
            and report.get("mobile_overflow", 1) <= 0
            and report.get("mobile_url_row_direction") == "column"
        )
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
