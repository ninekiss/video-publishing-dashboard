from __future__ import annotations

import time
from pathlib import Path

from playwright.sync_api import Locator, Page


def visible_first(scope: Page | Locator, selectors: list[str]) -> Locator | None:
    for sel in selectors:
        try:
            loc = scope.locator(sel)
            count = min(loc.count(), 10)
            for i in range(count):
                item = loc.nth(i)
                if item.is_visible():
                    return item
        except Exception:
            continue
    return None


def click_first(scope: Page | Locator, selectors: list[str], timeout: int = 3000) -> bool:
    for sel in selectors:
        try:
            loc = scope.locator(sel)
            count = min(loc.count(), 10)
            for i in range(count):
                item = loc.nth(i)
                if item.is_visible():
                    item.click(timeout=timeout)
                    return True
        except Exception:
            continue
    return False


def fill_first(scope: Page | Locator, selectors: list[str], value: str) -> bool:
    for sel in selectors:
        try:
            loc = scope.locator(sel)
            count = min(loc.count(), 10)
            for i in range(count):
                item = loc.nth(i)
                if item.is_visible():
                    item.click(timeout=5000)
                    item.fill("")
                    item.fill(value)
                    return True
        except Exception:
            continue
    return False


def set_file_first(scope: Page | Locator, selectors: list[str], path: str | Path, timeout_ms: int = 10000) -> bool:
    p = str(Path(path).resolve())
    for sel in selectors:
        try:
            loc = scope.locator(sel)
            count = loc.count()
            for i in range(min(count, 10)):
                item = loc.nth(i)
                try:
                    # set_input_files 本身会自动等待元素 attached，无需手动判断
                    item.set_input_files(p, timeout=timeout_ms)
                    return True
                except Exception:
                    continue
        except Exception:
            continue
    return False


def wait_and_set_file(page: Page, selectors: list[str], path: str | Path, timeout_ms: int = 60000) -> bool:
    """轮询等待异步挂载的上传 input 出现并注入文件，同时搜索子 frame。"""
    deadline = time.time() + timeout_ms / 1000
    while time.time() < deadline:
        for scope in [page, *page.frames]:
            if set_file_first(scope, selectors, path):
                return True
        page.wait_for_timeout(500)
    return False


def save_shot(page: Page, directory: Path, tag: str) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    out = directory / f"{tag}_{int(time.time())}.png"
    try:
        page.screenshot(path=str(out), full_page=False)
        return str(out)
    except Exception:
        return ""


def report_progress(
    page: Page | None,
    options,
    step: str,
    progress: int | None = None,
    tag: str = "progress",
    take_screenshot: bool = True,
) -> str:
    """记录当前步骤，并在 worker/插件线程内截图后回调给任务队列与 Web 实时预览。"""
    shot = ""
    if page is not None and take_screenshot:
        shot_dir = Path(options.screenshot_dir) if options is not None else Path("data/screenshots")
        shot = save_shot(page, shot_dir, tag)
    if callable(getattr(options, "progress_cb", None)):
        try:
            options.progress_cb(step, progress, shot or None)
        except Exception:
            pass
    return shot
