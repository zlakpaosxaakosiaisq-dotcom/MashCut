"""Real-Chrome smoke test for playing ready materials from the source library."""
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


def wait_eval(page, expression: str, timeout: float = 30_000, interval: float = 0.15) -> None:
    deadline = time.time() + timeout / 1000.0
    last_error = None
    while time.time() < deadline:
        try:
            if page.evaluate(expression):
                return
        except Exception as exc:  # page may be mid-refresh
            last_error = exc
        page.wait_for_timeout(int(interval * 1000))
    raise TimeoutError(f"condition not met: {expression} ({last_error})")


def video_state(page) -> dict:
    return page.evaluate(
        """(() => {
          const v = document.querySelector('#sourcePreviewVideo');
          return {
            title: document.querySelector('#sourcePreviewTitle').textContent,
            src: v.getAttribute('src'),
            paused: v.paused,
            readyState: v.readyState,
            currentTime: v.currentTime,
            duration: Number.isFinite(v.duration) ? v.duration : null,
            width: v.videoWidth,
            height: v.videoHeight,
            error: v.error ? v.error.code : null,
          };
        })()"""
    )


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.TemporaryDirectory(prefix="mashcut_source_playback_ui_")
    ctx = create_context(ROOT, str(Path(tmp.name) / "data"), workers=1)
    server = make_server(ctx, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()

    console_errors: list[str] = []
    page_errors: list[str] = []
    failed_requests: list[str] = []
    video_responses: list[dict] = []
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
            page.on(
                "requestfailed",
                lambda req: failed_requests.append(f"{req.method} {req.url} :: {req.failure}"),
            )

            def capture_video_response(response) -> None:
                if "/api/sources/" in response.url and "/video" in response.url:
                    video_responses.append(
                        {
                            "status": response.status,
                            "url": response.url.split("?")[0],
                            "content_type": response.headers.get("content-type", ""),
                            "content_range": response.headers.get("content-range", ""),
                        }
                    )

            page.on("response", capture_video_response)
            page.goto(url, wait_until="networkidle")
            page.wait_for_selector("#loadingScreen.hide", state="attached", timeout=15000)
            page.wait_for_timeout(350)

            page.fill("#bindHandle", "playback_demo")
            page.click("#bindForm button[type=submit]")
            wait_eval(page, "document.querySelector('#accountText').textContent.includes('@playback_demo')", 15_000)
            page.locator('#sourceEmptyStudio [data-action="load-demo"]').click()
            wait_eval(page, "document.querySelectorAll('#sourceGridStudio .source-card.status-ready').length === 4", 30_000)
            page.wait_for_timeout(400)

            page.click('.sidebar .nav-item[data-nav="library"]')
            page.wait_for_selector("#view-library:not([hidden])", timeout=5000)
            wait_eval(page, "document.querySelectorAll('#sourceGridLibrary .source-card').length === 4", 5000)
            report["library_cards"] = page.locator("#sourceGridLibrary .source-card").count()
            report["library_play_buttons"] = page.locator("#sourceGridLibrary .source-play").count()
            report["play_button_labels"] = page.locator("#sourceGridLibrary .source-play").evaluate_all(
                "els => els.map(el => el.getAttribute('aria-label'))"
            )
            first_title = page.locator("#sourceGridLibrary .source-title").nth(0).inner_text()
            second_title = page.locator("#sourceGridLibrary .source-title").nth(1).inner_text()
            page.wait_for_timeout(4300)  # let transient account/demo toasts fade
            page.screenshot(path=str(SHOTS / "26-source-library-playable.png"))

            # A click on the play button opens the dialog and starts playback immediately.
            page.locator("#sourceGridLibrary .source-play").nth(0).click()
            page.wait_for_selector("#sourcePreviewDialog[open]", timeout=5000)
            wait_eval(
                page,
                "(() => { const v = document.querySelector('#sourcePreviewVideo'); return v.readyState >= 2 && v.videoWidth > 0; })()",
                20_000,
            )
            wait_eval(
                page,
                "(() => { const v = document.querySelector('#sourcePreviewVideo'); return !v.paused && v.currentTime > 0.25; })()",
                10_000,
            )
            report["first_open_title"] = page.locator("#sourcePreviewTitle").inner_text()
            report["first_open_matches_card"] = report["first_open_title"] == first_title
            report["first_playback"] = video_state(page)
            report["details_chips"] = page.locator("#sourcePreviewDetails .preview-meta span").all_inner_texts()
            report["details_stats"] = page.locator("#sourcePreviewDetails .preview-stat").all_inner_texts()
            report["details_facts"] = page.locator("#sourcePreviewDetails .source-preview-facts > div").all_inner_texts()
            report["details_note"] = page.locator("#sourcePreviewDetails .manifest-note").inner_text()
            report["body_dialog_open"] = page.evaluate("document.body.classList.contains('dialog-open')")
            page.wait_for_timeout(800)
            report["first_playback_later"] = video_state(page)
            page.screenshot(path=str(SHOTS / "27-source-playback.png"))

            # Closing the dialog stops and releases the video.
            page.click("#sourcePreviewDialog [data-close-dialog]")
            page.wait_for_selector("#sourcePreviewDialog[open]", state="detached", timeout=5000)
            wait_eval(page, "document.querySelector('#sourcePreviewVideo').paused === true", 3000)
            report["closed_video"] = video_state(page)
            report["closed_body_unlocked"] = not page.evaluate("document.body.classList.contains('dialog-open')")

            # Clicking the thumbnail (not only the round button) also opens playback.
            page.locator("#sourceGridLibrary .source-card .source-thumb img").nth(1).click(position={"x": 28, "y": 78})
            page.wait_for_selector("#sourcePreviewDialog[open]", timeout=5000)
            wait_eval(
                page,
                "(() => { const v = document.querySelector('#sourcePreviewVideo'); return v.readyState >= 2 && !v.paused && v.currentTime > 0.15; })()",
                20_000,
            )
            report["thumbnail_open_title"] = page.locator("#sourcePreviewTitle").inner_text()
            report["thumbnail_open_matches_second_card"] = report["thumbnail_open_title"] == second_title
            report["thumbnail_playback"] = video_state(page)
            page.keyboard.press("Escape")
            page.wait_for_selector("#sourcePreviewDialog[open]", state="detached", timeout=5000)
            wait_eval(page, "document.querySelector('#sourcePreviewVideo').paused === true", 3000)
            report["escape_closed_video"] = video_state(page)

            # Batch selection keeps card clicks for selecting and hides playback affordances.
            page.click("#librarySelectModeBtn")
            page.wait_for_selector("#libraryBatchBar:not([hidden])", timeout=3000)
            wait_eval(
                page,
                "Array.from(document.querySelectorAll('#sourceGridLibrary .source-play')).every(el => el.offsetParent === null)",
                3000,
            )
            report["batch_mode_visible_play_buttons"] = page.locator("#sourceGridLibrary .source-play:visible").count()
            report["batch_mode_thumbnail_play_actions"] = page.locator(
                "#sourceGridLibrary .source-thumb img[data-action='play-source']"
            ).count()
            page.locator("#sourceGridLibrary .source-thumb").nth(1).click()
            wait_eval(page, "document.querySelector('#libraryBatchCount').textContent === '1'", 3000)
            report["batch_mode_card_still_selects"] = page.locator("#sourceGridLibrary .source-card.selected").count() == 1
            page.click("#librarySelectModeBtn")
            wait_eval(page, "document.querySelector('#libraryBatchBar').hidden === true", 3000)
            report["play_buttons_restored_after_batch"] = page.locator("#sourceGridLibrary .source-play:visible").count()

            # Studio source cards share the same preview affordance.
            page.click('.sidebar .nav-item[data-nav="studio"]')
            page.wait_for_selector("#view-studio:not([hidden])", timeout=5000)
            wait_eval(page, "document.querySelectorAll('#sourceGridStudio .source-play').length === 4", 3000)
            report["studio_play_buttons"] = page.locator("#sourceGridStudio .source-play").count()
            page.locator("#sourceGridStudio .source-play").nth(0).click()
            page.wait_for_selector("#sourcePreviewDialog[open]", timeout=5000)
            wait_eval(
                page,
                "(() => { const v = document.querySelector('#sourcePreviewVideo'); return v.readyState >= 2 && !v.paused && v.currentTime > 0.15; })()",
                20_000,
            )
            report["studio_playback"] = video_state(page)
            page.click("#sourcePreviewDialog [data-close-dialog]")
            page.wait_for_selector("#sourcePreviewDialog[open]", state="detached", timeout=5000)

            # Mobile: the dialog fits the viewport and plays without horizontal overflow.
            page.set_viewport_size({"width": 390, "height": 844})
            page.click('.sidebar .nav-item[data-nav="library"]')
            page.wait_for_selector("#view-library:not([hidden])", timeout=5000)
            wait_eval(page, "document.querySelectorAll('#sourceGridLibrary .source-play').length === 4", 3000)
            page.locator("#sourceGridLibrary .source-play").nth(0).click()
            page.wait_for_selector("#sourcePreviewDialog[open]", timeout=5000)
            wait_eval(
                page,
                "(() => { const v = document.querySelector('#sourcePreviewVideo'); return v.readyState >= 2 && !v.paused && v.currentTime > 0.15; })()",
                20_000,
            )
            report["mobile_playback"] = video_state(page)
            report["mobile_overflow_with_dialog"] = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            report["mobile_dialog_bounds"] = page.evaluate(
                """(() => {
                  const d = document.querySelector('#sourcePreviewDialog');
                  const r = d.getBoundingClientRect();
                  return {left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height,
                          viewportWidth: window.innerWidth, viewportHeight: window.innerHeight};
                })()"""
            )
            page.wait_for_timeout(600)
            page.screenshot(path=str(SHOTS / "28-source-playback-mobile.png"))
            page.click("#sourcePreviewDialog [data-close-dialog]")
            page.wait_for_selector("#sourcePreviewDialog[open]", state="detached", timeout=5000)
            wait_eval(page, "document.querySelector('#sourcePreviewVideo').paused === true", 3000)

            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        ctx.jobs.shutdown()
        tmp.cleanup()

    report["video_responses"] = video_responses
    report["range_206_seen"] = any(item["status"] == 206 for item in video_responses)
    report["console_errors"] = console_errors
    report["page_errors"] = page_errors
    report["failed_requests"] = failed_requests
    (ROOT / "docs" / "source-playback-ui-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not (console_errors or page_errors or failed_requests) else 1


if __name__ == "__main__":
    raise SystemExit(main())
