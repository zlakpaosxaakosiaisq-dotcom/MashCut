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
REPORT = ROOT / "docs" / "sidebar-dock-ui-report.json"


def wait_eval(page, expression: str, timeout: float = 15_000) -> None:
    deadline = time.time() + timeout / 1000.0
    while time.time() < deadline:
        try:
            if page.evaluate(expression):
                return
        except Exception:
            pass
        page.wait_for_timeout(120)
    raise TimeoutError(f"condition not met: {expression}")


def layout_metrics(page) -> dict:
    return page.evaluate(
        """() => {
          const rect = (selector) => {
            const el = document.querySelector(selector);
            if (!el) return null;
            const r = el.getBoundingClientRect();
            const cs = getComputedStyle(el);
            return {
              left: r.left, right: r.right, top: r.top, bottom: r.bottom,
              width: r.width, height: r.height, position: cs.position,
              display: cs.display, visibility: cs.visibility,
            };
          };
          const text = document.querySelector('#accountText');
          return {
            innerWidth: window.innerWidth,
            innerHeight: window.innerHeight,
            clientWidth: document.documentElement.clientWidth,
            scrollY: window.scrollY,
            documentWidth: document.documentElement.scrollWidth,
            documentHeight: document.documentElement.scrollHeight,
            topbarCount: document.querySelectorAll('.topbar').length,
            viewTitleCount: document.querySelectorAll('#viewTitle').length,
            sideFooterCount: document.querySelectorAll('.side-footer').length,
            sidebarText: document.querySelector('.sidebar')?.innerText || '',
            sidebar: rect('.sidebar'),
            sideNav: rect('.side-nav'),
            dock: rect('.sidebar-bottom'),
            account: rect('#accountBtn'),
            settingsBtnCount: document.querySelectorAll('#settingsBtn, .sidebar-settings-btn').length,
            dockControlCount: document.querySelectorAll('.sidebar-bottom button').length,
            hero: rect('.hero'),
            accountText: text ? text.textContent : '',
            accountTextFits: text ? text.scrollWidth <= text.clientWidth + 1 : false,
            accountTextVisible: text ? getComputedStyle(text).display !== 'none' : false,
            inDock: Boolean(document.querySelector('.sidebar-bottom #accountBtn')),
          };
        }"""
    )


def menu_metrics(page) -> dict:
    return page.evaluate(
        """() => {
          const rect = (selector) => {
            const el = document.querySelector(selector);
            const r = el.getBoundingClientRect();
            return {left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height};
          };
          const menu = document.querySelector('#accountSwitcher');
          return {
            clientWidth: document.documentElement.clientWidth,
            viewportHeight: document.documentElement.clientHeight,
            menu: rect('#accountSwitcher'),
            sidebar: rect('.sidebar'),
            account: rect('#accountBtn'),
            importTrigger: rect('#importAccountTag [data-action="toggle-account-switcher"]'),
            manageBtn: rect('#accountSwitcher .switcher-manage'),
            settingsBtn: rect('#switcherSettingsBtn'),
            settingsInMenu: Boolean(document.querySelector('#accountSwitcher #switcherSettingsBtn')),
            settingsLabel: document.querySelector('#switcherSettingsBtn')?.innerText.trim() || '',
            controlCount: document.querySelectorAll('#accountSwitcher .switcher-control').length,
            sortControlCount: document.querySelectorAll('#accountSwitcher #switcherSortMode').length,
            overflowX: menu.scrollWidth - menu.clientWidth,
            placement: menu.dataset.placement,
            activeId: document.activeElement ? document.activeElement.id : '',
          };
        }"""
    )


def settings_metrics(page) -> dict:
    return page.evaluate(
        """() => {
          const version = document.querySelector('#settingsVersion');
          const envStatus = document.querySelector('#settingsEnvStatus');
          const statusText = document.querySelector('#settingsEnvStatusText');
          const dialog = document.querySelector('#settingsDialog');
          const visible = (el) => Boolean(el && el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden');
          return {
            open: Boolean(dialog?.open),
            overflowX: dialog ? dialog.scrollWidth - dialog.clientWidth : null,
            versionText: version ? version.textContent : '',
            versionVisible: visible(version),
            envStatusText: statusText ? statusText.textContent : '',
            envStatusVisible: visible(envStatus),
            envStatusTone: envStatus
              ? (envStatus.classList.contains('bad') ? 'bad' : envStatus.classList.contains('warn') ? 'warn' : 'ready')
              : '',
            versionInSettings: Boolean(version && version.closest('#settingsDialog')),
            envStatusInSettings: Boolean(envStatus && envStatus.closest('#settingsDialog')),
          };
        }"""
    )


