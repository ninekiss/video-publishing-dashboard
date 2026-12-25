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
)
from publisher.events import bus
from publisher.models import PublishTask
from publisher.plugins import discover_plugins, resolve_extra_plugin_dirs
from publisher.queue import TaskQueue, VALID_STATUSES
from publisher.scanner import ScannedAsset, build_task_for_platform, scan_directory
from publisher.worker import Worker
from publisher.web.live_stream import LiveStreamHub

STATIC_DIR = Path(__file__).resolve().parent / "static"

MIME_OVERRIDES = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime",
    ".webm": "video/webm", ".mkv": "video/x-matroska", ".flv": "video/x-flv",
    ".avi": "video/x-msvideo", ".ts": "video/mp2t",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".webp": "image/webp", ".gif": "image/gif",
}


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
        self._worker_lock = threading.Lock()
        self._worker: Worker | None = None
        self._worker_thread: threading.Thread | None = None
        self.worker_opts: dict[str, Any] = {
            "workers": int((self.cfg.get("queue") or {}).get("workers", 1)),
            "headless": False,
            "browser_mode": (self.cfg.get("browser") or {}).get("mode", "dev"),
            "dry_run_override": None,
            "hold_seconds": 0.0,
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

    # ---------- Worker 后台线程管理 ----------
    def worker_status(self) -> dict[str, Any]:
        with self._worker_lock:
            alive = self._worker_thread is not None and self._worker_thread.is_alive()
            return {"running": alive, "opts": dict(self.worker_opts)}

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
    platforms: list[str] = []
    dry_run: bool = False
    platform_overrides: dict[str, dict[str, Any]] = {}


class EnqueueRequest(BaseModel):
    items: list[EnqueueItem]
    force: bool = False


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


def create_app(config_path: str | None = None) -> FastAPI:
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

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/api/state")
    def get_state(limit: int = 80):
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
        return {
            "counts": state.queue.counts(),
            "tasks": state.queue.list(limit=limit),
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
        items = []
        for a in assets:
            cover_previews: list[dict[str, Any]] = []
            seen_pairs: set[tuple[str, str]] = set()

            def _add_cover(label: str, p: str | Path | None) -> None:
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
                    "path": sp,
                    "name": rp.name,
                    "url": f"/api/media?path={_url_quote(sp)}",
                })

            _add_cover("默认封面", a.cover_path)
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
                        _add_cover("douyin · 4:3", c43 or c_main)
                        _add_cover("douyin · 3:4", c34 or c_main)
                    elif c_main:
                        _add_cover("douyin 封面", c_main)
                elif c43:
                    _add_cover(f"{plat} · 16:9", c169 or c_main)
                    _add_cover(f"{plat} · 4:3", c43)
                elif c_main:
                    _add_cover(f"{plat} 封面", c_main)
                    if c169 and Path(str(c169)).resolve() != Path(str(c_main)).resolve():
                        _add_cover(f"{plat} · 16:9", c169)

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
        dest = dest_dir / safe_name
        # 重名时自动加序号避免覆盖已有素材
        counter = 1
        while dest.exists():
            dest = dest_dir / f"{dest.stem}_{counter}{dest.suffix}"
            counter += 1
        with open(dest, "wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
        bus.log(f"素材已上传到 inbox: {dest.name}")
        return {"saved": str(dest), "name": dest.name}

    @app.post("/api/enqueue")
    def enqueue_items(req: EnqueueRequest):
        max_attempts = int((state.cfg.get("queue") or {}).get("max_attempts", 2))
        created: list[int] = []
        skipped: list[str] = []
        rejected: list[str] = []

        for item in req.items:
            platforms = item.platforms or sorted({v.get("platform") for v in (state.cfg.get("accounts") or {}).values()})
            meta = {
                "title": item.title,
                "description": item.description,
                "tags": item.tags,
                **(item.extra or {}),
            }
            asset = ScannedAsset(
                video_path=Path(item.video_path),
                stem=Path(item.video_path).stem,
                cover_path=Path(item.cover_path) if item.cover_path else None,
                meta=meta,
            )
            for platform in platforms:
                plat_ov = (item.platform_overrides or {}).get(platform, {}) or {}
                target_acc = plat_ov.get("account")
                try:
                    acc_name, _ = resolve_account_for_platform(state.cfg, platform, target_acc or None)
                except Exception as e:
                    rejected.append(f"{item.title} [{platform}]: {e}")
                    continue
                built = build_task_for_platform(
                    asset, platform, acc_name, state.cfg, dry_run=item.dry_run, title_override=plat_ov.get("title")
                )
                if built.get("skip"):
                    continue
                # 平台独立 tags / extra 覆盖合并
                if "tags" in plat_ov and plat_ov["tags"]:
                    merged_tags = list(built["tags"])
                    for t in plat_ov["tags"]:
                        if t not in merged_tags:
                            merged_tags.append(t)
                    built["tags"] = merged_tags
                for k, v in plat_ov.items():
                    if k not in ("title", "tags", "account"):
                        if k in ("cover_43", "cover_169", "cover_34") and v:
                            cp = Path(str(v))
                            v = str(cp.resolve() if cp.is_absolute() else (Path(item.video_path).parent / cp).resolve())
                        built["extra"][k] = v
                if "cover" in plat_ov and plat_ov["cover"]:
                    cp = Path(str(plat_ov["cover"]))
                    built["cover_path"] = str(cp.resolve() if cp.is_absolute() else (Path(item.video_path).parent / cp).resolve())

                task = PublishTask(**built)
                plugin = state.plugins.get(platform)
                problems = plugin.validate(task) if plugin else [f"未知插件 {platform}"]
                if problems:
                    rejected.append(f"{item.title} [{platform}]: {'; '.join(problems)}")
                    continue
                if not req.force and state.queue.has_active(task.platform, task.account, task.video_path):
                    skipped.append(f"{item.title} [{platform}] 已在队列或已成功发布")
                    continue
                tid = state.queue.enqueue(task, max_attempts=max_attempts)
                created.append(tid)

        bus.log(f"Web 入队完成：新增 {len(created)} 个，去重跳过 {len(skipped)} 个，校验拒绝 {len(rejected)} 个")
        return {"created": created, "skipped": skipped, "rejected": rejected}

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
                hello = json.dumps({"type": "hello", "data": {"logs": list(bus.log_history)[-200:]}}, ensure_ascii=False)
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
