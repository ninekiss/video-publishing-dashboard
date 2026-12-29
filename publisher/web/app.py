from __future__ import annotations

import json
import mimetypes
import queue as pyqueue
import re
import threading
import time
from pathlib import Path
from typing import Any

from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from publisher.browser import normalize_browser_mode, persistent_context
from publisher.config import (
    account_profile_dir,
    load_config,
    resolve_account_for_platform,
    resolve_from_base,
    save_inbox_dir_to_config,
    save_worker_opts_to_config,
)
from publisher.events import bus
from publisher.models import PublishTask
from publisher.plugins import discover_plugins, resolve_extra_plugin_dirs
from publisher.queue import TaskQueue, VALID_STATUSES
from publisher.scanner import ScannedAsset, build_task_for_platform, scan_directory
from publisher.worker import Worker
from publisher.web.folder_picker import PickerCancelled, PickerUnavailable, pick_folder_native
from publisher.web.live_stream import LiveStreamHub
from publisher.web.yaml_writer import save_asset_sidecar

STATIC_DIR = Path(__file__).resolve().parent / "static"

MIME_OVERRIDES = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime",
    ".webm": "video/webm", ".mkv": "video/x-matroska", ".flv": "video/x-flv",
    ".avi": "video/x-msvideo", ".ts": "video/mp2t",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".webp": "image/webp", ".gif": "image/gif",
}

_stdio_redirected = False
_stdio_log_file = None


def convert_webp_cover_to_png(path: Path) -> Path | None:
    """把 WebP 图片转为同目录同名 PNG 并返回新路径；非 WebP 返回 None。

    识别规则：扩展名为 .webp，或文件内容实际是 WebP（Pillow 读出的 format == WEBP）。
    转换失败抛 HTTPException(400)；未安装 Pillow 且确实需要转换时抛 HTTPException(500)。
    仅用于「更换封面」上传：平台对 WebP 封面兼容性不稳定，统一转 PNG。
    """
    is_webp_ext = path.suffix.lower() == ".webp"
    try:
        from PIL import Image
    except ImportError:
        if is_webp_ext:
            raise HTTPException(status_code=500, detail="服务端未安装 Pillow，无法把 WebP 封面转为 PNG")
        return None
    try:
        png_inplace = False
        png_path: Path | None = None
        tmp = path.with_name(path.name + ".tmp_png")
        with Image.open(path) as im:
            fmt = (im.format or "").upper()
            if not is_webp_ext and fmt != "WEBP":
                return None
            if im.mode in ("CMYK", "YCbCr", "LAB", "HSV", "I", "F"):
                im = im.convert("RGB")
            if not is_webp_ext:
                # 扩展名不是 .webp 但内容实际是 WebP：原地转为 PNG（保持原文件名，不产生副本）
                im.save(tmp, format="PNG")
                png_inplace = True
            else:
                png_path = path.with_suffix(".png")
                counter = 1
                while png_path.exists():
                    png_path = path.with_name(f"{path.stem}_{counter}.png")
                    counter += 1
                im.save(png_path, format="PNG")
        if png_inplace:
            tmp.replace(path)
            return None
        return png_path
    except HTTPException:
        raise
    except Exception as e:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise HTTPException(status_code=400, detail=f"WebP 封面解析失败，无法转为 PNG: {e}")


def ensure_stdio_redirect(cfg: dict[str, Any]) -> None:
    """非交互式启动（无控制台窗口/输出被重定向）时，把 stdout/stderr 落到 data/web_server.log。

    后台启动时进程继承的 stdout/stderr 管道会随启动它的终端关闭而断开；
    Playwright driver 等子进程继承该句柄后启动即失败（报 Connection closed while reading from the driver）。
    重定向到日志文件后子进程继承有效文件句柄，同时保留运行日志。
    交互式控制台（如双击 start.bat）保持原样，日志仍显示在窗口里。
    """
    global _stdio_redirected, _stdio_log_file
    if _stdio_redirected:
        return
    import os
    import sys

    try:
        if sys.stdout.isatty() and sys.stderr.isatty():
            return
    except Exception:
        pass
    base = Path(cfg.get("_base_dir") or ".")
    try:
        log_dir = base / "data"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / "web_server.log"
        try:
            if log_path.exists() and log_path.stat().st_size > 2 * 1024 * 1024:
                old = log_dir / "web_server.old.log"
                if old.exists():
                    old.unlink()
                log_path.rename(old)
        except Exception:
            pass
        f = open(log_path, "a", encoding="utf-8", buffering=1)
        os.dup2(f.fileno(), 1)
        os.dup2(f.fileno(), 2)
        _stdio_log_file = f
        _stdio_redirected = True
    except Exception:
        pass


def _guess_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in MIME_OVERRIDES:
        return MIME_OVERRIDES[ext]
    return mimetypes.guess_type(str(path))[0] or "application/octet-stream"


