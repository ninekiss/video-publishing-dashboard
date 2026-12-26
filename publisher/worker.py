from __future__ import annotations

import socket
import threading
import time
import traceback
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime
from pathlib import Path
from typing import Any

from publisher.browser import normalize_browser_mode, persistent_context
from publisher.config import account_profile_dir, resolve_account_for_platform
from publisher.events import bus
from publisher.models import PublishOptions
from publisher.plugins import PlatformPlugin
from publisher.queue import TaskQueue, row_to_task


class NonRetryableError(Exception):
    pass


def _alloc_free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


class Worker:
    def __init__(
        self,
        cfg: dict[str, Any],
        plugins: dict[str, PlatformPlugin],
        queue: TaskQueue,
        headless: bool | None = None,
        browser_mode: str | None = None,
        dry_run_override: bool | None = None,
        hold_seconds: float = 0.0,
        workers: int = 1,
        stop_event: threading.Event | None = None,
    ):
        self.cfg = cfg
        self.plugins = plugins
        self.queue = queue
        bcfg = cfg.get("browser", {}) or {}
        self.headless = bcfg.get("headless", False) if headless is None else headless
        self.channel = bcfg.get("channel", "chrome")
        self.browser_mode = normalize_browser_mode(browser_mode or bcfg.get("mode", "dev"))
        self.dry_run_override = dry_run_override
        self.hold_seconds = hold_seconds
        self.workers = max(1, min(8, int(workers)))
        self._opts_lock = threading.RLock()
        self.stop_event = stop_event or threading.Event()
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        self.log_dir = Path(cfg["_base_dir"]) / "data" / "logs"
        self.screenshot_dir = Path(cfg["_base_dir"]) / "data" / "screenshots"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)

    def stop(self) -> None:
        self.stop_event.set()

    def snapshot_opts(self) -> dict[str, Any]:
        with self._opts_lock:
            return {
                "workers": self.workers,
                "browser_mode": self.browser_mode,
                "dry_run_override": self.dry_run_override,
                "hold_seconds": self.hold_seconds,
            }

    def update_options(self, opts: dict[str, Any]) -> dict[str, Any]:
        """热更新运行参数，不重启 Worker。返回各项生效时机说明。"""
        notes: dict[str, str] = {}
        with self._opts_lock:
            if "dry_run_override" in opts:
                self.dry_run_override = opts["dry_run_override"]
                if self.dry_run_override is True:
                    notes["dry_run_override"] = "演练保护已立即生效：下一个领取的任务起强制只演练（正在执行的任务保持原样）"
                elif self.dry_run_override is False:
                    notes["dry_run_override"] = "强制正式已立即生效：下一个领取的任务起强制真发（正在执行的任务保持原样）"
                else:
                    notes["dry_run_override"] = "已切回跟随任务自身演练/正式设置：下一个领取的任务起生效"
            if opts.get("browser_mode"):
                self.browser_mode = normalize_browser_mode(opts["browser_mode"])
                notes["browser_mode"] = f"窗口模式已改为 {self.browser_mode}：新打开的浏览器窗口生效（当前已打开的窗口不强制切换）"
            if opts.get("workers") is not None:
                self.workers = max(1, min(8, int(opts["workers"])))
                notes["workers"] = f"并发数已在线调整为 {self.workers}：调大立即补领，调小则跑完手头任务后自动收缩"
            if opts.get("hold_seconds") is not None:
                self.hold_seconds = max(0.0, float(opts["hold_seconds"]))
                notes["hold_seconds"] = "演练后窗口保留秒数将在下一个任务生效"
        for msg in notes.values():
            bus.log(f"[Worker 参数热更新] {msg}")
        bus.publish("worker_state", {"running": True, "opts_updated": True})
        return {"opts": self.snapshot_opts(), "notes": notes}

    def _account_lock(self, platform: str, account: str) -> threading.Lock:
        key = f"{platform}:{account}"
        with self._locks_guard:
            if key not in self._locks:
                self._locks[key] = threading.Lock()
            return self._locks[key]

    def run_once(self) -> int:
        done_count = 0
        # 线程池容量给足上限，实际同时在跑的任务数由 len(pending_futures) < self.workers 门控，
        # 这样运行中调大/调小 self.workers 都能在线生效而无需重建线程池。
        pool = ThreadPoolExecutor(max_workers=16)
        try:
            pending_futures: set = set()
            while not self.stop_event.is_set():
                target_workers = self.workers
                while len(pending_futures) < target_workers and not self.stop_event.is_set():
                    row = self.queue.claim_next()
                    if not row:
                        break
                    pending_futures.add(pool.submit(self._safe_execute, row["id"]))
                if not pending_futures:
                    break
                finished, pending_futures = wait(pending_futures, timeout=2.0, return_when=FIRST_COMPLETED)
                done_count += len(finished)
        finally:
            pool.shutdown(wait=True)
        return done_count

    def run_forever(self, poll_interval: float = 5.0, stop_after_idle: bool = False) -> None:
        idle_rounds = 0
        bus.publish("worker_state", {"running": True, "mode": "daemon"})
        try:
            while not self.stop_event.is_set():
                n = self.run_once()
                if self.stop_event.is_set():
                    break
                if n == 0:
                    idle_rounds += 1
                    if stop_after_idle and idle_rounds >= 2:
                        return
                    self.stop_event.wait(poll_interval)
                else:
                    idle_rounds = 0
        finally:
            bus.publish("worker_state", {"running": False})

    def _safe_execute(self, task_id: int) -> None:
        row = self.queue.get(task_id)
        if not row:
            return
        label = f"#{task_id} [{row['platform']}/{row['account']}] {row['title']}"
        print(f"[开始] {label}")
        bus.log(f"[开始] {label}", task_id=task_id)
        try:
            result = self._execute(row)
            self.queue.mark_success(task_id, result.message, result.url, result.screenshot)
            tag = "DRY-RUN 完成" if (result.data.get("dry_run")) else "发布成功"
            msg = f"[{tag}] {label} -> {result.message} {result.url}".rstrip()
            print(msg)
            bus.log(msg, task_id=task_id, level="success")
        except NonRetryableError as e:
            self.queue.mark_failure(task_id, str(e), retryable=False)
            print(f"[失败(不重试)] {label}: {e}")
            bus.log(f"[失败(不重试)] {label}: {e}", task_id=task_id, level="error")
        except Exception as e:
            err_text = f"{type(e).__name__}: {e}"
            log_file = self.log_dir / f"task_{task_id}_{datetime.now():%Y%m%d_%H%M%S}.log"
            log_file.write_text(traceback.format_exc(), encoding="utf-8")
            new_status = self.queue.mark_failure(
                task_id, err_text,
                retry_delay=float((self.cfg.get("queue") or {}).get("retry_delay_seconds", 60)),
                retryable=True,
            )
            state_cn = "将自动重试" if new_status == "pending" else "已标记失败"
            msg = f"[失败/{state_cn}] {label}: {err_text}（详情日志: {log_file}）"
            print(msg)
            bus.log(msg, task_id=task_id, level="error")
        bus.publish("task_finished", {"id": task_id})

    def _execute(self, row: dict[str, Any]):
        plugin = self.plugins.get(row["platform"])
        if not plugin:
            raise NonRetryableError(f"未找到平台插件: {row['platform']}，当前可用: {list(self.plugins)}")

        task = row_to_task(row)
        with self._opts_lock:
            dry_override = self.dry_run_override
            hold_seconds = self.hold_seconds
            browser_mode = self.browser_mode
        if dry_override is not None:
            task.dry_run = dry_override
        task_id = int(task.id or row["id"])

        last_shot_holder: dict[str, str] = {"path": ""}

        def on_progress(step: str, progress: int | None, shot: str | None) -> None:
            self.queue.update_progress(task_id, step, progress)
            if shot:
                last_shot_holder["path"] = shot
            bus.publish("task_progress", {
                "id": task_id,
                "step": step,
                "progress": progress,
                "screenshot": shot or "",
                "ts": time.time(),
            })

        options = PublishOptions(
            headless=self.headless,
            dry_run=task.dry_run,
            hold_seconds=hold_seconds,
            screenshot_dir=self.screenshot_dir,
            progress_cb=on_progress,
        )

        video = Path(task.video_path)
        if not video.is_file():
            raise NonRetryableError(f"视频文件不存在: {video}")
        if task.cover_path and not Path(task.cover_path).is_file():
            raise NonRetryableError(f"封面文件不存在: {task.cover_path}")

        problems = plugin.validate(task)
        if problems:
            raise NonRetryableError("参数校验未通过: " + "; ".join(problems))

        account_name, account_cfg = resolve_account_for_platform(self.cfg, task.platform, task.account or None)
        profile_dir = account_profile_dir(self.cfg, account_name, account_cfg)
        lock = self._account_lock(task.platform, account_name)
        with lock:
            cdp_port = _alloc_free_port()
            try:
                with persistent_context(
                    profile_dir, headless=options.headless, channel=self.channel,
                    mode=browser_mode, cdp_port=cdp_port,
                ) as context:
                    page = context.pages[0] if context.pages else context.new_page()
                    target_id = ""
                    try:
                        s = context.new_cdp_session(page)
                        target_id = ((s.send("Target.getTargetInfo") or {}).get("targetInfo") or {}).get("targetId", "")
                        s.detach()
                    except Exception:
                        pass
                    bus.publish("live_stream", {
                        "state": "started", "task_id": task_id, "cdp_port": cdp_port,
                        "target_id": target_id, "platform": task.platform, "account": account_name,
                    })
                    logged_in = plugin.is_logged_in(context, page)
                    if not logged_in and plugin.upload_url:
                        page.goto(plugin.upload_url, wait_until="domcontentloaded")
                        page.wait_for_timeout(2000)
                        logged_in = plugin.is_logged_in(context, page)
                    bus.publish("account_login", {
                        "account": account_name, "state": "checked",
                        "logged_in": bool(logged_in), "source": "worker",
                    })
                    if not logged_in:
                        raise NonRetryableError(
                            f"账号 '{account_name}' ({task.platform}) 未登录或 Cookie 已失效，"
                            f"请先运行: python -m publisher login --account {account_name}"
                        )
                    result = plugin.publish(context, page, task, account_cfg, options)
                    if result.screenshot == "" and last_shot_holder["path"]:
                        result.screenshot = last_shot_holder["path"]
                    if result.screenshot == "":
                        shot = self.screenshot_dir / f"task_{task.id}_{'dryrun' if options.dry_run else 'done'}_{int(time.time())}.png"
                        try:
                            page.screenshot(path=str(shot))
                            result.screenshot = str(shot)
                        except Exception:
                            pass
                    return result
            finally:
                bus.publish("live_stream", {"state": "stopped", "task_id": task_id, "cdp_port": cdp_port})
