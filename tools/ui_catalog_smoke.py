"""Real-Chrome smoke test for recent-video picking, categories and category render."""
from __future__ import annotations

import json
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

FAKE_YTDLP = r'''
import json, os, re, shutil, sys
MEDIA = r"__MEDIA__"
args = sys.argv[1:]
url = args[-1] if args else ""

if "--flat-playlist" in args:
    entries = []
    for index in range(50):
        vid = str(7610000000000000000 + index)
        entries.append({
            "id": vid,
            "title": f"近况原片 {index + 1:02d}",
            "duration": 8.0,
            "url": f"https://www.tiktok.com/@demo_shop/video/{vid}",
        })
    print(json.dumps({"_type": "playlist", "id": "demo_shop", "title": "demo_shop", "entries": entries}, ensure_ascii=False))
    sys.exit(0)

match = re.search(r"/video/(\d+)", url)
vid = match.group(1) if match else "7610000000000000000"

if "--dump-single-json" in args:
    print(json.dumps({
        "id": vid,
        "title": f"原创素材 #{vid[-4:]}",
        "description": f"原创素材 #{vid[-4:]}",
        "uploader": "demo_shop",
        "uploader_url": "https://www.tiktok.com/@demo_shop",
        "uploader_id": "123456789",
        "webpage_url": f"https://www.tiktok.com/@demo_shop/video/{vid}",
        "extractor": "TikTok",
        "duration": 8.0,
        "formats": [
            {"format_id": "download_addr-0", "format_note": "Download video, watermarked", "url": "https://example.invalid/1", "vcodec": "h264", "acodec": "aac", "height": 1080, "tbr": 3000},
            {"format_id": "play_addr", "format_note": "Direct video, watermarked", "url": "https://example.invalid/2", "vcodec": "h264", "acodec": "aac", "height": 1080, "tbr": 3000},
            {"format_id": "h264_720p_1", "format_note": "Playback video", "url": "https://example.invalid/3", "vcodec": "h264", "acodec": "aac", "height": 720, "tbr": 1800, "filesize": 1024}
        ]
    }, ensure_ascii=False))
    sys.exit(0)

out = args[args.index("--output") + 1]
dest = out.replace("%(ext)s", "mp4")
os.makedirs(os.path.dirname(dest), exist_ok=True)
shutil.copyfile(MEDIA, dest)
print("MC_PROGRESS|512|1024|NA|NA", flush=True)
print("MC_PROGRESS|1024|1024|NA|NA", flush=True)
'''