class WebState:
    def __init__(self, config_path: str | None = None):
        self.cfg = load_config(config_path)
        self.base_dir = Path(self.cfg["_base_dir"])
        self.plugins = discover_plugins(resolve_extra_plugin_dirs(self.cfg, None))
        self.queue = TaskQueue(self.base_dir / "data" / "queue.db")
        self.default_inbox = resolve_from_base(self.cfg, self.cfg.get("inbox_dir", "inbox"))
        self.default_inbox.mkdir(parents=True, exist_ok=True)
        (self.base_dir / "data" / "screenshots").mkdir(parents=True, exist_ok=True)

        self.allowed_roots: set[Path] = {
            self.default_inbox.resolve(),
            (self.base_dir / "data").resolve(),
        }
        self.allowed_write_roots: set[Path] = {
            self.default_inbox.resolve(),
        }
        self._worker_lock = threading.Lock()
        self._worker: Worker | None = None
        self._worker_thread: threading.Thread | None = None
        web_cfg = self.cfg.get("web") or {}
        # 运行设置从 config.yaml 恢复（上次修改已写回配置，重启不重置）；
        # dry_run_override 未配置该键时默认 True（演练保护），显式 null 表示跟随任务设置
        self.worker_opts: dict[str, Any] = {
            "workers": int((self.cfg.get("queue") or {}).get("workers", 1)),
            "headless": False,
            "browser_mode": (self.cfg.get("browser") or {}).get("mode", "dev"),
            "dry_run_override": web_cfg["dry_run_override"] if "dry_run_override" in web_cfg else True,
            "hold_seconds": float(web_cfg.get("hold_seconds") or 0),
        }
        self.account_logged_in: dict[str, bool | None] = {}
        self.account_login_checked_at: dict[str, float] = {}
        self._login_running: set[str] = set()
        self._check_running: set[str] = set()
        self._login_guard = threading.Lock()
        self._login_sync_stop = threading.Event()
        self._login_sync_thread: threading.Thread | None = None
        self.login_check_interval = float((self.cfg.get("queue") or {}).get("login_check_interval", 30))
        self.live_hub = LiveStreamHub()

    # ---------- 路径与媒体安全 ----------
    def is_media_allowed(self, target: Path) -> bool:
        try:
            rp = target.resolve()
        except Exception:
            return False
        if not rp.is_file():
            return False
        for root in self.allowed_roots:
            try:
                if rp.is_relative_to(root):
                    return True
            except Exception:
                continue
        # 数据库里出现过的视频、封面、截图一律允许预览
        for row in self.queue.list(limit=500):
            for key in ("video_path", "cover_path", "screenshot"):
                if row.get(key) and Path(row[key]).resolve() == rp:
                    return True
            try:
                extra = json.loads(row.get("extra") or "{}")
                for k in ("cover_43", "cover_169", "cover_34"):
                    if extra.get(k) and Path(extra[k]).resolve() == rp:
                        return True
            except Exception:
                pass
        return False

    def is_yaml_write_allowed(self, video_path: Path) -> bool:
        try:
            parent = video_path.resolve().parent
        except Exception:
            return False
        for root in self.allowed_write_roots:
            try:
                if parent.is_relative_to(root):
                    return True
            except Exception:
                continue
        return False

    # ---------- 素材目录（inbox_dir）切换并写回 config.yaml ----------
    def set_inbox_dir(self, folder: str) -> dict[str, Any]:
        """把素材目录写入 config.yaml 的 inbox_dir，并即时生效（上传保存位置 / 默认扫描目录 / 允许读写根目录）。"""
        raw = (folder or "").strip().strip('"').strip("'")
        if not raw:
            raise ValueError("素材目录不能为空")
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = self.base_dir / p
        p = p.resolve()
        if p.exists() and not p.is_dir():
            raise ValueError(f"不是文件夹: {p}")
        created = False
        if not p.exists():
            p.mkdir(parents=True, exist_ok=True)
            created = True

        # 位于项目目录内写相对路径（配置可迁移），项目外写绝对路径
        try:
            rel = p.relative_to(self.base_dir.resolve())
            stored = rel.as_posix() or "."
        except ValueError:
            stored = str(p)

        cfg_path = Path(self.cfg.get("_config_path") or (self.base_dir / "config.yaml"))
        backup_root = self.base_dir / "data" / "config_backups"
        info = save_inbox_dir_to_config(cfg_path, stored, backup_root=backup_root)

        previous = self.default_inbox
        self.cfg["inbox_dir"] = stored
        self.default_inbox = p
        self.allowed_roots.add(p)
        self.allowed_write_roots.add(p)
        return {
            "inbox_dir": str(p),
            "stored": stored,
            "previous": str(previous),
            "created": created,
            "config_path": str(cfg_path),
            "backup": info.get("backup"),
            "changed": previous.resolve() != p,
        }

    # ---------- Worker 后台线程管理 ----------
    def _persist_worker_opts(self, changed: dict[str, Any]) -> None:
        """把运行设置写回 config.yaml，下次启动工作台沿用（失败只记日志，不影响热更新）。"""
        keys = ("workers", "browser_mode", "dry_run_override", "hold_seconds")
        payload = {k: changed[k] for k in keys if k in changed}
        if not payload:
            return
        cfg_path = Path(self.cfg.get("_config_path") or (self.base_dir / "config.yaml"))
        backup_root = self.base_dir / "data" / "config_backups"
        try:
            info = save_worker_opts_to_config(cfg_path, payload, backup_root=backup_root)
        except Exception as e:
            bus.log(f"[运行设置写入配置失败] {e}", level="error")
            return
        if not info.get("changed"):
            return
        # 同步内存中的配置快照，保证后续读取一致
        if "workers" in payload:
            self.cfg.setdefault("queue", {})["workers"] = int(payload["workers"])
        if "browser_mode" in payload:
            self.cfg.setdefault("browser", {})["mode"] = str(payload["browser_mode"])
        for k in ("dry_run_override", "hold_seconds"):
            if k in payload:
                self.cfg.setdefault("web", {})[k] = payload[k]
        bus.log(f"[运行设置已写入配置] {info.get('written')}（下次启动工作台沿用）")

    def worker_status(self) -> dict[str, Any]:
        with self._worker_lock:
            alive = self._worker_thread is not None and self._worker_thread.is_alive()
            opts = dict(self.worker_opts)
            if alive and self._worker is not None:
                opts.update(self._worker.snapshot_opts())
            return {"running": alive, "opts": opts}

    def update_worker_opts(self, opts: dict[str, Any]) -> dict[str, Any]:
        """热更新 Worker 参数：运行中直接在线修改，未运行则保存为下次启动参数。"""
        with self._worker_lock:
            for k in ("workers", "browser_mode", "hold_seconds"):
                if k in opts and opts[k] is not None:
                    self.worker_opts[k] = opts[k]
            if "dry_run_override" in opts:
                self.worker_opts["dry_run_override"] = opts["dry_run_override"]
            if "headless" in opts and opts["headless"] is not None:
                self.worker_opts["headless"] = bool(opts["headless"])
            # 持久化到 config.yaml（dry_run_override 显式传 None 也要写回）
            changed = {
                k: self.worker_opts[k]
                for k in ("workers", "browser_mode", "dry_run_override", "hold_seconds")
                if k in opts and (k == "dry_run_override" or opts[k] is not None)
            }
            if changed:
                self._persist_worker_opts(changed)

            alive = self._worker_thread is not None and self._worker_thread.is_alive()
            if alive and self._worker is not None:
                res = self._worker.update_options(opts)
                self.worker_opts.update(res["opts"])
                return {"ok": True, "applied_live": True, **res}
            return {
                "ok": True,
                "applied_live": False,
                "opts": dict(self.worker_opts),
                "notes": {"all": "Worker 未在运行，参数已保存并写入配置，下次启动时生效"},
            }

    def start_worker(self, opts: dict[str, Any]) -> bool:
        with self._worker_lock:
            if self._worker_thread is not None and self._worker_thread.is_alive():
                return False
            merged = {**self.worker_opts, **{k: v for k, v in opts.items() if v is not None}}
            # dry_run_override 允许显式传 None，所以单独处理 key 存在的情况
            if "dry_run_override" in opts:
                merged["dry_run_override"] = opts["dry_run_override"]
            if "headless" in opts:
                merged["headless"] = bool(opts["headless"])
            if opts.get("browser_mode"):
                merged["browser_mode"] = normalize_browser_mode(opts["browser_mode"])
            self.worker_opts = merged
            # 启动参数同样写回配置，下次启动沿用
            self._persist_worker_opts({
                k: merged[k] for k in ("workers", "browser_mode", "dry_run_override", "hold_seconds")
            })

            stop_event = threading.Event()
            worker = Worker(
                self.cfg,
                self.plugins,
                self.queue,
                headless=bool(merged["headless"]),
                browser_mode=merged.get("browser_mode"),
                dry_run_override=merged["dry_run_override"],
                hold_seconds=float(merged["hold_seconds"] or 0),
                workers=int(merged["workers"] or 1),
                stop_event=stop_event,
            )
            self._worker = worker
            mode = opts.get("mode", "daemon")

            def run_target():
                bus.publish("worker_state", {"running": True, "mode": mode})
                bmode_label = "线上（窗口最小化）" if worker.browser_mode == "online" else "开发（窗口最大化）"
                bus.log(f"后台 Worker 已启动（模式: {'持续守护' if mode == 'daemon' else '跑一轮'}，workers={worker.workers}，窗口: {bmode_label}）")
                try:
                    if mode == "once":
                        n = worker.run_once()
                        bus.log(f"跑一轮完成，本次处理 {n} 个任务")
                    else:
                        worker.run_forever(poll_interval=5.0)
                except Exception as e:
                    bus.log(f"Worker 异常退出: {e}", level="error")
                finally:
                    bus.publish("worker_state", {"running": False})
                    bus.log("后台 Worker 已停止")

            t = threading.Thread(target=run_target, name="web-worker", daemon=True)
            self._worker_thread = t
            t.start()
            return True

    def stop_worker(self) -> bool:
        with self._worker_lock:
            if self._worker is not None and self._worker_thread is not None and self._worker_thread.is_alive():
                self._worker.stop()
                bus.log("已发送停止指令（正在执行的任务会在当前步骤后退出浏览器并收尾）...")
                return True
            return False

    # ---------- 账号登录与实时状态同步 ----------
    def _set_account_status(self, name: str, ok: bool, event_state: str = "checked", source: str = "check") -> None:
        with self._login_guard:
            self.account_logged_in[name] = bool(ok)
            self.account_login_checked_at[name] = time.time()
        bus.publish("account_login", {"account": name, "state": event_state, "logged_in": bool(ok), "source": source})

    def _worker_busy_accounts(self) -> set[str]:
        busy: set[str] = set()
        try:
            for row in self.queue.list(limit=100):
                if row.get("status") != "running":
                    continue
                try:
                    aname, _ = resolve_account_for_platform(self.cfg, row["platform"], row.get("account") or None)
                    busy.add(aname)
                except Exception:
                    continue
        except Exception:
            pass
        return busy

    def start_login(self, account_name: str, timeout: int = 300) -> tuple[bool, str]:
        acfg = (self.cfg.get("accounts") or {}).get(account_name)
        if not acfg:
            return False, f"配置中不存在账号 '{account_name}'"
        if account_name in self._worker_busy_accounts():
            return False, f"Worker 正在使用账号 '{account_name}' 执行任务，请等任务结束或停止 Worker 后再扫码"

        # 若后台检测刚启动（几秒内完成），稍等它释放档案锁再开扫码窗口，避免冲突
        deadline_wait = time.time() + 12
        while True:
            with self._login_guard:
                checking = account_name in self._check_running
            if not checking or time.time() > deadline_wait:
                break
            time.sleep(0.3)

        with self._login_guard:
            if account_name in self._login_running:
                return False, f"账号 '{account_name}' 已在登录流程中"
            if account_name in self._check_running:
                return False, f"账号 '{account_name}' 正在检测登录态，请几秒后再试"
            self._login_running.add(account_name)

        platform = acfg["platform"]
        plugin = self.plugins.get(platform)
        if not plugin:
            with self._login_guard:
                self._login_running.discard(account_name)
            return False, f"未找到平台插件: {platform}"

        profile = account_profile_dir(self.cfg, account_name, acfg)

        def do_login():
            bus.publish("account_login", {"account": account_name, "state": "logging_in"})
            bus.log(f"[账号 {account_name}] 正在打开浏览器，请在弹出窗口中扫码登录 {platform} ...")
            try:
                with persistent_context(profile, headless=False, channel=(self.cfg.get("browser") or {}).get("channel", "chrome")) as context:
                    page = context.pages[0] if context.pages else context.new_page()
                    ok = plugin.login(context, page, timeout_seconds=timeout)
                self._set_account_status(account_name, bool(ok), event_state="success" if ok else "failed", source="login")
                bus.log(f"[账号 {account_name}] {'登录成功，登录态已保存' if ok else '扫码未完成（窗口关闭或超时）'}", level="success" if ok else "warn")
            except Exception as e:
                bus.publish("account_login", {"account": account_name, "state": "failed"})
                bus.log(f"[账号 {account_name}] 登录流程异常: {e}", level="error")
            finally:
                with self._login_guard:
                    self._login_running.discard(account_name)

        threading.Thread(target=do_login, name=f"login-{account_name}", daemon=True).start()
        return True, "登录窗口已启动，请在浏览器窗口中扫码"

    def check_accounts_async(self, manual: bool = False) -> tuple[bool, str]:
        all_names = list((self.cfg.get("accounts") or {}).keys())
        with self._login_guard:
            targets = [n for n in all_names if n not in self._login_running and n not in self._check_running]
        busy = self._worker_busy_accounts()
        skipped_busy = [n for n in targets if n in busy]
        targets = [n for n in targets if n not in busy]

        valid_targets = []
        with self._login_guard:
            for n in targets:
                if n not in self._login_running and n not in self._check_running:
                    self._check_running.add(n)
                    valid_targets.append(n)
        targets = valid_targets
        if not targets:
            if skipped_busy:
                return False, "任务正在使用该账号浏览器档案，登录态将由 Worker 实时同步"
            return False, "账号正在登录或检测中，请稍候"

        def run_check():
            try:
                for name in targets:
                    if self._login_sync_stop.is_set():
                        break
                    with self._login_guard:
                        if name in self._login_running:
                            self._check_running.discard(name)
                            continue
                    if name in self._worker_busy_accounts():
                        with self._login_guard:
                            self._check_running.discard(name)
                        continue
                    acfg = (self.cfg.get("accounts") or {}).get(name, {})
                    plugin = self.plugins.get(acfg.get("platform", ""))
                    if not plugin:
                        with self._login_guard:
                            self._check_running.discard(name)
                        continue
                    profile = account_profile_dir(self.cfg, name, acfg)
                    ok: bool | None = None
                    try:
                        with persistent_context(profile, headless=True, channel=(self.cfg.get("browser") or {}).get("channel", "chrome")) as context:
                            page = context.pages[0] if context.pages else context.new_page()
                            ok = bool(plugin.is_logged_in(context, page))
                    except Exception as e:
                        if manual:
                            bus.log(f"检测账号 {name} 登录态失败（浏览器档案可能被占用）: {str(e)[:120]}", level="warn")
                    finally:
                        with self._login_guard:
                            self._check_running.discard(name)
                    if ok is not None:
                        prev = self.account_logged_in.get(name)
                        self._set_account_status(name, ok, event_state="checked", source="manual" if manual else "auto")
                        if prev is not None and prev != ok:
                            bus.log(f"[账号 {name}] 登录态变为：{'已登录' if ok else '未登录或已失效'}", level="success" if ok else "warn")
            finally:
                with self._login_guard:
                    for n in targets:
                        self._check_running.discard(n)

        threading.Thread(target=run_check, name="check-accounts", daemon=True).start()
        if skipped_busy:
            return True, f"正在检测空闲账号，{len(skipped_busy)} 个执行中账号将由 Worker 同步登录态"
        return True, "正在后台检测登录态..."

    def start_login_sync_loop(self) -> None:
        if self._login_sync_thread is not None and self._login_sync_thread.is_alive():
            return
        self._login_sync_stop.clear()

        def bus_listener():
            # 接收 Worker / 登录线程发布的登录态事件，实时写回共享状态
            with bus.subscribe() as q:
                while not self._login_sync_stop.is_set():
                    try:
                        ev = q.get(timeout=1.0)
                    except pyqueue.Empty:
                        continue
                    if ev.get("type") != "account_login":
                        continue
                    d = ev.get("data") or {}
                    name = d.get("account")
                    if not name or name not in (self.cfg.get("accounts") or {}):
                        continue
                    if isinstance(d.get("logged_in"), bool):
                        with self._login_guard:
                            self.account_logged_in[name] = bool(d["logged_in"])
                            self.account_login_checked_at[name] = float(ev.get("ts") or time.time())

        def sync_loop():
            last_started = 0.0
            while not self._login_sync_stop.is_set():
                now = time.time()
                if now - last_started >= self.login_check_interval:
                    last_started = now
                    self.check_accounts_async(manual=False)
                self._login_sync_stop.wait(min(5.0, max(1.0, self.login_check_interval / 4)))

        self._login_sync_thread = threading.Thread(target=sync_loop, name="login-sync-loop", daemon=True)
        self._login_sync_thread.start()
        threading.Thread(target=bus_listener, name="login-bus-listener", daemon=True).start()

    def stop_login_sync(self) -> None:
        self._login_sync_stop.set()


