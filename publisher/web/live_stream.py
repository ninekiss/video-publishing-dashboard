from __future__ import annotations

import base64
import json
import queue
import threading
import time
import urllib.request
from collections import deque
from typing import Any

from websockets.sync.client import connect

QUALITY_PRESETS = {
    "png": {"format": "png", "maxWidth": 3840, "maxHeight": 2160, "everyNthFrame": 1},
    "hd": {"format": "jpeg", "quality": 92, "maxWidth": 3840, "maxHeight": 2160, "everyNthFrame": 1},
    "sd": {"format": "jpeg", "quality": 75, "maxWidth": 1920, "maxHeight": 1200, "everyNthFrame": 1},
}
PRESET_INTERVAL = {"png": 0.2, "hd": 0.1, "sd": 0.08}

VIEWER_IDLE_GRACE = 6.0
TASK_STOP_GRACE = 2.5


class _TaskStream:
    def __init__(self, hub: LiveStreamHub, target: dict[str, Any]):
        self.hub = hub
        self.task_id = int(target["task_id"])
        self._target = dict(target)
        self.quality = "png"
        self._lock = threading.Lock()
        self._subs: set[queue.Queue] = set()
        self._thread: threading.Thread | None = None
        self._closed = threading.Event()
        self._ws = None
        self.latest: tuple[bytes, str] | None = None
        self._last_emit = 0.0
        self._ack_id = 100
        self._frame_times: deque[float] = deque(maxlen=120)
        self.fps = 0.0
        self.last_unsub_ts = 0.0
        self.inactive_since: float | None = None

    @property
    def viewer_count(self) -> int:
        with self._lock:
            return len(self._subs)

    def set_quality(self, quality: str | None) -> None:
        if quality not in QUALITY_PRESETS:
            return
        with self._lock:
            changed = self.quality != quality
            self.quality = quality
            ws = self._ws if changed else None
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass

    def update_target(self, target: dict[str, Any]) -> None:
        with self._lock:
            self._target = dict(target)
            if target.get("active"):
                self.inactive_since = None

    def mark_inactive(self) -> None:
        with self._lock:
            self._target["active"] = False
            if self.inactive_since is None:
                self.inactive_since = time.time()

    def add_sub(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs.add(q)

    def remove_sub(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs.discard(q)
            if not self._subs:
                self.last_unsub_ts = time.time()

    def _should_exit(self) -> bool:
        if self._closed.is_set():
            return True
        now = time.time()
        with self._lock:
            active = bool(self._target.get("active"))
            n_subs = len(self._subs)
            inactive_since = self.inactive_since
            last_unsub = self.last_unsub_ts
            if not active:
                if inactive_since is None:
                    self.inactive_since = now
                    return False
                return (now - inactive_since) >= TASK_STOP_GRACE
            if n_subs == 0 and last_unsub and (now - last_unsub) >= VIEWER_IDLE_GRACE:
                return True
            return False

    def ensure_thread(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._run, name=f"live-stream-{self.task_id}", daemon=True,
            )
            self._thread.start()

    def is_running(self) -> bool:
        t = self._thread
        return bool(t is not None and t.is_alive())

    def close(self) -> None:
        self._closed.set()
        ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass

    def _push_to_subs(self, item: tuple[bytes, str] | None, clear: bool = False) -> None:
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                if clear or q.full():
                    while True:
                        try:
                            q.get_nowait()
                        except queue.Empty:
                            break
                q.put_nowait(item)
            except Exception:
                pass

    def _resolve_ws_url(self) -> str | None:
        with self._lock:
            port = self._target.get("cdp_port")
            tid = self._target.get("target_id")
            plat = self._target.get("platform")
        if not port:
            return None
        data = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/json/list", timeout=2.5).read())
        pages = [t for t in data if t.get("type") == "page" and not str(t.get("url", "")).startswith("devtools://")]
        if tid:
            for t in pages:
                if t.get("id") == tid and t.get("webSocketDebuggerUrl"):
                    return t["webSocketDebuggerUrl"]
        domains = ("douyin.com",) if plat == "douyin" else ("bilibili.com",) if plat == "bilibili" else ()
        for d in domains:
            for t in pages:
                if d in str(t.get("url", "")) and t.get("webSocketDebuggerUrl"):
                    return t["webSocketDebuggerUrl"]
        for t in pages:
            if t.get("webSocketDebuggerUrl"):
                return t["webSocketDebuggerUrl"]
        return None

    def _run(self) -> None:
        try:
            while not self._should_exit():
                ws = None
                try:
                    ws_url = self._resolve_ws_url()
                    if not ws_url:
                        self._closed.wait(1.0)
                        continue
                    ws = connect(ws_url, max_size=20 * 1024 * 1024, ping_interval=None, open_timeout=4)
                    self._ws = ws
                    preset_key = self.quality if self.quality in QUALITY_PRESETS else "png"
                    sc_params = dict(QUALITY_PRESETS[preset_key])
                    mime = "image/png" if sc_params["format"] == "png" else "image/jpeg"
                    min_interval = PRESET_INTERVAL.get(preset_key, 0.2)
                    ws.send(json.dumps({"id": 1, "method": "Page.enable"}))
                    ws.send(json.dumps({"id": 2, "method": "Page.startScreencast", "params": sc_params}))
                    while not self._should_exit():
                        try:
                            raw = ws.recv(timeout=1.0)
                        except TimeoutError:
                            continue
                        msg = json.loads(raw)
                        if msg.get("method") != "Page.screencastFrame":
                            continue
                        params = msg.get("params") or {}
                        sid = params.get("sessionId")
                        if sid is None:
                            continue
                        self._ack_id += 1
                        ws.send(json.dumps({
                            "id": self._ack_id,
                            "method": "Page.screencastFrameAck",
                            "params": {"sessionId": sid},
                        }))
                        now = time.time()
                        if now - self._last_emit < min_interval:
                            continue
                        frame_bytes = base64.b64decode(params.get("data") or "")
                        if not frame_bytes:
                            continue
                        self._last_emit = now
                        item = (frame_bytes, mime)
                        self.latest = item
                        self._frame_times.append(now)
                        cutoff = now - 3.0
                        while self._frame_times and self._frame_times[0] < cutoff:
                            self._frame_times.popleft()
                        self.fps = len(self._frame_times) / 3.0
                        self._push_to_subs(item)
                except Exception:
                    # 页面导航、浏览器关闭或暂时连不上时稍后重连
                    self._closed.wait(0.8)
                finally:
                    if ws is not None:
                        try:
                            ws.close()
                        except Exception:
                            pass
                    self._ws = None
        finally:
            self.fps = 0.0
            self._push_to_subs(None, clear=True)


class LiveStreamHub:
    """按 task_id 维护实时视频流采集：有人订阅才抓帧，支持多客户端同时观看。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._targets: dict[int, dict[str, Any]] = {}
        self._streams: dict[int, _TaskStream] = {}
        self._stop = threading.Event()
        self._started = False

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
            self._stop.clear()
        threading.Thread(target=self._listen, name="live-stream-bus", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            streams = list(self._streams.values())
        for st in streams:
            st.close()

    def _listen(self) -> None:
        from publisher.events import bus

        with bus.subscribe() as q:
            while not self._stop.is_set():
                try:
                    ev = q.get(timeout=1.0)
                except queue.Empty:
                    continue
                if ev.get("type") != "live_stream":
                    continue
                d = ev.get("data") or {}
                tid = d.get("task_id")
                if not isinstance(tid, int):
                    continue
                with self._lock:
                    if d.get("state") == "started" and d.get("cdp_port"):
                        info = {
                            "task_id": tid, "cdp_port": int(d["cdp_port"]),
                            "target_id": d.get("target_id") or "",
                            "platform": d.get("platform") or "",
                            "account": d.get("account") or "",
                            "active": True, "started_at": ev.get("ts") or time.time(),
                        }
                        self._targets[tid] = info
                        st = self._streams.get(tid)
                        if st is not None:
                            st.update_target(info)
                    elif d.get("state") == "stopped":
                        info = self._targets.get(tid)
                        if info is not None:
                            info["active"] = False
                        st = self._streams.get(tid)
                        if st is not None:
                            st.mark_inactive()

    def status(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            items = [
                (tid, dict(t), self._streams.get(tid))
                for tid, t in self._targets.items() if t.get("active")
            ]
        out: dict[str, dict[str, Any]] = {}
        for tid, t, st in items:
            out[str(tid)] = {
                "task_id": tid,
                "platform": t.get("platform"),
                "account": t.get("account"),
                "active": True,
                "streaming": bool(st and st.is_running()),
                "fps": round(st.fps, 1) if st else 0.0,
                "viewers": st.viewer_count if st else 0,
            }
        return out

    def subscribe(self, task_id: int, quality: str | None = None) -> tuple[queue.Queue | None, _TaskStream | None]:
        with self._lock:
            target = self._targets.get(task_id)
            if not target or not target.get("active"):
                return None, None
            st = self._streams.get(task_id)
            if st is None:
                st = _TaskStream(self, target)
                self._streams[task_id] = st
            else:
                st.update_target(target)
        st.set_quality(quality)
        q: queue.Queue = queue.Queue(maxsize=2)
        st.add_sub(q)
        st.ensure_thread()
        return q, st

    def unsubscribe(self, task_id: int, q: queue.Queue) -> None:
        with self._lock:
            st = self._streams.get(task_id)
        if st is not None:
            st.remove_sub(q)