def assert_sidebar_meta_removed(metrics: dict) -> None:
    assert metrics["sideFooterCount"] == 0, "the old sidebar footer must not render"
    assert metrics["settingsBtnCount"] == 0, "Settings must not have a standalone sidebar button"
    assert metrics["dockControlCount"] == 1, "the sidebar dock should only contain the account switcher trigger"
    assert "环境就绪" not in metrics["sidebarText"], "environment status belongs in Settings, not the sidebar"
    assert "v1.0.0" not in metrics["sidebarText"], "version belongs in Settings, not the sidebar"


def assert_settings_meta(settings: dict) -> None:
    assert settings["open"], settings
    assert settings["versionInSettings"] and settings["versionVisible"], settings
    assert settings["versionText"] == "v1.0.0", settings
    assert settings["envStatusInSettings"] and settings["envStatusVisible"], settings
    assert settings["envStatusText"] == "环境就绪", settings
    assert settings["envStatusTone"] == "ready", settings
    assert settings["overflowX"] is not None and settings["overflowX"] <= 1, settings


def assert_desktop_dock(metrics: dict) -> None:
    assert metrics["topbarCount"] == 0, "the old topbar must not render"
    assert metrics["viewTitleCount"] == 0, "the topbar view title must not render"
    assert_sidebar_meta_removed(metrics)
    assert metrics["inDock"], "account switch must live in the sidebar dock"
    assert metrics["sidebar"]["position"] == "sticky", metrics
    assert abs(metrics["sidebar"]["height"] - metrics["innerHeight"]) <= 1, metrics
    assert abs(metrics["sidebar"]["top"]) <= 1, metrics
    assert metrics["hero"]["top"] < 60, "content should start directly under the sidebar-only layout"
    assert metrics["account"]["top"] >= 0 and metrics["account"]["bottom"] <= metrics["innerHeight"], metrics
    assert metrics["dock"]["top"] >= 0 and metrics["dock"]["bottom"] <= metrics["innerHeight"], metrics
    assert metrics["dock"]["bottom"] >= metrics["innerHeight"] - 40, "the dock should sit at the bottom of the viewport"
    assert metrics["account"]["left"] >= metrics["sidebar"]["left"], metrics
    assert metrics["account"]["right"] <= metrics["sidebar"]["right"], metrics
    if metrics["accountTextVisible"]:
        assert metrics["accountTextFits"], "the active account handle must fit in the sidebar dock"


def assert_switcher_settings_entry(menu: dict) -> None:
    button = menu["settingsBtn"]
    manage = menu["manageBtn"]
    assert menu["settingsInMenu"], menu
    assert menu["settingsLabel"] == "设置", menu
    assert button["width"] > 0 and button["height"] > 0, menu
    assert manage["width"] > 0 and manage["height"] > 0, menu
    assert button["left"] >= menu["menu"]["left"], menu
    assert button["right"] <= menu["menu"]["right"], menu
    assert button["top"] >= menu["menu"]["top"], menu
    assert button["bottom"] <= menu["menu"]["bottom"], menu
    assert manage["left"] >= menu["menu"]["left"], menu
    assert manage["right"] <= menu["menu"]["right"], menu
    assert manage["bottom"] <= menu["menu"]["bottom"], menu
    assert button["left"] >= manage["right"], menu


def assert_desktop_menu(menu: dict) -> None:
    assert menu["activeId"] == "switcherSearchInput", menu
    assert menu["overflowX"] == 0, menu
    assert menu["placement"] == "above-account", menu
    assert abs(menu["menu"]["width"] - 360) <= 1, menu
    assert menu["controlCount"] == 1 and menu["sortControlCount"] == 0, menu
    assert abs(menu["menu"]["left"] - menu["account"]["left"]) <= 1, menu
    assert menu["menu"]["right"] <= menu["clientWidth"] - 16 + 1, menu
    assert menu["menu"]["top"] >= 12, menu
    assert abs(menu["menu"]["bottom"] - (menu["account"]["top"] - 10)) <= 1, menu
    assert menu["menu"]["bottom"] < menu["account"]["top"], menu
    assert_switcher_settings_entry(menu)