class EnqueueItem(BaseModel):
    video_path: str
    cover_path: str | None = None
    title: str
    description: str = ""
    tags: list[str] = []
    extra: dict[str, Any] = {}
    platforms: list[str] | None = None
    dry_run: bool = False
    platform_overrides: dict[str, dict[str, Any]] = {}


class EnqueueRequest(BaseModel):
    items: list[EnqueueItem]
    force: bool = False


class PrecheckRequest(BaseModel):
    items: list[EnqueueItem]
    force: bool = False


class SaveYamlItem(BaseModel):
    video_path: str
    fields: dict[str, Any] = {}


class SaveYamlRequest(BaseModel):
    items: list[SaveYamlItem]


class WorkerConfigRequest(BaseModel):
    workers: int | None = None
    headless: bool | None = None
    browser_mode: str | None = None
    dry_run_override: bool | None = None
    hold_seconds: float | None = None


class TaskUpdateRequest(BaseModel):
    id: int
    title: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    cover_path: str | None = None
    extra_updates: dict[str, Any] = {}
    clear_extra_keys: list[str] = []
    dry_run: bool | None = None
    requeue: bool = False


class TaskDeleteRequest(BaseModel):
    ids: list[int] = []


class WorkerStartRequest(BaseModel):
    mode: str = "daemon"
    workers: int | None = None
    headless: bool | None = None
    browser_mode: str | None = None
    dry_run_override: bool | None = None
    hold_seconds: float | None = None


