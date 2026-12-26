"""Drive the real UI in Chrome, exercise the main flow and capture screenshots."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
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
DATA = ROOT / "demo" / "ui_data"


def wait_eval(page, expression: str, timeout: float = 30_000, interval: float = 0.25) -> None:
    """Poll with CDP evaluate (Playwright's wait_for_function uses eval, blocked by our CSP)."""
    deadline = time.time() + timeout / 1000.0
    last_error = None
    while time.time() < deadline:
        try:
            if page.evaluate(expression):
                return
        except Exception as exc:  # page might be navigating / reloading
            last_error = exc
        page.wait_for_timeout(int(interval * 1000))
    raise TimeoutError(f"condition not met: {expression} ({last_error})")


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    if DATA.exists():
        shutil.rmtree(DATA)
    DATA.mkdir(parents=True, exist_ok=True)
    scratch = ROOT / "_scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    upload_file = scratch / "我的咖啡原片.mp4"
    shutil.copy2(ROOT / "demo" / "clips" / "demo_coffee_morning.mp4", upload_file)

    ctx = create_context(ROOT, str(DATA), workers=2)
    audio_upload = scratch / "我的配音.wav"
    subprocess.run(
        [
            ctx.env.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "sine=frequency=523.25:duration=3.5",
            "-c:a", "pcm_s16le", str(audio_upload),
        ],
        check=True,
    )
    server = make_server(ctx, "127.0.0.1", 0)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()

    console_errors: list[str] = []
    page_errors: list[str] = []
    failed_requests: list[str] = []
    report: dict = {}

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 1000}, device_scale_factor=1, color_scheme="dark", locale="zh-CN")
            page = context.new_page()
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda exc: page_errors.append(str(exc)))
            page.on("requestfailed", lambda req: failed_requests.append(f"{req.method} {req.url} :: {req.failure}"))

            page.goto(url, wait_until="networkidle")
            page.wait_for_selector("#loadingScreen.hide", state="attached", timeout=15000)
            page.wait_for_timeout(500)
            report["title"] = page.title()
            report["desktop_overflow_initial"] = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            page.screenshot(path=str(SHOTS / "01-first-run.png"), full_page=True)
            print("01-first-run captured")

            # Settings must stay reachable from the account switcher even before the first account exists.
            page.click("#accountBtn")
            page.wait_for_selector("#accountSwitcher:not([hidden])", timeout=5000)
            report["empty_switcher_settings_visible"] = page.is_visible("#accountSwitcher #switcherSettingsBtn")
            assert report["empty_switcher_settings_visible"], "Settings entry missing from the empty account switcher"
            page.click("#switcherSettingsBtn")
            page.wait_for_selector("#settingsDialog[open]", timeout=5000)
            report["empty_state_settings_opened"] = page.evaluate("document.querySelector('#settingsDialog').open")
            assert report["empty_state_settings_opened"]
            page.keyboard.press("Escape")
            page.wait_for_selector("#settingsDialog", state="hidden", timeout=5000)

            # Bind the original account through the real form.
            page.fill("#bindHandle", "demo_creator")
            page.click("#bindForm button[type=submit]")
            wait_eval(page, "document.querySelector('#accountText').textContent.includes('@demo_creator')", timeout=15_000)
            page.wait_for_selector("#bindBanner", state="hidden")
            report["account_text"] = page.inner_text("#accountText")

            # Rights confirmation + demo sources.
            page.click("label.check-label")
            wait_eval(page, "document.querySelector('#rightsCheck').checked === true", timeout=3_000)
            page.click('#sourceEmptyStudio [data-action="load-demo"]')
            wait_eval(page, "document.querySelectorAll('#sourceGridStudio .source-card.status-ready').length === 4", timeout=30_000)

            # Local upload through the hidden file input.
            page.set_input_files("#fileInput", str(upload_file))
            wait_eval(page, "document.querySelectorAll('#sourceGridStudio .source-card.status-ready').length === 5", timeout=60_000)
            page.wait_for_timeout(4500)  # let transient toasts fade
            report["source_titles"] = page.locator("#sourceGridStudio .source-title").all_inner_texts()
            page.evaluate("window.scrollTo({top: 0, behavior: 'instant'})")
            page.wait_for_timeout(300)
            page.screenshot(path=str(SHOTS / "02-sources-ready.png"))
            print("02-sources-ready captured")

            # Audio library: seeded tracks, real upload, and in-page preview.
            page.click('.sidebar .nav-item[data-nav="audio"]')
            page.wait_for_selector("#view-audio:not([hidden])", timeout=5000)
            wait_eval(page, "document.querySelectorAll('#audioGrid .audio-card').length === 4", timeout=5000)
            page.click("#audioImportBox label.check-label")
            wait_eval(page, "document.querySelector('#audioRightsCheck').checked === true", timeout=3000)
            page.set_input_files("#audioFileInput", str(audio_upload))
            wait_eval(page, "document.querySelectorAll('#audioGrid .audio-card').length === 5", timeout=60000)
            page.wait_for_timeout(4300)
            report["audio_tracks"] = page.locator("#audioGrid .audio-title").all_inner_texts()
            page.click("#audioGrid [data-action='play-audio']")
            wait_eval(page, "(() => { const a = document.querySelector('#audioPreview'); return a.readyState >= 1 && a.duration > 0; })()", timeout=20000)
            page.wait_for_timeout(800)
            report["audio_preview"] = page.evaluate("(() => { const a = document.querySelector('#audioPreview'); const playing = document.querySelector('#audioGrid [data-action=\"play-audio\"].btn-primary'); return {duration: a.duration, readyState: a.readyState, paused: a.paused, title: playing ? playing.closest('.audio-card').querySelector('.audio-title').textContent : ''}; })()")
            page.screenshot(path=str(SHOTS / "20-audio-library.png"))
            print("20-audio-library captured")
            page.click('#audioGrid [data-action="play-audio"].btn-primary')
            page.click('.sidebar .nav-item[data-nav="studio"]')
            page.wait_for_selector("#view-studio:not([hidden])", timeout=5000)
            page.wait_for_timeout(300)
            report["audio_mode"] = page.get_attribute("#audioModeMenu [aria-selected='true']", "data-value")

            # Configure style and render.
            page.click('#presetGrid [data-preset="fast"]')
            page.click('#targetChips [data-target="10"]')
            wait_eval(page, "document.querySelector('#renderBtnLabel').textContent.includes('2 条成片')", timeout=5_000)
            page.click("#renderBtn")
            wait_eval(page, "document.querySelectorAll('#studioOutputs .variant-card.status-done').length >= 2", timeout=240_000)
            page.wait_for_timeout(4500)  # toast fade + cover load
            report["variant_count_done"] = page.locator("#studioOutputs .variant-card.status-done").count()
            report["variant_titles"] = page.locator("#studioOutputs .variant-title").all_inner_texts()
            report["variant_audio"] = page.locator("#studioOutputs .variant-card .audio-match").all_inner_texts()
            report["desktop_overflow_final"] = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            report["broken_images"] = page.evaluate("Array.from(document.querySelectorAll('#studioOutputs img, #sourceGridStudio img')).filter(i => !i.complete || i.naturalWidth === 0).length")
            page.evaluate("window.scrollTo({top: 0, behavior: 'instant'})")
            page.wait_for_timeout(300)
            page.screenshot(path=str(SHOTS / "03-studio-complete.png"))
            print("03-studio-complete captured")

            page.locator("#outputsSection").scroll_into_view_if_needed()
            page.wait_for_timeout(400)
            page.screenshot(path=str(SHOTS / "04-outputs-section.png"))
            print("04-outputs-section captured")

            # Preview dialog + actual video metadata (H.264/AAC in installed Chrome).
            page.click("#studioOutputs .variant-card.status-done .variant-play")
            page.wait_for_selector("#previewDialog[open]", timeout=5000)
            wait_eval(page, "document.querySelector('#previewVideo').readyState >= 1 && document.querySelector('#previewVideo').videoWidth > 0", timeout=20_000)
            report["preview"] = page.evaluate("(() => { const v = document.querySelector('#previewVideo'); return {width: v.videoWidth, height: v.videoHeight, duration: v.duration, readyState: v.readyState}; })()")
            report["preview_audio_chip"] = page.locator("#previewDetails .preview-meta .audio-chip").all_inner_texts()
            report["timeline_items"] = page.locator("#previewDetails .timeline-shot").count()
            page.wait_for_timeout(700)
            page.screenshot(path=str(SHOTS / "05-preview-dialog.png"))
            print("05-preview-dialog captured")
            page.click("#previewDialog [data-close-dialog]")
            page.wait_for_selector("#previewDialog[open]", state="detached", timeout=5000)

            # Secondary views.
            page.click('.sidebar .nav-item[data-nav="outputs"]')
            page.wait_for_selector("#view-outputs:not([hidden])", timeout=5000)
            page.wait_for_timeout(400)
            page.screenshot(path=str(SHOTS / "06-outputs-library.png"), full_page=True)
            print("06-outputs-library captured")

            page.click('.sidebar .nav-item[data-nav="library"]')
            page.wait_for_selector("#view-library:not([hidden])", timeout=5000)
            page.wait_for_timeout(400)
            page.screenshot(path=str(SHOTS / "07-source-library.png"), full_page=True)
            print("07-source-library captured")

            page.click('.sidebar .nav-item[data-nav="guide"]')
            page.wait_for_selector("#view-guide:not([hidden])", timeout=5000)
            page.wait_for_timeout(400)
            page.screenshot(path=str(SHOTS / "08-guide.png"), full_page=True)
            print("08-guide captured")

            page.click("#accountBtn")
            page.wait_for_selector("#accountSwitcher:not([hidden])", timeout=5000)
            page.click("#switcherSettingsBtn")
            page.wait_for_selector("#settingsDialog[open]", timeout=5000)
            page.wait_for_timeout(300)
            report["settings_env"] = page.locator("#settingsEnv .env-row").all_inner_texts()
            report["settings_version"] = page.inner_text("#settingsVersion")
            report["settings_env_status"] = page.inner_text("#settingsEnvStatusText")

            # Multi-account management: add a second account, then switch back
            # so the rest of the flow (and the settings screenshot) uses both.
            page.fill("#accountHandleInput", "demo_studio")
            page.fill("#accountNameInput", "备用账号")
            page.fill("#accountGroupInput", "备用组")
            page.click("#accountAddBtn")
            wait_eval(page, "document.querySelectorAll('#accountList .account-row-wrap').length === 2", timeout=15_000)
            wait_eval(page, "document.querySelector('#accountText').textContent.includes('@demo_studio')", timeout=15_000)
            # The sidebar account menu is the primary switcher. Switching back
            # must restore the first account's isolated content.
            page.click("#settingsDialog [data-close-dialog]")
            page.click('.sidebar .nav-item[data-nav="studio"]')
            page.wait_for_selector("#view-studio:not([hidden])", timeout=5000)
            page.wait_for_timeout(300)
            page.click("#accountBtn")
            page.wait_for_selector("#accountSwitcher:not([hidden])", timeout=5000)
            page.wait_for_timeout(300)
            report["switcher_stats"] = page.locator("#accountSwitcherList .switcher-row .switcher-stats").all_inner_texts()
            report["switcher_groups"] = page.locator("#accountSwitcherList .switcher-group-name").all_inner_texts()
            page.screenshot(path=str(SHOTS / "12-account-switcher.png"))
            print("12-account-switcher captured")
            # Search narrows the list without changing the active account.
            page.fill("#switcherSearchInput", "demo_creator")
            page.wait_for_timeout(200)
            if page.locator("#accountSwitcherList .switcher-row").count() != 1:
                raise AssertionError("account search did not narrow to demo_creator")
            page.click("#switcherSearchClear")
            page.wait_for_timeout(200)
            page.locator("#accountSwitcherList .switcher-row", has_text="@demo_creator").click()
            wait_eval(page, "document.querySelector('#accountText').textContent.includes('@demo_creator')", timeout=15_000)
            page.wait_for_selector("#accountSwitcher", state="hidden", timeout=5000)
            wait_eval(page, "document.querySelector('#navSourceCount').textContent === '5'", timeout=15_000)
            page.click("#accountBtn")
            page.wait_for_selector("#accountSwitcher:not([hidden])", timeout=5000)
            page.click("#switcherSettingsBtn")
            page.wait_for_selector("#settingsDialog[open]", timeout=5000)
            report["accounts"] = page.locator("#accountList .account-row-wrap .account-handle").all_inner_texts()
            report["active_account"] = page.inner_text("#accountText")
            page.wait_for_timeout(400)
            page.screenshot(path=str(SHOTS / "09-settings.png"))
            print("09-settings captured")
            page.click("#settingsDialog [data-close-dialog]")

            # Mobile layout sanity check.
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(url, wait_until="networkidle")
            page.wait_for_selector("#loadingScreen.hide", state="attached", timeout=15000)
            page.wait_for_timeout(500)
            page.click('.sidebar .nav-item[data-nav="studio"]')
            page.wait_for_timeout(500)
            report["mobile_overflow"] = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            page.screenshot(path=str(SHOTS / "10-mobile.png"))
            print("10-mobile captured")

            browser.close()
    finally:
        for job in ctx.db.query("SELECT id FROM jobs WHERE status IN ('queued','running')"):
            ctx.jobs.cancel(job["id"])
        time.sleep(0.5)
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        ctx.jobs.shutdown()

    report["console_errors"] = console_errors
    report["page_errors"] = page_errors
    report["failed_requests"] = failed_requests
    (ROOT / "_scratch" / "ui_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0 if not (console_errors or page_errors) else 1


if __name__ == "__main__":
    raise SystemExit(main())