def assert_mobile_menu(menu: dict, gutter: int) -> None:
    assert menu["activeId"] == "switcherSearchInput", menu
    assert menu["overflowX"] == 0, menu
    assert menu["placement"] == "below-trigger", menu
    assert menu["menu"]["width"] <= 360 + 1, menu
    assert menu["controlCount"] == 1 and menu["sortControlCount"] == 0, menu
    assert abs(menu["menu"]["right"] - (menu["clientWidth"] - gutter)) <= 1, menu
    assert menu["menu"]["left"] >= gutter - 1, menu
    assert menu["menu"]["top"] >= menu["account"]["bottom"] + 6, menu
    assert menu["menu"]["bottom"] <= menu["viewportHeight"], menu
    assert_switcher_settings_entry(menu)


def main() -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.TemporaryDirectory(prefix="mashcut_sidebar_dock_ui_")
    ctx = create_context(ROOT, str(Path(tmp.name) / "data"), workers=1)
    for handle, name, group in [
        ("demo_creator", "美区主号", "美区"),
        ("demo_backup", "备用号", "美区"),
        ("demo_shoes", "鞋靴测试", "东南亚"),
    ]:
        service.add_account(ctx, handle, name, group)
    service.activate_account(ctx, next(a["id"] for a in service.list_accounts(ctx) if a["handle"] == "demo_creator"))

    server = make_server(ctx, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    errors: list[str] = []
    report: dict = {"viewports": {}}
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                channel="chrome",
                headless=True,
                ignore_default_args=["--hide-scrollbars"],
            )

            # Main desktop flow at the common 1280×900 viewport.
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
            page.wait_for_selector("#loadingScreen.hide", state="attached", timeout=30_000)
            page.wait_for_timeout(450)

            top = layout_metrics(page)
            report["desktop_top"] = top
            assert_desktop_dock(top)
            assert abs(top["sidebar"]["width"] - 268) <= 1, top
            assert top["documentWidth"] <= top["clientWidth"], top
            page.screenshot(path=str(SHOTS / "31-sidebar-dock-desktop.png"))

            page.evaluate("window.scrollTo({top: 650, behavior: 'instant'})")
            page.wait_for_timeout(300)
            scrolled = layout_metrics(page)
            report["desktop_scrolled"] = scrolled
            assert scrolled["scrollY"] >= 600, scrolled
            assert scrolled["hero"]["top"] < -500, scrolled
            assert abs(scrolled["sidebar"]["top"]) <= 1, "the sidebar dock must remain pinned after scrolling"
            assert abs(scrolled["dock"]["bottom"] - top["dock"]["bottom"]) <= 1, scrolled
            assert scrolled["dock"]["bottom"] <= scrolled["innerHeight"], scrolled
            page.screenshot(path=str(SHOTS / "31-sidebar-dock-scrolled.png"))

            page.click("#accountBtn")
            page.wait_for_selector("#accountSwitcher:not([hidden])")
            page.wait_for_timeout(220)
            menu = menu_metrics(page)
            report["desktop_menu"] = menu
            assert_desktop_menu(menu)
            page.screenshot(path=str(SHOTS / "31-sidebar-dock-menu.png"))

            page.click("#switcherSettingsBtn")
            page.wait_for_selector("#settingsDialog[open]")
            page.wait_for_selector("#accountSwitcher", state="hidden")
            page.wait_for_timeout(260)
            settings = settings_metrics(page)
            report["desktop_settings"] = settings
            assert_settings_meta(settings)
            page.screenshot(path=str(SHOTS / "31-sidebar-dock-settings.png"))
            page.keyboard.press("Escape")
            page.wait_for_selector("#settingsDialog", state="hidden")

            # Import-box account shortcut still opens its own anchored popover.
            page.evaluate("window.scrollTo({top: 0, behavior: 'instant'})")
            page.wait_for_timeout(200)
            page.click('#importAccountTag [data-action="toggle-account-switcher"]')
            page.wait_for_selector("#accountSwitcher:not([hidden])")
            page.wait_for_timeout(180)
            import_menu = menu_metrics(page)
            report["import_shortcut_menu"] = import_menu
            assert import_menu["placement"] == "below-trigger", import_menu
            assert import_menu["menu"]["left"] >= 16, import_menu
            assert import_menu["menu"]["right"] <= import_menu["clientWidth"] - 16 + 1, import_menu
            assert import_menu["menu"]["top"] >= import_menu["importTrigger"]["bottom"] + 6, import_menu
            assert_switcher_settings_entry(import_menu)
            page.keyboard.press("Escape")
            page.wait_for_selector("#accountSwitcher", state="hidden")
            context.close()

            # Width sweep: desktop rail/full sidebar and mobile top navigation.
            for width, height in [
                (1440, 1000), (1061, 900), (1024, 900), (821, 900),
                (820, 900), (768, 900), (390, 844), (360, 800),
            ]:
                context = browser.new_context(
                    viewport={"width": width, "height": height},
                    device_scale_factor=1,
                    locale="zh-CN",
                    color_scheme="dark",
                )
                page = context.new_page()
                page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.goto(url, wait_until="networkidle")
                page.wait_for_selector("#loadingScreen.hide", state="attached", timeout=30_000)
                page.wait_for_timeout(350)

                top = layout_metrics(page)
                assert top["topbarCount"] == 0 and top["viewTitleCount"] == 0, (width, top)
                assert top["inDock"], (width, top)
                assert_sidebar_meta_removed(top)
                assert top["documentWidth"] <= top["clientWidth"], (width, top)
                assert top["account"]["top"] >= 0 and top["account"]["bottom"] <= top["innerHeight"], (width, top)
                assert top["account"]["right"] <= top["sidebar"]["right"], (width, top)
                if width > 1060:
                    assert abs(top["sidebar"]["width"] - 268) <= 1, (width, top)
                elif width > 820:
                    assert abs(top["sidebar"]["width"] - 82) <= 1, (width, top)

                page.evaluate("window.scrollTo({top: 650, behavior: 'instant'})")
                page.wait_for_timeout(220)
                scrolled = layout_metrics(page)
                if width > 820:
                    assert_desktop_dock(top)
                    assert abs(scrolled["sidebar"]["top"]) <= 1, (width, scrolled)
                    assert abs(scrolled["dock"]["bottom"] - top["dock"]["bottom"]) <= 1, (width, scrolled)
                else:
                    assert top["sidebar"]["position"] == "relative", (width, top)
                    assert scrolled["sidebar"]["bottom"] <= 1, (width, scrolled)
                    page.evaluate("window.scrollTo({top: 0, behavior: 'instant'})")
                    page.wait_for_timeout(200)

                page.click("#accountBtn")
                page.wait_for_selector("#accountSwitcher:not([hidden])")
                page.wait_for_timeout(180)
                menu = menu_metrics(page)
                if width > 820:
                    assert_desktop_menu(menu)
                else:
                    assert_mobile_menu(menu, 12 if top["clientWidth"] <= 560 else 16)
                page.click("#switcherSettingsBtn")
                page.wait_for_selector("#settingsDialog[open]")
                page.wait_for_selector("#accountSwitcher", state="hidden")
                page.wait_for_timeout(260)
                settings = settings_metrics(page)
                assert_settings_meta(settings)
                if width == 390:
                    page.screenshot(path=str(SHOTS / "31-sidebar-dock-settings-390.png"))
                page.keyboard.press("Escape")
                page.wait_for_selector("#settingsDialog", state="hidden")

                if width in (1024, 820, 390):
                    page.evaluate("document.activeElement && document.activeElement.blur()")
                    page.screenshot(path=str(SHOTS / f"31-sidebar-dock-{width}.png"))
                report["viewports"][str(width)] = {"top": top, "scrolled": scrolled, "menu": menu, "settings": settings}
                context.close()
            browser.close()
    finally:
        for job in ctx.db.query("SELECT id FROM jobs WHERE status IN ('queued','running')"):
            ctx.jobs.cancel(job["id"])
        time.sleep(0.2)
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        ctx.jobs.shutdown()
        tmp.cleanup()

    report["console_errors"] = errors
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "desktop_top": {
            "sidebar": report["desktop_top"]["sidebar"],
            "dock": report["desktop_top"]["dock"],
            "account": report["desktop_top"]["account"],
        },
        "desktop_menu": report["desktop_menu"]["menu"],
        "settings_entry": report["desktop_menu"]["settingsBtn"],
        "viewports": sorted(report["viewports"], key=int),
        "console_errors": errors,
    }, ensure_ascii=True, indent=2))
    assert not errors, errors
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