class IdsRequest(BaseModel):
    ids: list[int] = []
    all_failed: bool = False


class InboxDirRequest(BaseModel):
    dir: str


class PickFolderRequest(BaseModel):
    initial: str | None = None


def create_app(config_path: str | None = None) -> FastAPI:
    ensure_stdio_redirect(load_config(config_path))
    state = WebState(config_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        state.start_login_sync_loop()
        state.live_hub.start()
        yield
        state.stop_login_sync()
        state.live_hub.stop()
        state.stop_worker()
        state.queue.close()

    app = FastAPI(title="视频发布工作台", lifespan=lifespan)
    app.state.publisher = state

    @app.get("/")
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/picker")
    def material_picker():
        """素材选择器（工作台「上传素材」弹窗内嵌页，也可单独打开）。"""
        return FileResponse(STATIC_DIR / "material_picker.html")

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/api/state")
    def get_state(limit: int = 200):
        with state._login_guard:
            logging_in = set(state._login_running)
            checking = set(state._check_running)
        accounts = []
        for name, acfg in (state.cfg.get("accounts") or {}).items():
            accounts.append({
                "name": name,
                "platform": acfg.get("platform"),
                "logged_in": state.account_logged_in.get(name),
                "logging_in": name in logging_in,
                "checking": name in checking,
                "checked_at": state.account_login_checked_at.get(name),
            })
        tasks_out = []
        for row in state.queue.list(limit=limit):
            d = dict(row)
            try:
                d["tags"] = json.loads(d.get("tags") or "[]")
            except Exception:
                d["tags"] = []
            try:
                d["extra"] = json.loads(d.get("extra") or "{}")
            except Exception:
                d["extra"] = {}
            tasks_out.append(d)
        return {
            "counts": state.queue.counts(),
            "tasks": tasks_out,
            "worker": state.worker_status(),
            "accounts": accounts,
            "plugins": [{"name": p.name, "display_name": p.display_name} for p in state.plugins.values()],
            "inbox_dir": str(state.default_inbox),
            "scan_recursive": bool(state.cfg.get("scan_recursive", True)),
            "default_platforms": sorted({v.get("platform") for v in (state.cfg.get("accounts") or {}).values()}),
            "live_streams": state.live_hub.status(),
        }

    @app.get("/api/live/status")
    def live_status():
        return {"streams": state.live_hub.status()}

    @app.get("/api/live/mjpg/{task_id}")
    def live_mjpg(task_id: int, q_preset: str | None = None, q: str | None = None):
        def header(mime: str) -> bytes:
            return f"--liveframe\r\nContent-Type: {mime}\r\nCache-Control: no-cache\r\n\r\n".encode("ascii")

        quality = q_preset or q

        def stream():
            sub_q, st = state.live_hub.subscribe(task_id, quality)
            if sub_q is None or st is None:
                return
            try:
                if st.latest:
                    yield header(st.latest[1]) + st.latest[0] + b"\r\n"
                while True:
                    try:
                        item = sub_q.get(timeout=2.5)
                    except pyqueue.Empty:
                        item = st.latest
                        if item is None:
                            if not st.is_running():
                                break
                            continue
                    if item is None:
                        break
                    yield header(item[1]) + item[0] + b"\r\n"
            finally:
                state.live_hub.unsubscribe(task_id, sub_q)

        return StreamingResponse(stream(), media_type="multipart/x-mixed-replace; boundary=liveframe", headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Connection": "close",
            "X-Accel-Buffering": "no",
        })

    @app.get("/api/media")
    def media(path: str, range_header: str | None = Header(default=None, alias="Range")):
        target = Path(path)
        if not state.is_media_allowed(target):
            raise HTTPException(status_code=403, detail="该文件不在允许预览的目录范围内")
        size = target.stat().st_size
        ctype = _guess_mime(target)
        base_headers = {"Accept-Ranges": "bytes", "Cache-Control": "no-cache"}

        def iter_range(start: int, end: int):
            with open(target, "rb") as f:
                f.seek(start)
                remaining = end - start + 1
                while remaining > 0:
                    chunk = f.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk

        if range_header and range_header.startswith("bytes="):
            spec = range_header[6:].split(",")[0].strip()
            s_part, _, e_part = spec.partition("-")
            try:
                if s_part == "" and e_part:
                    length = int(e_part)
                    start = max(0, size - length)
                    end = size - 1
                else:
                    start = int(s_part)
                    end = min(size - 1, int(e_part)) if e_part else size - 1
            except ValueError:
                start, end = 0, size - 1
            if start >= size or start > end:
                return JSONResponse(status_code=416, content={"detail": "Range Not Satisfiable"}, headers={"Content-Range": f"bytes */{size}"})
            headers = {**base_headers, "Content-Range": f"bytes {start}-{end}/{size}", "Content-Length": str(end - start + 1)}
            return StreamingResponse(iter_range(start, end), status_code=206, media_type=ctype, headers=headers)

        headers = {**base_headers, "Content-Length": str(size)}
        return StreamingResponse(iter_range(0, size - 1), status_code=200, media_type=ctype, headers=headers)

    @app.get("/api/scan")
    def scan_dir(dir: str | None = None, recursive: bool | None = None):
        folder = Path(dir).expanduser() if dir else state.default_inbox
        if not folder.is_absolute():
            folder = resolve_from_base(state.cfg, folder)
        rec = bool(state.cfg.get("scan_recursive", True)) if recursive is None else bool(recursive)
        try:
            assets = scan_directory(folder, recursive=rec, cfg=state.cfg)
        except Exception as e:
            raise HTTPException(status_code=400, detail=str(e))
        state.allowed_roots.add(folder.resolve())
        state.allowed_write_roots.add(folder.resolve())
        items = []
        for a in assets:
            cover_previews: list[dict[str, Any]] = []
            seen_pairs: set[tuple[str, str]] = set()

            def _add_cover(label: str, p: str | Path | None, slot: str = "cover") -> None:
                if not p:
                    return
                rp = Path(p).resolve()
                if not rp.is_file():
                    return
                sp = str(rp)
                key = (label, sp)
                if key in seen_pairs:
                    return
                seen_pairs.add(key)
                state.allowed_roots.add(rp)
                cover_previews.append({
                    "label": label,
                    "slot": slot,
                    "path": sp,
                    "name": rp.name,
                    "url": f"/api/media?path={_url_quote(sp)}",
                })

            _add_cover("默认封面", a.cover_path, "cover")
            for plat in sorted(state.plugins.keys()):
                try:
                    built = build_task_for_platform(a, plat, "", state.cfg, dry_run=True)
                except Exception:
                    continue
                if built.get("skip"):
                    continue
                ex = built.get("extra") or {}
                c_main = built.get("cover_path")
                c43 = ex.get("cover_43")
                c169 = ex.get("cover_169")
                c34 = ex.get("cover_34")
                if plat == "douyin":
                    if c43 or c34:
                        _add_cover("douyin · 4:3", c43 or c_main, "cover_43")
                        _add_cover("douyin · 3:4", c34 or c_main, "cover_34")
                    elif c_main:
                        _add_cover("douyin 封面", c_main, "cover")
                elif c43:
                    _add_cover(f"{plat} · 16:9", c169 or c_main, "cover_169")
                    _add_cover(f"{plat} · 4:3", c43, "cover_43")
                elif c_main:
                    _add_cover(f"{plat} 封面", c_main, "cover")
                    if c169 and Path(str(c169)).resolve() != Path(str(c_main)).resolve():
                        _add_cover(f"{plat} · 16:9", c169, "cover_169")

            items.append({
                "video_path": str(a.video_path),
                "video_name": a.video_path.name,
                "display_name": (f"{a.rel_dir}/{a.video_path.name}" if a.rel_dir != "." else a.video_path.name),
                "rel_dir": a.rel_dir,
                "meta_sources": a.meta_sources,
                "stem": a.stem,
                "cover_path": str(a.cover_path) if a.cover_path else None,
                "cover_name": a.cover_path.name if a.cover_path else None,
                "cover_previews": cover_previews,
                "title": a.meta.get("title", a.stem),
                "description": a.meta.get("description", "") or "",
                "tags": a.meta.get("tags", []) or [],
                "meta": a.meta,
                "warnings": a.warnings,
                "video_url": f"/api/media?path={_url_quote(str(a.video_path))}",
                "cover_url": f"/api/media?path={_url_quote(str(a.cover_path))}" if a.cover_path else "",
            })
        return {"dir": str(folder.resolve()), "items": items}

    @app.post("/api/upload")
    async def upload_file(request: Request, filename: str):
        safe_name = Path(filename).name
        if not re.search(r"\.(mp4|mov|m4v|mkv|avi|flv|webm|ts|jpg|jpeg|png|webp|yaml|yml|json)$", safe_name, re.I):
            raise HTTPException(status_code=400, detail=f"不支持的文件类型: {safe_name}")
        dest_dir = state.default_inbox.resolve()
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / safe_name
        # 重名时自动加序号避免覆盖已有素材
        counter = 1
        while dest.exists():
            dest = dest_dir / f"{dest.stem}_{counter}{dest.suffix}"
            counter += 1
        with open(dest, "wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
        bus.log(f"素材已上传到素材目录: {dest.name}")
        return {"saved": str(dest), "name": dest.name}

    @app.post("/api/assets/cover")
    async def upload_asset_cover(request: Request, video_path: str, filename: str, slot: str = "cover"):
        """更换封面：图片保存到视频同目录（重名自动加序号不覆盖），对应封面槽位写入该视频的同名 YAML（原 YAML 自动备份）。"""
        vp = Path(video_path)
        if not vp.is_file():
            raise HTTPException(status_code=404, detail=f"视频不存在: {vp}")
        if not state.is_yaml_write_allowed(vp):
            raise HTTPException(status_code=403, detail="路径不在已授权目录范围内（请先通过扫描目录加载后再更换封面）")
        slot = (slot or "cover").strip()
        platform = None
        if slot.startswith("platform:"):
            platform = slot.split(":", 1)[1].strip()
            if platform not in state.plugins:
                raise HTTPException(status_code=400, detail=f"未知平台: {platform}")
        elif slot not in ("cover", "cover_43", "cover_169", "cover_34"):
            raise HTTPException(status_code=400, detail=f"不支持的封面槽位: {slot}")
        safe_name = Path(filename).name
        if not re.search(r"\.(jpg|jpeg|png|webp)$", safe_name, re.I):
            raise HTTPException(status_code=400, detail=f"封面仅支持 jpg / jpeg / png / webp 图片: {safe_name}")

        dest_dir = vp.resolve().parent
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / safe_name
        counter = 1
        while dest.exists():
            dest = dest_dir / f"{dest.stem}_{counter}{dest.suffix}"
            counter += 1
        with open(dest, "wb") as f:
            async for chunk in request.stream():
                f.write(chunk)

        # WebP 封面自动转为 PNG（平台对 WebP 兼容性不稳定），转换失败则清理已写入的临时文件
        converted_from = None
        try:
            converted = await run_in_threadpool(convert_webp_cover_to_png, dest)
        except HTTPException:
            try:
                dest.unlink()
            except OSError:
                pass
            raise
        if converted is not None:
            converted_from = dest.name
            try:
                dest.unlink()
            except OSError:
                pass
            dest = converted

        fields: dict[str, Any] = {slot: str(dest)} if platform is None else {"platforms": {platform: {"cover": str(dest)}}}
        try:
            saved = save_asset_sidecar(vp, fields, backup_root=state.base_dir / "data" / "yaml_backups")
        except Exception as e:
            try:
                dest.unlink()
            except OSError:
                pass
            raise HTTPException(status_code=500, detail=f"写入同名 YAML 失败: {e}")

        slot_label = {"cover": "主封面", "cover_43": "4:3 封面", "cover_34": "3:4 封面", "cover_169": "16:9 封面"}.get(slot, f"{platform} 专属封面")
        conv_note = f"（{converted_from} 为 WebP，已转为 PNG）" if converted_from else ""
        bus.log(f"已更换封面（{slot_label}）: {vp.name} → {dest.name}{conv_note}（已写入同名 YAML，原文件已备份）")
        return {
            "ok": True,
            "video_path": str(vp),
            "slot": slot,
            "saved": str(dest),
            "name": dest.name,
            "converted_from": converted_from,
            "yaml_path": saved.get("yaml_path"),
            "created": bool(saved.get("created")),
            "fields": saved.get("fields") or [],
        }

    pick_lock = threading.Lock()

    @app.post("/api/config/inbox_dir")
    def set_inbox_dir(req: InboxDirRequest):
        """选择/指定素材文件夹后写入 config.yaml 的 inbox_dir，并即时切换上传与默认扫描目录。"""
        try:
            res = state.set_inbox_dir(req.dir)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"写入配置失败: {e}")
        bus.log(
            f"素材目录已写入 config.yaml：{res['inbox_dir']}"
            + ("（新建文件夹）" if res.get("created") else "")
            + (f"，原配置备份: {Path(res['backup']).name}" if res.get("backup") else "")
        )
        return {"ok": True, **res}

    @app.post("/api/fs/pick_folder")
    def pick_folder(req: PickFolderRequest):
        """在服务器本机弹出系统文件夹选择框，返回所选文件夹的绝对路径（不直接写配置）。"""
        if not pick_lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="已有一个文件夹选择窗口在等待操作，请先完成或关闭它")
        try:
            initial = (req.initial or "").strip() or str(state.default_inbox)
            try:
                path = pick_folder_native(initial)
            except PickerCancelled as e:
                return {"ok": True, "cancelled": True, "message": str(e)}
            except PickerUnavailable as e:
                raise HTTPException(status_code=501, detail=str(e))
            return {"ok": True, "cancelled": False, "path": path}
        finally:
            pick_lock.release()

    default_platforms = lambda: sorted({v.get("platform") for v in (state.cfg.get("accounts") or {}).values()})

    def _prepare_platform_task(
        item: EnqueueItem, platform: str, force: bool, dry_override: bool | None
    ) -> tuple[str, PublishTask | None, str, list[str], bool]:
        """返回 (status, task, reason, warnings, effective_dry_run)。status ∈ ok/skip/error。"""
        plat_ov = (item.platform_overrides or {}).get(platform, {}) or {}
        target_acc = plat_ov.get("account")
        try:
            acc_name, _ = resolve_account_for_platform(state.cfg, platform, target_acc or None)
        except Exception as e:
            return "error", None, str(e), [], False

        extra_meta = dict(item.extra or {})
        extra_meta.update({k: v for k, v in plat_ov.items() if k not in ("title", "tags", "account", "cover", "enabled")})
        meta = {
            "title": item.title,
            "description": item.description,
            "tags": item.tags,
            **extra_meta,
        }
        asset = ScannedAsset(
            video_path=Path(item.video_path),
            stem=Path(item.video_path).stem,
            cover_path=Path(item.cover_path) if item.cover_path else None,
            meta=meta,
        )
        if plat_ov.get("enabled") is False:
            return "skip", None, f"配置跳过平台 {platform}", [], False

        item_dry = bool(item.dry_run)
        built = build_task_for_platform(
            asset, platform, acc_name, state.cfg, dry_run=item_dry, title_override=plat_ov.get("title")
        )
        if built.get("skip"):
            return "skip", None, f"配置跳过平台 {platform}", [], False

        if plat_ov.get("tags"):
            merged_tags = list(built["tags"])
            for t in plat_ov["tags"]:
                if t not in merged_tags:
                    merged_tags.append(t)
            built["tags"] = merged_tags
        for k, v in plat_ov.items():
            if k not in ("title", "tags", "account", "enabled") and v not in (None, ""):
                if k in ("cover_43", "cover_169", "cover_34") and v:
                    cp = Path(str(v))
                    v = str(cp.resolve() if cp.is_absolute() else (Path(item.video_path).parent / cp).resolve())
                built["extra"][k] = v
        if plat_ov.get("cover"):
            cp = Path(str(plat_ov["cover"]))
            built["cover_path"] = str(cp.resolve() if cp.is_absolute() else (Path(item.video_path).parent / cp).resolve())

        task = PublishTask(**built)
        warnings: list[str] = []
        if not Path(task.video_path).is_file():
            return "error", None, f"视频文件不存在: {task.video_path}", warnings, False
        if not task.cover_path:
            warnings.append("未配置封面，将使用平台自动截帧")
        elif not Path(task.cover_path).is_file():
            return "error", None, f"封面文件不存在: {task.cover_path}", warnings, False

        plugin = state.plugins.get(platform)
        problems = plugin.validate(task) if plugin else [f"未知插件 {platform}"]
        if platform == "douyin" and len(task.title.strip()) > 30:
            warnings.append(f"抖音标题当前 {len(task.title.strip())} 字，超过 30 字将自动截断")
        if not task.account or acc_name not in (state.cfg.get("accounts") or {}):
            pass
        else:
            login_state = state.account_logged_in.get(acc_name)
            if login_state is False:
                warnings.append(f"账号 {acc_name} 当前登录态失效/未登录，执行前请先扫码登录")

        if problems:
            return "error", None, "; ".join(problems), warnings, False
        if not force and state.queue.has_active(task.platform, task.account, task.video_path):
            return "skip", task, "已在队列中或已成功发布（入队去重）", warnings, False

        effective_dry = dry_override if dry_override is not None else item_dry
        return "ok", task, "", warnings, effective_dry

    @app.post("/api/enqueue")
    def enqueue_items(req: EnqueueRequest):
        max_attempts = int((state.cfg.get("queue") or {}).get("max_attempts", 2))
        created: list[int] = []
        skipped: list[str] = []
        rejected: list[str] = []
        dry_override = state.worker_status()["opts"].get("dry_run_override")

        for item in req.items:
            platforms = item.platforms if item.platforms is not None else default_platforms()
            if not platforms:
                rejected.append(f"{item.title}: 未勾选任何目标平台")
            for platform in platforms:
                status, task, reason, _warns, _eff_dry = _prepare_platform_task(item, platform, req.force, dry_override)
                if status == "ok" and task is not None:
                    created.append(state.queue.enqueue(task, max_attempts=max_attempts))
                elif status == "skip":
                    skipped.append(f"{item.title} [{platform}] {reason}")
                else:
                    rejected.append(f"{item.title} [{platform}]: {reason}")

        bus.log(f"Web 入队完成：新增 {len(created)} 个，去重跳过 {len(skipped)} 个，校验拒绝 {len(rejected)} 个")
        return {"created": created, "skipped": skipped, "rejected": rejected}

    @app.post("/api/precheck")
    def precheck_items(req: PrecheckRequest):
        dry_override = state.worker_status()["opts"].get("dry_run_override")
        results = []
        ok_count = skip_count = err_count = real_now = 0
        for item in req.items:
            platforms = item.platforms if item.platforms is not None else default_platforms()
            for platform in platforms:
                status, task, reason, warns, eff_dry = _prepare_platform_task(item, platform, req.force, dry_override)
                if status == "ok":
                    ok_count += 1
                    if not eff_dry:
                        real_now += 1
                elif status == "skip":
                    skip_count += 1
                else:
                    err_count += 1
                results.append({
                    "video_path": item.video_path,
                    "platform": platform,
                    "account": task.account if task else "",
                    "title": task.title if task else item.title,
                    "status": status,
                    "reason": reason,
                    "warnings": warns,
                    "task_dry_run": bool(item.dry_run),
                    "effective_dry_run": eff_dry,
                    "worker_override": dry_override,
                    "cover_path": task.cover_path if task else item.cover_path,
                    "tags": task.tags if task else item.tags,
                })
        return {
            "items": results,
            "summary": {
                "total": len(results), "ok": ok_count, "skip": skip_count,
                "error": err_count, "real_publish_now": real_now, "worker_override": dry_override,
            },
        }

    @app.post("/api/assets/save_yaml")
    def save_yaml(req: SaveYamlRequest):
        if not req.items:
            raise HTTPException(status_code=400, detail="没有需要保存的素材")
        backup_root = state.base_dir / "data" / "yaml_backups"
        saved: list[dict[str, Any]] = []
        errors: list[str] = []
        for it in req.items:
            vp = Path(it.video_path)
            if not state.is_yaml_write_allowed(vp):
                errors.append(f"{vp.name}: 路径不在已授权目录范围内（请先通过扫描目录加载后再保存）")
                continue
            try:
                saved.append(save_asset_sidecar(vp, it.fields or {}, backup_root=backup_root))
            except Exception as e:
                errors.append(f"{vp.name}: {e}")
        if saved:
            bus.log(f"已写回 YAML 配置 {len(saved)} 个文件（原文件已自动备份到 data/yaml_backups/）")
        return {"saved": saved, "errors": errors}

    @app.post("/api/worker/start")
    def worker_start(req: WorkerStartRequest):
        if req.mode not in ("daemon", "once"):
            raise HTTPException(status_code=400, detail="mode 必须是 daemon 或 once")
        ok = state.start_worker(req.model_dump())
        if not ok:
            return JSONResponse(status_code=409, content={"detail": "Worker 已在运行中"})
        return {"ok": True, "worker": state.worker_status()}

    @app.post("/api/worker/stop")
    def worker_stop():
        return {"ok": state.stop_worker(), "worker": state.worker_status()}

    @app.post("/api/worker/config")
    def worker_config(req: WorkerConfigRequest):
        opts = req.model_dump(exclude_unset=True)
        if opts.get("browser_mode") not in (None, "dev", "online"):
            raise HTTPException(status_code=400, detail="browser_mode 必须是 dev 或 online")
        if opts.get("workers") is not None and not (1 <= int(opts["workers"]) <= 8):
            raise HTTPException(status_code=400, detail="workers 并发数范围 1~8")
        return state.update_worker_opts(opts)

    @app.post("/api/tasks/retry")
    def tasks_retry(req: IdsRequest):
        n = state.queue.retry(ids=req.ids or None, all_failed=req.all_failed)
        bus.log(f"手动重试：重新入队 {n} 个任务")
        return {"ok": True, "count": n}

    @app.post("/api/tasks/cancel")
    def tasks_cancel(req: IdsRequest):
        n = state.queue.cancel(req.ids)
        bus.log(f"手动取消：{n} 个 pending 任务已取消")
        return {"ok": True, "count": n}

    @app.post("/api/tasks/update")
    def tasks_update(req: TaskUpdateRequest):
        row = state.queue.get(req.id)
        if not row:
            raise HTTPException(status_code=404, detail="任务不存在")
        if row["status"] == "running":
            raise HTTPException(status_code=400, detail="任务正在执行中，不能修改")

        try:
            parsed_extra = json.loads(row["extra"]) if isinstance(row.get("extra"), str) else row.get("extra")
        except Exception:
            parsed_extra = {}
        extra = dict(parsed_extra) if isinstance(parsed_extra, dict) else {}
        for k in (req.clear_extra_keys or []):
            extra.pop(k, None)
        for k, v in (req.extra_updates or {}).items():
            if v is None or v == "":
                extra.pop(k, None)
            else:
                extra[k] = v

        fields: dict[str, Any] = {"extra": extra}
        payload = req.model_dump(exclude_unset=True)
        for k in ("title", "description", "tags"):
            if k in payload and payload[k] is not None:
                fields[k] = payload[k]
        if "cover_path" in payload:
            fields["cover_path"] = payload["cover_path"] or None
        if "dry_run" in payload and payload["dry_run"] is not None:
            fields["dry_run"] = bool(payload["dry_run"])

        candidate = PublishTask(
            platform=row["platform"],
            video_path=row["video_path"],
            account=row["account"],
            title=str(fields.get("title", row["title"])),
            description=str(fields.get("description", row["description"])),
            tags=list(fields.get("tags", json.loads(row["tags"] or "[]"))),
            cover_path=fields.get("cover_path", row["cover_path"]),
            extra=extra,
            dry_run=bool(fields.get("dry_run", row["dry_run"])),
        )
        if not candidate.title.strip():
            raise HTTPException(status_code=400, detail="标题不能为空")
        plugin = state.plugins.get(row["platform"])
        problems = plugin.validate(candidate) if plugin else []
        if problems:
            raise HTTPException(status_code=400, detail="参数校验未通过：" + "; ".join(problems))

        ok, msg = state.queue.update_task(req.id, fields, requeue=bool(req.requeue))
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        bus.log(f"[任务 #{req.id}] {msg}")
        updated = dict(state.queue.get(req.id) or {})
        try:
            updated["tags"] = json.loads(updated.get("tags") or "[]")
            updated["extra"] = json.loads(updated.get("extra") or "{}")
        except Exception:
            pass
        return {"ok": True, "message": msg, "task": updated}

    @app.post("/api/tasks/delete")
    def tasks_delete(req: TaskDeleteRequest):
        if not req.ids:
            raise HTTPException(status_code=400, detail="未指定要删除的任务 ID")
        count, skipped = state.queue.delete_tasks(req.ids)
        bus.log(f"已删除 {count} 条历史任务记录（未触碰任何本地素材文件）" + (f"，{len(skipped)} 条执行中任务已跳过" if skipped else ""))
        return {"ok": True, "count": count, "skipped_running_ids": skipped}

    @app.post("/api/accounts/{account_name}/login")
    def account_login(account_name: str, timeout: int = 300):
        ok, msg = state.start_login(account_name, timeout)
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        return {"ok": True, "message": msg}

    @app.post("/api/accounts/check")
    def accounts_check():
        ok, msg = state.check_accounts_async(manual=True)
        return {"ok": ok, "message": msg}

    @app.get("/api/events")
    def sse_events():
        def stream():
            with bus.subscribe() as q:
                hello = json.dumps({"type": "hello", "data": {"logs": list(bus.log_history)[-500:]}}, ensure_ascii=False)
                yield f"data: {hello}\n\n"
                while True:
                    try:
                        ev = q.get(timeout=15)
                        yield f"data: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n"
                    except pyqueue.Empty:
                        yield ": heartbeat\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream", headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        })

    return app


def _url_quote(s: str) -> str:
    from urllib.parse import quote
    return quote(s, safe="")