def wait_eval(page, expression: str, timeout: float = 30_000, interval: float = 0.2) -> None:
    deadline = time.time() + timeout / 1000.0
    last_error = None
    while time.time() < deadline:
        try:
            if page.evaluate(expression):
                return
        except Exception as exc:  # page may be navigating
            last_error = exc
        page.wait_for_timeout(int(interval * 1000))
    raise TimeoutError(f"condition not met: {expression} ({last_error})")


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.TemporaryDirectory(prefix="mashcut_catalog_ui_")
    root = Path(tmp.name)
    data = root / "data"
    fake = root / "fake_ytdlp.py"
    media = ROOT / "demo" / "clips" / "demo_coffee_morning.mp4"
    fake.write_text(FAKE_YTDLP.replace("__MEDIA__", str(media)), encoding="utf-8")
    ctx = create_context(ROOT, str(data), workers=2)
    ctx.env.ytdlp = [sys.executable, str(fake)]
    ctx.env.ytdlp_exe = sys.executable
    ctx.env.ytdlp_version = "fake-2026.12.25"
    server = make_server(ctx, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()

    console_errors: list[str] = []
    page_errors: list[str] = []
    failed_requests: list[str] = []
    render_requests: list[dict] = []
    report: dict = {}

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=True)
            context = browser.new_context(
                viewport={"width": 1440, "height": 1080},
                device_scale_factor=1,
                color_scheme="dark",
                locale="zh-CN",
            )
            page = context.new_page()
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda exc: page_errors.append(str(exc)))
            page.on("requestfailed", lambda req: failed_requests.append(f"{req.method} {req.url} :: {req.failure}"))

            def capture_render(request) -> None:
                if request.method == "POST" and request.url.endswith("/api/render"):
                    try:
                        render_requests.append(json.loads(request.post_data or "{}"))
                    except ValueError:
                        pass

            page.on("request", capture_render)
            page.goto(url, wait_until="networkidle")
            page.wait_for_selector("#loadingScreen.hide", state="attached", timeout=15000)
            page.wait_for_timeout(350)

            page.fill("#bindHandle", "demo_shop")
            page.click("#bindForm button[type=submit]")
            wait_eval(page, "document.querySelector('#accountText').textContent.includes('@demo_shop')", 15_000)
            page.locator("#rightsCheck").check(force=True)

            page.fill("#urlInput", "https://www.tiktok.com/@demo_shop")
            page.click("#urlSubmitBtn")
            page.wait_for_selector("#discoveryPanel:not([hidden])", timeout=20_000)
            wait_eval(page, "document.querySelectorAll('#discoveryPanel .discovery-card').length === 50", 20_000)
            report["read_count"] = page.locator("#discoveryPanel .discovery-card").count()
            report["first_video_id"] = page.locator("#discoveryPanel .discovery-id").first.inner_text()
            report["last_video_id"] = page.locator("#discoveryPanel .discovery-id").last.inner_text()
            report["read_heading"] = page.locator(".discovery-heading h3").inner_text()
            page.locator("#discoveryPanel").scroll_into_view_if_needed()
            page.wait_for_timeout(500)
            page.screenshot(path=str(SHOTS / "11-video-picker-50.png"))

            page.locator("#discoveryPanel .discovery-card").nth(0).click()
            page.locator("#discoveryPanel .discovery-card").nth(1).click()
            page.locator("#discoveryPanel .discovery-card").nth(49).click()
            wait_eval(page, "document.querySelector('.discovery-selected b').textContent === '3'", 5_000)

            page.click('[data-action="new-discovery-category"]')
            page.wait_for_selector("#categoryDialog[open]", timeout=5000)
            page.fill("#categoryNameInput", "通勤单鞋")
            page.locator("#categoryColorPicker .category-color-swatch").nth(1).click()
            page.click("#categorySubmitBtn")
            wait_eval(page, "!document.querySelector('#categoryDialog').open", 8000)
            wait_eval(page, "Boolean(document.querySelector('#discoveryCategory').dataset.value)", 5000)
            page.click("#discoveryCategory")
            page.wait_for_selector("#categorySelectMenu:not([hidden])", timeout=3000)
            report["discovery_menu_options"] = page.locator('#categorySelectMenu [role="option"]').all_inner_texts()
            report["native_select_count"] = page.locator("select").count()
            assert report["native_select_count"] == 0, "category pickers must not use native <select>"
            page.keyboard.press("Escape")
            wait_eval(page, "document.querySelector('#categorySelectMenu').hidden", 3000)
            page.wait_for_timeout(350)
            page.locator("#discoveryPanel").scroll_into_view_if_needed()
            page.screenshot(path=str(SHOTS / "12-video-picker-selected.png"))

            page.click("#discoverySaveBtn")
            wait_eval(page, "document.querySelectorAll('#sourceGridStudio .source-card.status-ready').length === 3", 90_000)
            wait_eval(page, "document.querySelectorAll('#discoveryPanel .discovery-card.in-library').length === 3", 15_000)
            report["saved_ready_count"] = page.locator("#sourceGridStudio .source-card.status-ready").count()
            report["discovery_saved_badges"] = page.locator("#discoveryPanel .discovery-status.ready").count()
            page.wait_for_timeout(4200)
            page.locator("#discoveryPanel").scroll_into_view_if_needed()
            page.screenshot(path=str(SHOTS / "13-video-picker-saved.png"))

            page.click('.sidebar .nav-item[data-nav="library"]')
            page.wait_for_selector("#view-library:not([hidden])", timeout=5000)
            page.wait_for_timeout(350)
            page.click('#view-library .page-actions [data-action="open-category-dialog"]')
            page.wait_for_selector("#categoryDialog[open]", timeout=5000)
            page.fill("#categoryNameInput", "运动鞋")
            page.locator("#categoryColorPicker .category-color-swatch").nth(2).click()
            page.wait_for_timeout(250)
            page.screenshot(path=str(SHOTS / "18-category-dialog.png"))
            page.click("#categorySubmitBtn")
            wait_eval(page, "document.querySelectorAll('#categoryManageList .category-manage-row').length === 2", 8000)
            page.click("#categoryDialog [data-close-dialog]")
            page.wait_for_timeout(250)

            # Move one of the three ready sources to the second category.
            first_select = page.locator("#sourceGridLibrary [data-source-category]").first
            first_select.click()
            page.wait_for_selector("#categorySelectMenu:not([hidden])", timeout=3000)
            page.locator('#categorySelectMenu [role="option"]', has_text="运动鞋").click()
            wait_eval(
                page,
                "Array.from(document.querySelectorAll('#libraryCategoryBar .category-chip')).some(el => el.textContent.includes('通勤单鞋') && el.textContent.includes('2'))",
                15_000,
            )
            report["library_category_chips"] = page.locator("#libraryCategoryBar .category-chip").all_inner_texts()
            page.locator('#libraryCategoryBar .category-chip', has_text="通勤单鞋").click()
            wait_eval(page, "document.querySelectorAll('#sourceGridLibrary .source-card').length === 2", 5000)
            page.wait_for_timeout(4200)
            page.screenshot(path=str(SHOTS / "14-style-category-library.png"), full_page=True)
            report["filtered_library_count"] = page.locator("#sourceGridLibrary .source-card").count()

            # Rename through the management dialog; counts and selects update live.
            page.click('#view-library .page-actions [data-action="open-category-dialog"]')
            page.wait_for_selector("#categoryDialog[open]", timeout=5000)
            page.locator("#categoryManageList .category-manage-row", has_text="运动鞋").locator('[data-action="edit-category"]').click()
            wait_eval(page, "document.querySelector('#categoryNameInput').value === '运动鞋'", 5000)
            page.fill("#categoryNameInput", "户外运动")
            page.click("#categorySubmitBtn")
            wait_eval(
                page,
                "Array.from(document.querySelectorAll('#categoryManageList .category-manage-row')).some(el => el.textContent.includes('户外运动'))",
                8000,
            )
            page.wait_for_timeout(250)
            page.screenshot(path=str(SHOTS / "19-category-dialog-edit.png"))
            page.click("#categoryDialog [data-close-dialog]")
            wait_eval(page, "Array.from(document.querySelectorAll('#libraryCategoryBar .category-chip')).some(el => el.textContent.includes('户外运动'))", 8000)
            report["renamed_category_chip"] = page.locator("#libraryCategoryBar .category-chip", has_text="户外运动").inner_text()

            page.click('.sidebar .nav-item[data-nav="studio"]')
            page.wait_for_selector("#view-studio:not([hidden])", timeout=5000)
            page.wait_for_timeout(250)
            page.locator("#styleSection").scroll_into_view_if_needed()
            page.wait_for_timeout(350)
            page.locator('#materialCategoryChips .category-chip', has_text="通勤单鞋").click()
            wait_eval(page, "Boolean(document.querySelector('#materialCategoryChips .category-chip.selected')?.textContent.includes('通勤单鞋'))", 5000)
            report["material_selected_chips"] = page.locator("#materialCategoryChips .category-chip.selected").all_inner_texts()
            report["material_category_chips"] = page.locator("#materialCategoryChips .category-chip").all_inner_texts()
            page.click('#targetChips [data-target="10"]')
            page.click("#countMinus")
            wait_eval(page, "document.querySelector('#renderBtnLabel').textContent.includes('1 条成片')", 5000)
            page.wait_for_timeout(350)
            page.screenshot(path=str(SHOTS / "15-style-category-generate.png"))

            page.click("#renderBtn")
            wait_eval(page, "document.querySelectorAll('#studioOutputs .variant-card.status-done').length >= 1", 180_000)
            report["render_request"] = render_requests[-1] if render_requests else None
            report["rendered_count"] = page.locator("#studioOutputs .variant-card.status-done").count()
            page.wait_for_timeout(1200)
            page.click("#studioOutputs .variant-card.status-done .variant-play")
            page.wait_for_selector("#previewDialog[open]", timeout=5000)
            wait_eval(page, "document.querySelectorAll('#previewDetails .timeline-source').length > 0", 15_000)
            report["timeline_sources"] = page.locator("#previewDetails .timeline-source").all_inner_texts()
            report["timeline_items"] = page.locator("#previewDetails .timeline-shot").count()
            page.wait_for_timeout(400)
            page.click("#previewDialog [data-close-dialog]")
            page.wait_for_timeout(250)

            # Deleting a category detaches its sources instead of deleting files.
            page.click('.sidebar .nav-item[data-nav="library"]')
            page.wait_for_selector("#view-library:not([hidden])", timeout=5000)
            page.click('#view-library .page-actions [data-action="open-category-dialog"]')
            page.wait_for_selector("#categoryDialog[open]", timeout=5000)
            page.once("dialog", lambda dialog: dialog.accept())
            page.locator("#categoryManageList .category-manage-row", has_text="户外运动").locator('[data-action="delete-category"]').click()
            wait_eval(page, "document.querySelectorAll('#categoryManageList .category-manage-row').length === 1", 10_000)
            page.click("#categoryDialog [data-close-dialog]")
            wait_eval(page, "Array.from(document.querySelectorAll('#libraryCategoryBar .category-chip')).some(el => el.textContent.includes('未分类'))", 8000)
            report["library_chips_after_category_delete"] = page.locator("#libraryCategoryBar .category-chip").all_inner_texts()

            # Mobile sanity: the 50-card picker and category chips must not overflow.
            page.set_viewport_size({"width": 390, "height": 844})
            page.click('.sidebar .nav-item[data-nav="studio"]')
            page.wait_for_timeout(300)
            page.locator("#discoveryPanel").scroll_into_view_if_needed()
            page.wait_for_timeout(300)
            report["mobile_overflow_discovery"] = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            page.screenshot(path=str(SHOTS / "16-mobile-video-picker.png"))
            page.locator("#styleSection").scroll_into_view_if_needed()
            page.wait_for_timeout(250)
            report["mobile_overflow_categories"] = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            page.screenshot(path=str(SHOTS / "17-mobile-style-categories.png"))

            browser.close()
    finally:
        for job in ctx.db.query("SELECT id FROM jobs WHERE status IN ('queued','running')"):
            ctx.jobs.cancel(job["id"])
        time.sleep(0.5)
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        ctx.jobs.shutdown()
        tmp.cleanup()

    report["console_errors"] = console_errors
    report["page_errors"] = page_errors
    expected_media_aborts = [
        item for item in failed_requests
        if item.endswith("net::ERR_ABORTED") and "/api/variants/" in item and "/video?" in item
    ]
    unexpected_failures = [item for item in failed_requests if item not in expected_media_aborts]
    report["failed_requests"] = unexpected_failures
    report["expected_media_aborts"] = expected_media_aborts
    (ROOT / "docs" / "catalog-ui-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not (console_errors or page_errors or unexpected_failures) else 1


if __name__ == "__main__":
    raise SystemExit(main())
