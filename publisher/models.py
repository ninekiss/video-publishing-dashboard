from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class NonRetryableError(Exception):
    """不可自动重试的错误（如已点击发布但未确认结果，重试可能造成重复投稿）。"""
    pass


@dataclass
class PublishTask:
    platform: str
    video_path: str
    title: str
    account: str = ""
    cover_path: str | None = None
    description: str = ""
    tags: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)
    dry_run: bool = False
    id: int | None = None

    def normalized_tags(self) -> list[str]:
        cleaned: list[str] = []
        for t in self.tags:
            t = str(t).strip().lstrip("#").strip()
            if t and t not in cleaned:
                cleaned.append(t)
        return cleaned


@dataclass
class PublishResult:
    success: bool
    message: str = ""
    url: str = ""
    screenshot: str = ""
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class PublishOptions:
    headless: bool = False
    dry_run: bool = False
    hold_seconds: float = 0.0
    timeout_ms: int = 180_000
    upload_timeout_ms: int = 600_000
    screenshot_dir: Path = Path("data/screenshots")
    # 回调签名：(step: str, progress: int | None, screenshot_path: str | None) -> None
    progress_cb: Any = None
