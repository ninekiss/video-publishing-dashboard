"""系统文件夹选择框（服务器本机原生对话框）。

Web 浏览器出于安全限制拿不到所选目录的真实绝对路径（`<input webkitdirectory>` 只有相对路径），
所以「选择素材文件夹」由本机后端弹出系统文件夹选择框来完成。

实现要点：
- 用独立子进程运行 tkinter：Tk 必须在创建它的线程里跑事件循环，而 FastAPI 的同步路由跑在线程池里，
  放子进程能保证 Tk 始终处于主线程，也不会卡住 uvicorn 事件循环。
- Windows 下加 CREATE_NO_WINDOW，避免闪黑框；对话框本身仍正常显示在用户桌面。
- 用户取消返回 PickerCancelled；tkinter 缺失/无显示环境抛 PickerUnavailable（前端回退为手动输入路径）。
"""
from __future__ import annotations

import os
import subprocess
import sys

_PICK_SCRIPT = r"""
import sys
import tkinter as tk
from tkinter import filedialog

initial = sys.argv[1] if len(sys.argv) > 1 else ""
root = tk.Tk()
root.withdraw()
try:
    root.attributes("-topmost", True)
except Exception:
    pass
root.update()
path = filedialog.askdirectory(
    parent=root,
    initialdir=initial or None,
    title="选择素材文件夹",
    mustexist=True,
)
root.destroy()
sys.stdout.write(path or "")
"""


class PickerCancelled(Exception):
    """用户关闭/取消了选择框，或等待超时。"""


class PickerUnavailable(RuntimeError):
    """本机无法弹出系统文件夹选择框（tkinter 缺失、无桌面环境等）。"""


def pick_folder_native(initial: str | None = None, timeout: float = 300.0) -> str:
    """弹出系统文件夹选择框，返回所选目录的绝对路径；取消抛 PickerCancelled。"""
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    args = [sys.executable, "-c", _PICK_SCRIPT]
    if initial:
        args.append(str(initial))
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            timeout=timeout,
            env=env,
            creationflags=creationflags,
        )
    except subprocess.TimeoutExpired:
        raise PickerCancelled("选择窗口超时未操作，已自动关闭")
    except OSError as e:
        raise PickerUnavailable(f"无法启动系统文件夹选择框: {e}")

    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", "replace").strip()
        tail = err.splitlines()[-1] if err else f"exit code {proc.returncode}"
        raise PickerUnavailable(f"系统文件夹选择框不可用: {tail}")

    out = (proc.stdout or b"").decode("utf-8", "replace").strip()
    if not out:
        raise PickerCancelled("已取消选择")
    return out
