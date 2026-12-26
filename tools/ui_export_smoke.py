"""Exercise the real output naming / export UI in Chrome and capture evidence.

Run with:  python tools/ui_export_smoke.py
"""
from __future__ import annotations

import json
import re
import shutil
import sys
import threading
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import exporter, library, service  # noqa: E402
from app.server import make_server  # noqa: E402
from app.service import create_context  # noqa: E402

SHOTS = ROOT / "docs" / "screenshots"
REPORT = ROOT / "docs" / "export-ui-report.json"
DATA = ROOT / "demo" / "ui_export_data"
EXPORT_ROOT = ROOT / "_scratch" / "ui_export_out"
NAME_RE = re.compile(r"^demo_creator_\d{8}_\d{6}\.mp4$")


def wait_eval(page, expression: str, timeout: float = 30_000, interval: float = 0.2) -> None:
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


def clear_toasts(page) -> None:
    page.evaluate("document.querySelector('#toastStack').innerHTML = ''")


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    for target in (DATA, EXPORT_ROOT):
        if target.exists():
            shutil.rmtree(target)
    DATA.mkdir(parents=True, exist_ok=True)
    EXPORT_ROOT.mkdir(parents=True, exist_ok=True)

    ctx = create_context(ROOT, str(DATA), workers=2)
    account = service.add_account(ctx, "demo_creator")
    category = service.create_category(ctx, "FB601")
    loaded = library.import_demo(ctx, account_id=account["id"])
    state = service.build_state(ctx)
    source_ids = [source["id"] for source in state["sources"] if source["status"] == "ready"]
    service.set_sources_category(ctx, source_ids, category["id"])
    created = service.create_batch(
        ctx,
        {
            "preset": "story",
            "target_duration": 10,
            "count": 3,
            "title": "",
            "audio_mode": "library",
            "category_ids": [category["id"]],
        },
    )
    batch_id = created["batch_id"]
    deadline = time.time() + 300
    while time.time() < deadline:
        state = service.build_state(ctx)
        batch = next(item for item in state["batches"] if item["id"] == batch_id)
        if batch["status"] != "running":
            break
        time.sleep(0.5)
    if batch["status"] != "done":
        raise RuntimeError(f"render batch did not finish: {batch['status']}")
    print(f"rendered {batch['counts']['done']} demo videos in {time.time() - (deadline - 300):.1f}s")

    server = make_server(ctx, "127.0.0.1", 0)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()

    report: dict = {"url": url, "batch_id": batch_id, "export_root": str(EXPORT_ROOT)}
    console_errors: list[str] = []
    page_errors: list[str] = []
    failed_requests: list[str] = []
    screenshots: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=True)
            context = browser.new_context(
                viewport={"width": 1280, "height": 1292},
                device_scale_factor=1,
                color_scheme="dark",
                locale="zh-CN",
                accept_downloads=True,
            )
            page = context.new_page()
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda exc: page_errors.append(str(exc)))
            page.on("requestfailed", lambda req: failed_requests.append(f"{req.method} {req.url} :: {req.failure}"))

            def shot(name: str) -> None:
                path = SHOTS / name
                page.screenshot(path=str(path), full_page=False)
                screenshots.append(name)

            page.goto(url, wait_until="networkidle")
            page.wait_for_selector("#loadingScreen.hide", state="attached", timeout=15000)
            page.wait_for_timeout(400)
            page.click('.side-nav [data-nav="outputs"]')
            page.wait_for_selector('#view-outputs [data-action="export-batch"]', timeout=5000)
            page.wait_for_timeout(350)

            report["export_buttons"] = page.locator('#view-outputs [data-action="export-batch"]:visible').count()
            report["batch_meta"] = page.locator("#view-outputs .batch-meta").first.inner_text()
            report["export_dir_initially_empty"] = page.evaluate("!document.querySelector('#exportDialog').open")
            card = page.locator("#view-outputs .variant-card.status-done").first
            actions = card.locator(".variant-actions")
            report["hover_opacity_before"] = actions.evaluate("el => getComputedStyle(el).opacity")
            report["hover_pointer_events_before"] = actions.evaluate("el => getComputedStyle(el).pointerEvents")
            assert report["hover_opacity_before"] == "0", "card actions must be hidden before hover"
            shot("32-outputs-actions-hidden.png")

            card.hover()
            page.wait_for_timeout(350)
            report["hover_opacity_after"] = actions.evaluate("el => getComputedStyle(el).opacity")
            report["hover_pointer_events_after"] = actions.evaluate("el => getComputedStyle(el).pointerEvents")
            report["card_action_titles"] = card.locator(".variant-actions .btn").evaluate_all(
                "els => els.map(el => el.title)"
            )
            assert report["hover_opacity_after"] == "1", "card actions must appear on hover"
            assert report["card_action_titles"] == ["下载 MP4", "下载剪辑报告"]
            thumb_box = card.locator(".variant-thumb").bounding_box()
            actions_box = actions.bounding_box()
            duration_box = card.locator(".variant-duration").bounding_box()
            report["thumb_box"] = thumb_box
            report["actions_box"] = actions_box
            report["duration_box"] = duration_box
            report["actions_inside_thumb"] = bool(
                actions_box and thumb_box
                and actions_box["x"] >= thumb_box["x"]
                and actions_box["y"] >= thumb_box["y"]
                and actions_box["x"] + actions_box["width"] <= thumb_box["x"] + thumb_box["width"]
                and actions_box["y"] + actions_box["height"] <= thumb_box["y"] + thumb_box["height"]
            )
            report["actions_at_thumb_bottom_left"] = bool(
                actions_box and thumb_box
                and abs(actions_box["x"] - thumb_box["x"] - 10) <= 1
                and abs((thumb_box["y"] + thumb_box["height"]) - (actions_box["y"] + actions_box["height"]) - 10) <= 1
            )
            report["actions_bottom_aligned_with_duration"] = bool(
                actions_box and duration_box
                and abs((actions_box["y"] + actions_box["height"]) - (duration_box["y"] + duration_box["height"])) <= 1
            )
            report["actions_clear_of_duration"] = bool(
                actions_box and duration_box
                and actions_box["x"] + actions_box["width"] < duration_box["x"]
            )
            report["actions_in_body"] = card.locator(".variant-body .variant-actions").count()
            assert report["actions_inside_thumb"], "download actions must sit inside the thumbnail"
            assert report["actions_at_thumb_bottom_left"], "download actions must sit at the thumbnail's bottom-left"
            assert report["actions_bottom_aligned_with_duration"], "actions must align with the duration badge row"
            assert report["actions_clear_of_duration"], "actions must not overlap the duration badge"
            assert report["actions_in_body"] == 0, "done cards must not keep the old body actions row"
            shot("33-outputs-actions-hover.png")

            page.mouse.move(12, 300)
            page.wait_for_timeout(350)
            report["hover_opacity_after_leave"] = actions.evaluate("el => getComputedStyle(el).opacity")
            assert report["hover_opacity_after_leave"] == "0", "card actions must hide again after leaving"

            # First export: no directory yet -> naming dialog opens, then saves and exports.
            page.locator('#view-outputs [data-action="export-batch"]:visible').first.click()
            page.wait_for_selector("#exportDialog[open]", timeout=5000)
            page.wait_for_timeout(300)
            report["dialog_title_for_batch"] = page.locator("#exportDialogTitle").inner_text()
            report["dialog_rule"] = page.locator(".export-rule code").inner_text()
            report["dialog_chips"] = page.locator("#exportBatchInfo .export-chip").all_inner_texts()
            report["dialog_preview_before_path"] = page.locator("#exportPreview .export-preview-head code").inner_text()
            shot("34-export-dialog.png")
            page.fill("#exportDirInput", str(EXPORT_ROOT))
            page.wait_for_timeout(250)
            report["dialog_preview_after_path"] = page.locator("#exportPreview .export-preview-head code").inner_text()
            report["dialog_preview_files"] = page.locator("#exportPreview .export-file-name").all_inner_texts()
            assert report["dialog_preview_after_path"].startswith(str(EXPORT_ROOT))
            assert len(report["dialog_preview_files"]) == 3
            assert all(NAME_RE.match(name) for name in report["dialog_preview_files"])
            shot("35-export-dialog-filled.png")
            page.click("#exportSubmitBtn")
            wait_eval(page, "!document.querySelector('#exportDialog').open", timeout=10000)
            page.wait_for_selector(".toast.success", timeout=15000)
            report["first_export_toast"] = page.locator(".toast.success").last.inner_text()
            page.wait_for_timeout(500)
            shot("36-export-success.png")

            style_dir = EXPORT_ROOT / "FB601"
            exported = sorted(style_dir.iterdir())
            report["exported_files"] = [path.name for path in exported]
            report["exported_relative"] = [f"FB601/{path.name}" for path in exported]
            assert len(exported) == 3 and all(NAME_RE.match(path.name) for path in exported)
            internal = {
                path.name: path for path in (ctx.paths.outputs / batch_id).glob("*.mp4")
            }
            internal_hashes = {exporter.sha256_file(path) for path in internal.values()}
            exported_hashes = {exporter.sha256_file(path) for path in exported}
            report["export_bytes_equal_internal"] = internal_hashes == exported_hashes
            assert report["export_bytes_equal_internal"], "exported files must be byte-identical to the finished MP4s"

            # Second click: directory remembered -> direct export without a dialog.
            clear_toasts(page)
            page.locator('#view-outputs [data-action="export-batch"]:visible').first.click()
            page.wait_for_timeout(300)
            report["second_export_opened_dialog"] = page.evaluate("document.querySelector('#exportDialog').open")
            page.wait_for_selector(".toast.success", timeout=15000)
            report["second_export_toast"] = page.locator(".toast.success").last.inner_text()
            assert report["second_export_opened_dialog"] is False
            assert len(list(style_dir.iterdir())) == 3, "re-export must not pile up duplicate files"
            report["reExport_file_count"] = len(list(style_dir.iterdir()))

            # Card downloads keep the same names as the exported copies.
            clear_toasts(page)
            card.hover()
            page.wait_for_timeout(300)
            with page.expect_download(timeout=15000) as download_info:
                card.locator('[data-action="download-variant"]').click()
            download = download_info.value
            report["download_filename"] = download.suggested_filename
            report["download_matches_export"] = download.suggested_filename in report["exported_files"]
            download_path = download.path()
            report["download_bytes_equal_internal"] = (
                exporter.sha256_file(Path(download_path)) in internal_hashes
            )
            assert report["download_matches_export"] and report["download_bytes_equal_internal"]

            with page.expect_download(timeout=15000) as download_info:
                card.locator('[data-action="manifest-variant"]').click()
            report_download = download_info.value
            report["report_filename"] = report_download.suggested_filename
            report["report_matches_video_stem"] = (
                report_download.suggested_filename[:-len("-剪辑报告.json")]
                == report["download_filename"][:-4]
            )
            assert report["report_matches_video_stem"]
            report_download_path = Path(report_download.path())
            report["report_is_json"] = json.loads(report_download_path.read_text(encoding="utf-8"))["tool"] == "MashCut"
            assert report["report_is_json"]

            # Keyboard focus must reveal the hidden actions as well.
            page.mouse.move(12, 300)
            page.wait_for_timeout(250)
            page.evaluate(
                "document.querySelector('#view-outputs .variant-card.status-done .variant-actions [data-action=\"download-variant\"]').focus()"
            )
            page.wait_for_timeout(300)
            report["focus_opacity"] = page.evaluate(
                "getComputedStyle(document.querySelector('#view-outputs .variant-card.status-done .variant-actions')).opacity"
            )
            assert report["focus_opacity"] == "1", "focus-within must reveal card actions for keyboard users"
            page.evaluate("document.activeElement.blur()")

            # Settings shows the saved directory and can reopen the same dialog to change it.
            page.click("#accountBtn")
            page.wait_for_selector("#accountSwitcher:not([hidden])", timeout=5000)
            page.click("#switcherSettingsBtn")
            page.wait_for_selector("#settingsDialog[open]", timeout=5000)
            page.wait_for_timeout(300)
            report["settings_export_dir"] = page.locator("#settingsExportDir").inner_text()
            report["settings_export_buttons"] = page.locator(".path-actions .btn").all_inner_texts()
            assert report["settings_export_dir"] == str(EXPORT_ROOT.resolve())
            page.locator("#settingsChangeExport").scroll_into_view_if_needed()
            page.wait_for_timeout(250)
            shot("37-settings-export-directory.png")
            page.click("#settingsChangeExport")
            page.wait_for_selector("#exportDialog[open]", timeout=5000)
            page.wait_for_timeout(300)
            report["dialog_title_from_settings"] = page.locator("#exportDialogTitle").inner_text()
            report["dialog_submit_from_settings"] = page.locator("#exportSubmitBtn").inner_text()
            report["dialog_prefilled_from_settings"] = page.locator("#exportDirInput").input_value()
            shot("38-export-directory-settings-mode.png")
            assert report["dialog_title_from_settings"] == "设置导出目录"
            assert report["dialog_prefilled_from_settings"] == str(EXPORT_ROOT.resolve())
            page.keyboard.press("Escape")
            page.wait_for_timeout(350)
            assert page.evaluate("!document.querySelector('#exportDialog').open")

            report["desktop_overflow"] = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")

            # Mobile: no hover exists, so the two actions are visible by default.
            mobile = browser.new_context(
                viewport={"width": 390, "height": 844},
                device_scale_factor=1,
                is_mobile=True,
                has_touch=True,
                color_scheme="dark",
                locale="zh-CN",
            )
            mobile_page = mobile.new_page()
            mobile_page.on("console", lambda msg: console_errors.append(f"[mobile] {msg.text}") if msg.type == "error" else None)
            mobile_page.on("pageerror", lambda exc: page_errors.append(f"[mobile] {exc}"))
            mobile_page.goto(url, wait_until="networkidle")
            mobile_page.wait_for_selector("#loadingScreen.hide", state="attached", timeout=15000)
            mobile_page.wait_for_timeout(400)
            mobile_page.click('.side-nav [data-nav="outputs"]')
            mobile_page.wait_for_selector("#view-outputs .variant-card.status-done", timeout=5000)
            mobile_page.wait_for_timeout(400)
            report["mobile_opacity"] = mobile_page.evaluate(
                "getComputedStyle(document.querySelector('#view-outputs .variant-actions.hover-reveal')).opacity"
            )
            report["mobile_overflow"] = mobile_page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            assert report["mobile_opacity"] == "1", "touch layout should not hide the download actions"
            mobile_page.screenshot(path=str(SHOTS / "39-outputs-mobile.png"), full_page=False)
            screenshots.append("39-outputs-mobile.png")
            mobile.close()

            # The batch header keeps Delete next to Export and clears only the
            # internal cache; exported files and their bytes remain untouched.
            page.click('.side-nav [data-nav="outputs"]')
            page.wait_for_selector('#view-outputs [data-action="delete-batch"]', timeout=5000)
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(350)
            batch_actions = page.locator("#view-outputs .batch-head .batch-actions").first
            report["batch_action_order"] = batch_actions.locator(".btn").all_inner_texts()
            export_box = batch_actions.locator('[data-action="export-batch"]').bounding_box()
            delete_box = batch_actions.locator('[data-action="delete-batch"]').bounding_box()
            report["export_box"] = export_box
            report["delete_box"] = delete_box
            report["delete_is_next_to_export"] = bool(
                export_box and delete_box
                and abs((export_box["y"] + export_box["height"] / 2) - (delete_box["y"] + delete_box["height"] / 2)) <= 1
                and 0 <= delete_box["x"] - (export_box["x"] + export_box["width"]) <= 16
            )
            assert report["batch_action_order"] == ["再生成", "导出", "删除"]
            assert report["delete_is_next_to_export"], "Delete must sit directly beside Export on the same row"
            shot("40-outputs-batch-delete.png")

            clear_toasts(page)
            confirm_messages: list[str] = []

            def accept_delete(dialog) -> None:
                confirm_messages.append(dialog.message)
                dialog.accept()

            page.once("dialog", accept_delete)
            page.locator('#view-outputs [data-action="delete-batch"]').first.click()
            wait_eval(
                page,
                "!document.querySelector('#view-outputs [data-batch-id]') "
                "&& !document.querySelector('#view-outputs [data-action=\"delete-batch\"]')",
                timeout=10000,
            )
            page.wait_for_selector(".toast.info", timeout=10000)
            page.wait_for_timeout(450)
            report["delete_confirm_message"] = confirm_messages[0] if confirm_messages else ""
            report["delete_toast"] = page.locator(".toast.info").last.inner_text()
            report["outputs_after_delete"] = page.locator("#outputsEmptyLibrary").inner_text()
            report["nav_output_count_after_delete"] = page.locator("#navOutputCount").inner_text()
            report["batches_remaining_in_db"] = ctx.db.query_one("SELECT COUNT(*) AS n FROM batches")["n"]
            report["variants_remaining_in_db"] = ctx.db.query_one("SELECT COUNT(*) AS n FROM variants")["n"]
            report["export_records_remaining_in_db"] = ctx.db.query_one(
                "SELECT COUNT(*) AS n FROM variant_exports"
            )["n"]
            report["internal_batch_dir_removed"] = not (ctx.paths.outputs / batch_id).exists()
            report["exported_files_survive_batch_delete"] = all(
                path.is_file() and exporter.sha256_file(path) in internal_hashes
                for path in exported
            )
            assert "成片缓存" in report["delete_confirm_message"]
            assert "已导出到磁盘的文件和素材库不受影响" in report["delete_confirm_message"]
            assert "已删除批次" in report["delete_toast"]
            assert "还没有成片" in report["outputs_after_delete"]
            assert report["nav_output_count_after_delete"] == "0"
            assert report["batches_remaining_in_db"] == 0
            assert report["variants_remaining_in_db"] == 0
            assert report["export_records_remaining_in_db"] == 0
            assert report["internal_batch_dir_removed"]
            assert report["exported_files_survive_batch_delete"]
            shot("41-outputs-after-batch-delete.png")

            report["console_errors"] = console_errors
            report["page_errors"] = page_errors
            # Chromium reports the navigation that turns into a file download as
            # ERR_ABORTED; those two expected download navigations are not failures.
            expected_aborts = [
                item for item in failed_requests
                if item.endswith("net::ERR_ABORTED") and ("?download=1" in item or "/manifest" in item)
            ]
            unexpected_failures = [item for item in failed_requests if item not in expected_aborts]
            report["expected_download_aborts"] = expected_aborts
            report["failed_requests"] = unexpected_failures
            report["screenshots"] = screenshots
            report["status"] = (
                "passed" if not console_errors and not page_errors and not unexpected_failures else "warnings"
            )
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        ctx.jobs.shutdown()

    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("status") == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
