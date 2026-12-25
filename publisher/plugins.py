from __future__ import annotations

import importlib
import importlib.util
import sys
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from playwright.sync_api import BrowserContext, Page
import importlib.metadata as md

from publisher import PROJECT_ROOT
from publisher.models import PublishOptions, PublishResult, PublishTask

ENTRY_POINT_GROUP = "video_publisher.platforms"


class PlatformPlugin(ABC):
    name: str = ""
    display_name: str = ""
    home_url: str = ""
    login_url: str = ""
    upload_url: str = ""
    required_login_cookies: tuple[str, ...] = ()

    @abstractmethod
    def validate(self, task: PublishTask) -> list[str]:
        """返回校验问题列表，空列表表示通过。"""
        raise NotImplementedError

    def is_logged_in(self, context: BrowserContext, page: Page | None = None) -> bool:
        cookies = context.cookies()
        names = {c["name"] for c in cookies if c.get("value")}
        return all(name in names for name in self.required_login_cookies)

    def login(self, context: BrowserContext, page: Page, timeout_seconds: int = 300) -> bool:
        import time

        target = self.login_url or self.upload_url or self.home_url
        page.goto(target, wait_until="domcontentloaded")
        print(f"[{self.name}] 请在打开的浏览器窗口中扫码/登录，最长等待 {timeout_seconds}s ...")
        deadline = time.time() + timeout_seconds
        while time.time() < deadline:
            try:
                if page.is_closed():
                    print(f"[{self.name}] 登录窗口已被手动关闭。")
                    return False
                if self.is_logged_in(context, page):
                    print(f"[{self.name}] 检测到登录成功，登录态已保存在浏览器档案中。")
                    return True
            except Exception:
                pass
            time.sleep(2)
        print(f"[{self.name}] 等待登录超时。")
        return False

    @abstractmethod
    def publish(
        self,
        context: BrowserContext,
        page: Page,
        task: PublishTask,
        account_cfg: dict[str, Any],
        options: PublishOptions,
    ) -> PublishResult:
        raise NotImplementedError


def _plugin_from_module(module: Any) -> PlatformPlugin | None:
    for attr in ("PLUGIN", "plugin"):
        obj = getattr(module, attr, None)
        if isinstance(obj, PlatformPlugin):
            return obj
    cls = getattr(module, "Plugin", None)
    if isinstance(cls, type) and issubclass(cls, PlatformPlugin):
        return cls()
    for value in vars(module).values():
        if isinstance(value, type) and issubclass(value, PlatformPlugin) and value is not PlatformPlugin:
            if getattr(value, "name", ""):
                return value()
    return None


def discover_plugins(extra_dirs: list[str] | None = None) -> dict[str, PlatformPlugin]:
    found: dict[str, PlatformPlugin] = {}

    # 1. 内置 plugins 包（每个子包下有 plugin.py）
    builtin_root = PROJECT_ROOT / "plugins"
    if builtin_root.is_dir():
        if str(PROJECT_ROOT) not in sys.path:
            sys.path.insert(0, str(PROJECT_ROOT))
        for sub in sorted(builtin_root.iterdir()):
            plugin_file = sub / "plugin.py"
            if sub.is_dir() and plugin_file.is_file():
                try:
                    mod = importlib.import_module(f"plugins.{sub.name}.plugin")
                    p = _plugin_from_module(mod)
                    if p:
                        found[p.name] = p
                except Exception as e:
                    print(f"加载内置插件失败 {sub.name}: {e}")

    # 2. 外部插件目录（每个 .py 文件即一个插件，无需安装）
    for d in extra_dirs or []:
        d_path = Path(d)
        if not d_path.is_absolute():
            d_path = (PROJECT_ROOT / d_path).resolve()
        if not d_path.is_dir():
            continue
        for py_file in sorted(d_path.glob("*.py")):
            if py_file.name.startswith("_"):
                continue
            mod_name = f"ext_plugin_{py_file.stem}_{abs(hash(str(py_file)))}"
            try:
                spec = importlib.util.spec_from_file_location(mod_name, py_file)
                if not spec or not spec.loader:
                    continue
                mod = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = mod
                spec.loader.exec_module(mod)
                p = _plugin_from_module(mod)
                if p:
                    found[p.name] = p
            except Exception as e:
                print(f"加载外部插件失败 {py_file}: {e}")

    # 3. pip 安装插件的 entry_points
    try:
        eps = md.entry_points()
        group = eps.select(group=ENTRY_POINT_GROUP) if hasattr(eps, "select") else eps.get(ENTRY_POINT_GROUP, [])
        for ep in group:
            try:
                obj = ep.load()
                p = obj() if isinstance(obj, type) else obj
                if isinstance(p, PlatformPlugin) and p.name not in found:
                    found[p.name] = p
            except Exception as e:
                print(f"加载 entry_point 插件失败 {ep.name}: {e}")
    except Exception:
        pass

    return found


def resolve_extra_plugin_dirs(cfg: dict[str, Any], cli_dirs: list[str] | None = None) -> list[str]:
    dirs: list[str] = []
    for d in cfg.get("plugin_dirs") or []:
        p = Path(d)
        if not p.is_absolute():
            p = Path(cfg["_base_dir"]) / p
        dirs.append(str(p))
    dirs.extend(cli_dirs or [])
    return dirs
