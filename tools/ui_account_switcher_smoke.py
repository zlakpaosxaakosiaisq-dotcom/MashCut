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

from app import service  # noqa: E402
from app.server import make_server  # noqa: E402
from app.service import create_context  # noqa: E402

SHOTS = ROOT / "docs" / "screenshots"
REPORT = ROOT / "docs" / "account-switcher-ui-report.json"


def wait_eval(page, expression: str, timeout: float = 15_000) -> None:
    deadline = time.time() + timeout / 1000.0
    while time.time() < deadline:
        try:
            if page.evaluate(expression):
                return
        except Exception:
            pass
        page.wait_for_timeout(150)
    raise TimeoutError(f"condition not met: {expression}")


def choose_switcher_option(page, trigger: str, value: str) -> None:
    page.click(trigger)
    page.wait_for_selector("#categorySelectMenu:not([hidden])")
    page.click(f'#categorySelectMenu [role="option"][data-value="{value}"]')
    page.wait_for_selector("#categorySelectMenu", state="hidden")
    page.wait_for_timeout(120)


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.TemporaryDirectory(prefix="mashcut_switcher_ui_")
    ctx = create_context(ROOT, str(Path(tmp.name) / "data"), workers=1)
    seeds = [
        ("demo_creator", "美区主号", "美区", "2026-12-26T02:00:00+00:00", 50, 0),
        ("demo_backup", "备用号", "美区", "2026-12-25T09:00:00+00:00", 0, 0),
        ("demo_shoes", "鞋靴测试", "东南亚", "2026-12-25T08:00:00+00:00", 43, 2),
        ("alpha_shop", "A 店", "美区", "2026-12-24T08:00:00+00:00", 3, 1),
        ("beta_shop", "", "东南亚", "2026-12-23T08:00:00+00:00", 8, 0),
        ("gamma_shop", "未分组账号", "", "2026-12-22T08:00:00+00:00", 1, 0),
        ("delta_shop", "欧洲站", "欧洲", "2026-12-21T08:00:00+00:00", 12, 4),
    ]
    for handle, name, group, last_used, source_count, variant_count in seeds:
        account = service.add_account(ctx, handle, name, group)
        ctx.db.execute("UPDATE accounts SET last_used_at = ? WHERE id = ?", (last_used, account["id"]))
        for index in range(source_count):
            ctx.db.execute(
                "INSERT INTO sources(id,title,kind,account_id,status,rights_confirmed_at,created_at,meta_json) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (f"src_{handle}_{index}", f"素材 {index}", "local", account["id"], "ready", last_used, last_used, "{}"),
            )
        for index in range(variant_count):
            batch_id = f"bat_{handle}_{index}"
            ctx.db.execute(
                "INSERT INTO batches(id,account_id,title,preset,target_duration,count,seed,settings_json,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (batch_id, account["id"], "测试批次", "fast", 15, 1, 1, "{}", last_used),
            )
            ctx.db.execute(
                "INSERT INTO variants(id,batch_id,title,path,status,duration,seed,plan_json,metrics_json,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (f"var_{handle}_{index}", batch_id, "测试成片", "", "done", 15, 1, "{}", "{}", last_used),
            )
    service.activate_account(ctx, next(a["id"] for a in service.list_accounts(ctx) if a["handle"] == "demo_creator"))

    server = make_server(ctx, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    errors: list[str] = []
    report: dict = {}
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                channel="chrome",
                headless=True,
                ignore_default_args=["--hide-scrollbars"],
            )
            context = browser.new_context(
                viewport={"width": 1280, "height": 900},
                device_scale_factor=1,
                locale="zh-CN",
                color_scheme="dark",
            )
            page = context.new_page()
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(url, wait_until="networkidle")
            page.wait_for_selector("#loadingScreen.hide", state="attached", timeout=15_000)
            page.wait_for_timeout(500)

            page.click("#accountBtn")
            page.wait_for_selector("#accountSwitcher:not([hidden])")
            page.wait_for_timeout(200)
            metrics = page.evaluate(
                """() => {
                  const rect = (el) => { const r = el.getBoundingClientRect(); return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height}; };
                  const menu = document.querySelector('#accountSwitcher');
                  const btn = document.querySelector('#accountBtn');
                  const sidebar = document.querySelector('.sidebar');
                  const settingsBtn = document.querySelector('#switcherSettingsBtn');
                  return {
                    innerWidth: window.innerWidth,
                    clientWidth: document.documentElement.clientWidth,
                    viewportHeight: document.documentElement.clientHeight,
                    scrollbar: window.innerWidth - document.documentElement.clientWidth,
                    topbarPresent: Boolean(document.querySelector('.topbar')),
                    sidebar: rect(sidebar), button: rect(btn), menu: rect(menu),
                    settingsBtn: rect(settingsBtn),
                    settingsLabel: settingsBtn.innerText.trim(),
                    settingsInMenu: settingsBtn.closest('#accountSwitcher') === menu,
                    dockSettingsCount: document.querySelectorAll('.sidebar #settingsBtn, .sidebar .sidebar-settings-btn').length,
                    menuStyleWidth: menu.style.width,
                    menuOverflowX: menu.scrollWidth - menu.clientWidth,
                    menuPlacement: menu.dataset.placement,
                    activeId: document.activeElement.id,
                  };
                }"""
            )
            report["layout_desktop"] = metrics
            assert metrics["scrollbar"] > 0, "expected a classic scrollbar for the alignment regression check"
            assert not metrics["topbarPresent"], "the old topbar must not render"
            assert metrics["button"]["top"] >= 0, metrics
            assert metrics["button"]["bottom"] <= metrics["viewportHeight"], metrics
            assert metrics["button"]["left"] >= metrics["sidebar"]["left"], metrics
            assert metrics["button"]["right"] <= metrics["sidebar"]["right"], metrics
            assert abs(metrics["sidebar"]["width"] - 268) <= 1, metrics
            assert abs(metrics["menu"]["left"] - metrics["button"]["left"]) <= 1, metrics
            assert abs(metrics["menu"]["width"] - 360) <= 1, metrics
            assert metrics["menu"]["right"] <= metrics["clientWidth"] - 16 + 1, metrics
            assert metrics["menu"]["top"] >= 12, metrics
            assert abs(metrics["menu"]["bottom"] - (metrics["button"]["top"] - 10)) <= 1, metrics
            assert metrics["menu"]["bottom"] < metrics["button"]["top"], metrics
            assert metrics["menuPlacement"] == "above-account", metrics
            assert metrics["menuOverflowX"] == 0, metrics
            assert metrics["activeId"] == "switcherSearchInput", metrics
            assert metrics["dockSettingsCount"] == 0, "Settings must live inside the account switcher, not the sidebar"
            assert metrics["settingsInMenu"] and metrics["settingsLabel"] == "设置", metrics
            assert metrics["settingsBtn"]["width"] > 0 and metrics["settingsBtn"]["height"] > 0, metrics
            assert metrics["settingsBtn"]["left"] >= metrics["menu"]["left"], metrics
            assert metrics["settingsBtn"]["right"] <= metrics["menu"]["right"], metrics
            assert metrics["settingsBtn"]["bottom"] <= metrics["menu"]["bottom"], metrics
            report["native_select_count"] = page.locator("select").count()
            assert report["native_select_count"] == 0, "account switcher controls must not use native <select>"
            assert page.locator("#switcherSortMode").count() == 0, "the sort control must be removed"
            assert page.locator("#accountSwitcher .switcher-control").count() == 1, "only the group control should remain"
            assert "排序" not in page.inner_text("#accountSwitcher"), "the account switcher must not mention sorting"
            page.screenshot(path=str(SHOTS / "12-account-switcher.png"))

            # Default view is grouped, with the current account's group first.
            group_heads = page.locator(".switcher-group-name").all_inner_texts()
            handles = page.locator(".switcher-row .switcher-handle").all_inner_texts()
            report["grouped"] = {"groups": group_heads, "handles": handles}
            assert group_heads == ["美区", "东南亚", "欧洲", "未分组"], group_heads
            assert handles[0] == "@demo_creator", handles
            assert len(handles) == 7

            # Flat view keeps the most-recently-used order now that sorting is removed.
            choose_switcher_option(page, "#switcherGroupMode", "flat")
            handles = page.locator(".switcher-row .switcher-handle").all_inner_texts()
            report["flat_recent"] = handles
            assert page.locator(".switcher-group").count() == 0
            assert handles == [
                "@demo_creator", "@demo_backup", "@demo_shoes", "@alpha_shop",
                "@beta_shop", "@gamma_shop", "@delta_shop",
            ], handles

            # Grouped view, then search by group, remark, handle and combined tokens.
            choose_switcher_option(page, "#switcherGroupMode", "grouped")
            page.fill("#switcherSearchInput", "美区")
            page.wait_for_timeout(100)
            assert page.locator(".switcher-row").count() == 3
            assert page.locator(".switcher-group-name").all_inner_texts() == ["美区"]
            assert page.inner_text("#switcherAccountCount") == "3 / 7 个账号"
            assert not page.is_hidden("#switcherSearchClear")
            page.screenshot(path=str(SHOTS / "12-account-switcher-search.png"))

            page.fill("#switcherSearchInput", "鞋靴")
            page.wait_for_timeout(100)
            assert page.locator(".switcher-row .switcher-handle").all_inner_texts() == ["@demo_shoes"]

            page.fill("#switcherSearchInput", "@demo_")
            page.wait_for_timeout(100)
            assert page.locator(".switcher-row").count() == 3

            page.fill("#switcherSearchInput", "美区 备用")
            page.wait_for_timeout(100)
            assert page.locator(".switcher-row .switcher-handle").all_inner_texts() == ["@demo_backup"]

            page.fill("#switcherSearchInput", "不存在")
            page.wait_for_timeout(100)
            assert page.locator(".switcher-row").count() == 0
            assert page.locator(".switcher-empty-search").is_visible()
            assert "没有匹配的账号" in page.inner_text("#accountSwitcherList")
            page.screenshot(path=str(SHOTS / "12-account-switcher-empty.png"))

            # Escape clears an active search first, and only then closes the panel.
            page.press("#switcherSearchInput", "Escape")
            page.wait_for_timeout(100)
            assert page.is_visible("#accountSwitcher")
            assert page.input_value("#switcherSearchInput") == ""
            assert page.locator(".switcher-row").count() == 7
            assert page.evaluate("document.activeElement.id") == "switcherSearchInput"

            page.press("#switcherSearchInput", "Escape")
            page.wait_for_timeout(100)
            assert page.is_hidden("#accountSwitcher")

            # Reopen, search and actually switch. Search resets after closing.
            page.click("#accountBtn")
            page.wait_for_selector("#accountSwitcher:not([hidden])")
            page.fill("#switcherSearchInput", "demo_shoes")
            page.wait_for_timeout(100)
            page.click(".switcher-row")
            page.wait_for_selector("#accountSwitcher", state="hidden", timeout=10_000)
            wait_eval(page, "document.querySelector('#accountText').textContent.includes('@demo_shoes')")
            assert page.inner_text("#accountText") == "@demo_shoes"
            page.click("#accountBtn")
            page.wait_for_selector("#accountSwitcher:not([hidden])")
            assert page.input_value("#switcherSearchInput") == ""
            page.press("#switcherSearchInput", "Escape")
            page.wait_for_timeout(100)

            # Account settings can edit an existing group and set one while adding.
            page.click("#accountBtn")
            page.wait_for_selector("#accountSwitcher:not([hidden])")
            page.click("#switcherSettingsBtn")
            page.wait_for_selector("#settingsDialog[open]")
            gamma_row = page.locator("#accountList .account-row-wrap", has_text="@gamma_shop")
            gamma_row.locator('[data-action="edit-account"]').click()
            page.fill("[data-account-edit-group-input]", "待整理")
            page.click('[data-action="save-account-edit"]')
            wait_eval(
                page,
                "Array.from(document.querySelectorAll('#accountList .account-row-wrap')).some(r => r.textContent.includes('@gamma_shop') && r.textContent.includes('待整理'))",
            )
            page.fill("#accountHandleInput", "new_shop")
            page.fill("#accountNameInput", "新店")
            page.fill("#accountGroupInput", "北美")
            page.click("#accountAddBtn")
            wait_eval(page, "document.querySelector('#accountText').textContent.includes('@new_shop')")
            assert page.input_value("#accountHandleInput") == ""
            assert page.input_value("#accountNameInput") == ""
            assert page.input_value("#accountGroupInput") == ""
            assert page.locator("#accountList .account-row-wrap").count() == 8
            assert page.locator("#accountList .account-group-tag", has_text="北美").count() == 1
            page.screenshot(path=str(SHOTS / "12-account-settings-groups.png"))
            page.click('#settingsDialog [data-close-dialog]')
            page.wait_for_selector("#settingsDialog", state="hidden")
            page.wait_for_timeout(4500)  # let the edit/add toasts fade before the mobile capture

            # Mobile: still right-aligned to the safe gutter, with no horizontal overflow.
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(250)
            page.click("#accountBtn")
            page.wait_for_selector("#accountSwitcher:not([hidden])")
            page.wait_for_timeout(200)
            mobile = page.evaluate(
                """() => {
                  const rect = (el) => { const r = el.getBoundingClientRect(); return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height}; };
                  const menu = document.querySelector('#accountSwitcher');
                  return {innerWidth: innerWidth, clientWidth: document.documentElement.clientWidth,
                    viewportHeight: document.documentElement.clientHeight,
                    button: rect(document.querySelector('#accountBtn')), menu: rect(menu),
                    placement: menu.dataset.placement,
                    overflowX: menu.scrollWidth - menu.clientWidth,
                    bodyOverflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth};
                }"""
            )
            report["layout_mobile"] = mobile
            assert abs(mobile["menu"]["right"] - (mobile["clientWidth"] - 12)) <= 1, mobile
            assert mobile["menu"]["left"] >= 11, mobile
            assert mobile["menu"]["width"] >= 340, mobile
            assert mobile["menu"]["top"] >= mobile["button"]["bottom"] + 6, mobile
            assert mobile["menu"]["bottom"] <= mobile["viewportHeight"], mobile
            assert abs(mobile["menu"]["width"] - min(360, mobile["clientWidth"] - 24)) <= 1, mobile
            assert mobile["placement"] == "below-trigger", mobile
            assert mobile["overflowX"] == 0, mobile
            assert mobile["bodyOverflowX"] == 0, mobile
            assert page.is_visible("#accountSwitcher #switcherSettingsBtn"), "Settings entry must remain visible in the mobile account switcher"
            page.screenshot(path=str(SHOTS / "12-account-switcher-mobile.png"))
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        ctx.jobs.shutdown()
        tmp.cleanup()

    report["console_errors"] = errors
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=True, indent=2))
    assert not errors, errors
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
