"""Real-Chrome smoke test for quick card selection and batch category changes."""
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


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.TemporaryDirectory(prefix="mashcut_library_batch_ui_")
    ctx = create_context(ROOT, str(Path(tmp.name) / "data"), workers=1)
    server = make_server(ctx, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()

    console_errors: list[str] = []
    page_errors: list[str] = []
    failed_requests: list[str] = []
    batch_requests: list[dict] = []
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

            def capture_batch(request) -> None:
                if request.method == "PUT" and request.url.endswith("/api/sources/category"):
                    try:
                        batch_requests.append(json.loads(request.post_data or "{}"))
                    except ValueError:
                        pass

            page.on("request", capture_batch)
            page.goto(url, wait_until="networkidle")
            page.wait_for_selector("#loadingScreen.hide", state="attached", timeout=15000)
            page.wait_for_timeout(350)

            page.fill("#bindHandle", "batch_demo")
            page.click("#bindForm button[type=submit]")
            wait_eval(page, "document.querySelector('#accountText').textContent.includes('@batch_demo')", 15_000)
            page.locator('#sourceEmptyStudio [data-action="load-demo"]').click()
            wait_eval(page, "document.querySelectorAll('#sourceGridStudio .source-card.status-ready').length === 4", 30_000)
            page.wait_for_timeout(400)

            page.click('.sidebar .nav-item[data-nav="library"]')
            page.wait_for_selector("#view-library:not([hidden])", timeout=5000)
            wait_eval(page, "document.querySelectorAll('#sourceGridLibrary .source-card').length === 4", 5000)
            report["initial_card_count"] = page.locator("#sourceGridLibrary .source-card").count()
            report["mode_button_initial"] = page.locator("#librarySelectModeBtn").inner_text()

            # Enter selection mode: every library card gets a checkbox, the batch bar appears.
            page.click("#librarySelectModeBtn")
            page.wait_for_selector("#libraryBatchBar:not([hidden])", timeout=3000)
            wait_eval(page, "document.querySelectorAll('#sourceGridLibrary .source-select-toggle').length === 4", 3000)
            report["mode_button_active"] = page.locator("#librarySelectModeBtn").inner_text()
            report["checkbox_count"] = page.locator("#sourceGridLibrary .source-select-toggle").count()
            report["apply_disabled_with_empty_selection"] = page.locator("#libraryBatchApplyBtn").is_disabled()

            # Clicking the card body toggles it; a second card can be added without extra steps.
            page.locator("#sourceGridLibrary .source-card").nth(0).locator(".source-title").click()
            wait_eval(page, "document.querySelector('#libraryBatchCount').textContent === '1'", 3000)
            page.locator("#sourceGridLibrary .source-card").nth(1).locator(".source-thumb").click()
            wait_eval(page, "document.querySelector('#libraryBatchCount').textContent === '2'", 3000)
            report["selected_after_card_clicks"] = page.locator("#sourceGridLibrary .source-card.selected").count()
            report["first_checkbox_checked"] = page.locator("#sourceGridLibrary .source-select-toggle").nth(0).get_attribute("aria-checked")
            report["second_checkbox_checked"] = page.locator("#sourceGridLibrary .source-select-toggle").nth(1).get_attribute("aria-checked")

            # Select-all current results, then clear; then pick two cards through their checkboxes.
            page.click('[data-action="library-select-all-visible"]')
            wait_eval(page, "document.querySelector('#libraryBatchCount').textContent === '4'", 3000)
            report["select_all_count"] = page.locator("#libraryBatchCount").inner_text()
            report["select_all_label"] = page.locator('[data-action="library-select-all-visible"]').inner_text()
            page.click('[data-action="library-clear-selection"]')
            wait_eval(page, "document.querySelector('#libraryBatchCount').textContent === '0'", 3000)
            page.locator("#sourceGridLibrary .source-select-toggle").nth(0).click()
            page.locator("#sourceGridLibrary .source-select-toggle").nth(1).click()
            wait_eval(page, "document.querySelector('#libraryBatchCount').textContent === '2'", 3000)
            report["apply_disabled_without_target"] = page.locator("#libraryBatchApplyBtn").is_disabled()

            # Create a category right from the batch bar; it becomes the selected target automatically.
            page.click('[data-action="new-library-batch-category"]')
            page.wait_for_selector("#categoryDialog[open]", timeout=5000)
            page.fill("#categoryNameInput", "通勤单鞋")
            page.locator("#categoryColorPicker .category-color-swatch").nth(1).click()
            page.click("#categorySubmitBtn")
            wait_eval(page, "!document.querySelector('#categoryDialog').open", 8000)
            wait_eval(page, "Boolean(document.querySelector('#libraryBatchCategory')?.dataset.value)", 5000)
            report["auto_target_after_create"] = page.locator("#libraryBatchCategory .mc-select-text").inner_text()
            report["native_select_count"] = page.locator("select").count()
            assert report["native_select_count"] == 0, "category pickers must not use native <select>"
            report["apply_enabled_after_target"] = not page.locator("#libraryBatchApplyBtn").is_disabled()
            page.wait_for_timeout(4200)
            page.screenshot(path=str(SHOTS / "22-library-batch-select.png"))

            # Apply: the selection mode exits and the two cards show the new category.
            page.click("#libraryBatchApplyBtn")
            wait_eval(page, "document.querySelector('#libraryBatchBar').hidden === true", 10_000)
            wait_eval(
                page,
                "Array.from(document.querySelectorAll('#sourceGridLibrary [data-source-category]')).filter(el => el.querySelector('.mc-select-text')?.textContent === '通勤单鞋').length === 2",
                10_000,
            )
            wait_eval(
                page,
                "Array.from(document.querySelectorAll('#libraryCategoryBar .category-chip')).some(el => el.textContent.includes('通勤单鞋') && el.textContent.includes('2'))",
                10_000,
            )
            report["batch_requests"] = batch_requests
            report["category_chips_after_apply"] = page.locator("#libraryCategoryBar .category-chip").all_inner_texts()
            report["selected_mode_exited"] = page.locator("#libraryBatchBar").is_hidden()
            report["checkbox_count_after_apply"] = page.locator("#sourceGridLibrary .source-select-toggle").count()
            report["toast_after_apply"] = page.locator("#toastStack .toast").last.inner_text()
            report["db_categories_after_apply"] = [
                {"title": row["title"], "category": row["name"]}
                for row in ctx.db.query(
                    "SELECT s.title, c.name FROM sources s LEFT JOIN categories c ON c.id = s.category_id ORDER BY s.rowid"
                )
            ]
            page.wait_for_timeout(350)
            page.screenshot(path=str(SHOTS / "23-library-batch-applied.png"))

            # Filter to the category, select all visible cards and move them back to 未分类 in one request.
            page.locator("#libraryCategoryBar .category-chip", has_text="通勤单鞋").click()
            wait_eval(page, "document.querySelectorAll('#sourceGridLibrary .source-card').length === 2", 5000)
            page.click("#librarySelectModeBtn")
            page.wait_for_selector("#libraryBatchBar:not([hidden])", timeout=3000)
            page.click('[data-action="library-select-all-visible"]')
            wait_eval(page, "document.querySelector('#libraryBatchCount').textContent === '2'", 3000)
            page.click("#libraryBatchCategory")
            page.wait_for_selector("#categorySelectMenu:not([hidden])", timeout=3000)
            page.locator('#categorySelectMenu [role="option"][data-value="__uncategorized__"]').click()
            wait_eval(page, "!document.querySelector('#libraryBatchApplyBtn').disabled", 3000)
            page.click("#libraryBatchApplyBtn")
            wait_eval(page, "document.querySelector('#libraryBatchBar').hidden === true", 10_000)
            wait_eval(page, "document.querySelectorAll('#sourceGridLibrary .source-card').length === 0", 10_000)
            report["empty_filter_after_uncategorize"] = page.locator("#sourceEmptyLibrary").inner_text().splitlines()[0].strip()
            report["batch_request_count"] = len(batch_requests)
            report["second_batch_request"] = batch_requests[-1] if batch_requests else None

            # Back to all: four cards, none categorized. Enter/exit selection mode clears the checked state.
            page.locator("#libraryCategoryBar .category-chip", has_text="全部").click()
            wait_eval(page, "document.querySelectorAll('#sourceGridLibrary .source-card').length === 4", 5000)
            page.click("#librarySelectModeBtn")
            page.wait_for_selector("#libraryBatchBar:not([hidden])", timeout=3000)
            page.locator("#sourceGridLibrary .source-select-toggle").nth(0).click()
            wait_eval(page, "document.querySelector('#libraryBatchCount').textContent === '1'", 3000)
            page.click("#librarySelectModeBtn")
            wait_eval(page, "document.querySelector('#libraryBatchBar').hidden === true", 3000)
            report["selection_cleared_on_exit"] = page.locator("#sourceGridLibrary .source-card.selected").count() == 0
            report["mode_button_after_exit"] = page.locator("#librarySelectModeBtn").inner_text()

            # Mobile sanity: the batch bar and selectable cards must not overflow the viewport.
            page.set_viewport_size({"width": 390, "height": 844})
            page.click("#librarySelectModeBtn")
            page.wait_for_selector("#libraryBatchBar:not([hidden])", timeout=3000)
            page.locator("#sourceGridLibrary .source-title").first.click()
            wait_eval(page, "document.querySelector('#libraryBatchCount').textContent === '1'", 3000)
            page.wait_for_timeout(4200)
            page.locator("#libraryBatchBar").scroll_into_view_if_needed()
            page.wait_for_timeout(350)
            report["mobile_overflow_library_batch"] = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            page.screenshot(path=str(SHOTS / "24-library-batch-mobile.png"))
            page.click("#librarySelectModeBtn")
            wait_eval(page, "document.querySelector('#libraryBatchBar').hidden === true", 3000)

            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        ctx.jobs.shutdown()
        tmp.cleanup()

    report["console_errors"] = console_errors
    report["page_errors"] = page_errors
    report["failed_requests"] = failed_requests
    (ROOT / "docs" / "library-batch-ui-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not (console_errors or page_errors or failed_requests) else 1


if __name__ == "__main__":
    raise SystemExit(main())
