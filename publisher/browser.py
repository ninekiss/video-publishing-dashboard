from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from playwright.sync_api import BrowserContext, Page, sync_playwright

VALID_BROWSER_MODES = ("dev", "online")


def normalize_browser_mode(mode: str | None) -> str:
    m = (mode or "dev").strip().lower()
    if m == "prod":
        m = "online"
    return m if m in VALID_BROWSER_MODES else "dev"


def _set_window_state(page: Page, state: str) -> None:
    try:
        session = page.context.new_cdp_session(page)
        info = session.send("Browser.getWindowForTarget")
        session.send("Browser.setWindowBounds", {"windowId": info["windowId"], "bounds": {"windowState": state}})
        session.detach()
    except Exception:
        pass


@contextmanager
def persistent_context(
    profile_dir: Path,
    headless: bool = False,
    channel: str = "chrome",
    mode: str = "dev",
    cdp_port: int | None = None,
) -> Iterator[BrowserContext]:
    profile_dir.mkdir(parents=True, exist_ok=True)
    bmode = normalize_browser_mode(mode)
    window_arg = "--start-minimized" if (bmode == "online" and not headless) else "--start-maximized"
    args = [
        "--disable-blink-features=AutomationControlled",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        "--disable-background-timer-throttling",
        window_arg,
    ]
    if cdp_port:
        args.append(f"--remote-debugging-port={int(cdp_port)}")
    with sync_playwright() as p:
        launch_kwargs = dict(
            user_data_dir=str(profile_dir),
            headless=headless,
            no_viewport=True,
            ignore_default_args=["--enable-automation"],
            args=args,
        )
        context = None
        if channel:
            try:
                context = p.chromium.launch_persistent_context(channel=channel, **launch_kwargs)
            except Exception:
                context = None
        if context is None:
            context = p.chromium.launch_persistent_context(**launch_kwargs)
        context.set_default_timeout(60_000)
        if not headless:
            if bmode == "online":
                def _minimize_new(pg: Page) -> None:
                    _set_window_state(pg, "minimized")

                context.on("page", _minimize_new)
                for pg in context.pages:
                    _set_window_state(pg, "minimized")
        try:
            yield context
        finally:
            try:
                context.close()
            except Exception:
                pass
