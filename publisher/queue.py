from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from publisher.models import PublishTask

VALID_STATUSES = ("pending", "running", "success", "failed", "canceled")

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL,
    account TEXT NOT NULL,
    video_path TEXT NOT NULL,
    cover_path TEXT,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    extra TEXT NOT NULL DEFAULT '{}',
    dry_run INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 2,
    next_run_at REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    result_url TEXT NOT NULL DEFAULT '',
    result_message TEXT NOT NULL DEFAULT '',
    screenshot TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    step TEXT NOT NULL DEFAULT '',
    progress INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tasks_claim ON tasks(status, next_run_at, id);
"""


class TaskQueue:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = str(db_path)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.executescript(SCHEMA)
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(tasks)").fetchall()}
            if "step" not in cols:
                self._conn.execute("ALTER TABLE tasks ADD COLUMN step TEXT NOT NULL DEFAULT ''")
            if "progress" not in cols:
                self._conn.execute("ALTER TABLE tasks ADD COLUMN progress INTEGER NOT NULL DEFAULT 0")
            # 上次进程异常退出遗留的 running 任务重新入队
            self._conn.execute(
                "UPDATE tasks SET status='pending', next_run_at=0 WHERE status='running'"
            )
            self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def enqueue(self, task: PublishTask, max_attempts: int = 2) -> int:
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO tasks
                   (platform, account, video_path, cover_path, title, description, tags, extra,
                    dry_run, max_attempts, created_at, next_run_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    task.platform,
                    task.account,
                    str(Path(task.video_path).resolve()),
                    str(Path(task.cover_path).resolve()) if task.cover_path else None,
                    task.title,
                    task.description,
                    json.dumps(task.tags, ensure_ascii=False),
                    json.dumps(task.extra, ensure_ascii=False),
                    1 if task.dry_run else 0,
                    max_attempts,
                    now,
                    now,
                ),
            )
            self._conn.commit()
            task_id = int(cur.lastrowid)
        from publisher.events import bus
        bus.publish("tasks_changed", {"action": "enqueue", "id": task_id})
        return task_id

    def has_active(self, platform: str, account: str, video_path: str) -> bool:
        resolved = str(Path(video_path).resolve())
        with self._lock:
            row = self._conn.execute(
                """SELECT 1 FROM tasks
                   WHERE platform=? AND account=? AND video_path=?
                     AND status IN ('pending','running','success') LIMIT 1""",
                (platform, account, resolved),
            ).fetchone()
        return row is not None

    def claim_next(self) -> dict[str, Any] | None:
        now = time.time()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    """SELECT * FROM tasks
                       WHERE status='pending' AND next_run_at <= ?
                       ORDER BY id ASC LIMIT 1""",
                    (now,),
                ).fetchone()
                if not row:
                    self._conn.commit()
                    return None
                self._conn.execute(
                    "UPDATE tasks SET status='running', attempts=attempts+1, started_at=?, step='开始执行', progress=0 WHERE id=?",
                    (now, row["id"]),
                )
                self._conn.commit()
                from publisher.events import bus
                bus.publish("tasks_changed", {"action": "running", "id": row["id"]})
            except Exception:
                self._conn.rollback()
                raise
        return self.get(row["id"])

    def update_progress(self, task_id: int, step: str, progress: int | None = None) -> None:
        with self._lock:
            if progress is None:
                self._conn.execute("UPDATE tasks SET step=? WHERE id=?", (step, task_id))
            else:
                self._conn.execute("UPDATE tasks SET step=?, progress=? WHERE id=?", (step, progress, task_id))
            self._conn.commit()

    def mark_success(self, task_id: int, message: str, url: str = "", screenshot: str = "") -> None:
        with self._lock:
            self._conn.execute(
                """UPDATE tasks SET status='success', finished_at=?, result_message=?, result_url=?,
                   screenshot=?, step=?, progress=100, error='' WHERE id=?""",
                (time.time(), message, url, screenshot, "已完成", task_id),
            )
            self._conn.commit()
        from publisher.events import bus
        bus.publish("tasks_changed", {"action": "success", "id": task_id})

    def mark_failure(self, task_id: int, error: str, retry_delay: float = 60, retryable: bool = True) -> str:
        row = self.get(task_id)
        if not row:
            return "missing"
        new_status = "failed"
        next_run = 0.0
        if retryable and row["attempts"] < row["max_attempts"]:
            new_status = "pending"
            next_run = time.time() + retry_delay
        with self._lock:
            self._conn.execute(
                """UPDATE tasks SET status=?, next_run_at=?, finished_at=?, error=?, step=? WHERE id=?""",
                (new_status, next_run, time.time() if new_status == "failed" else None, error,
                 "等待重试" if new_status == "pending" else "发布失败", task_id),
            )
            self._conn.commit()
        from publisher.events import bus
        bus.publish("tasks_changed", {"action": new_status, "id": task_id})
        return new_status

    def get(self, task_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return dict(row) if row else None

    def list(self, limit: int = 30, status: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM tasks WHERE status=? ORDER BY id DESC LIMIT ?", (status, limit)
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM tasks ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
        return [dict(r) for r in rows]

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT status, COUNT(*) AS c FROM tasks GROUP BY status"
            ).fetchall()
        return {r["status"]: r["c"] for r in rows}

    def retry(self, ids: list[int] | None = None, all_failed: bool = False) -> int:
        with self._lock:
            if all_failed:
                cur = self._conn.execute(
                    "UPDATE tasks SET status='pending', attempts=0, next_run_at=0, error='' WHERE status='failed'"
                )
            elif ids:
                qmarks = ",".join("?" for _ in ids)
                cur = self._conn.execute(
                    f"UPDATE tasks SET status='pending', attempts=0, next_run_at=0, error='', finished_at=NULL, progress=0, step='排队中' "
                    f"WHERE id IN ({qmarks}) AND status != 'running'",
                    ids,
                )
            else:
                return 0
            self._conn.commit()
            count = cur.rowcount
        if count:
            from publisher.events import bus
            bus.publish("tasks_changed", {"action": "retry"})
        return count

    def cancel(self, ids: list[int]) -> int:
        if not ids:
            return 0
        qmarks = ",".join("?" for _ in ids)
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE tasks SET status='canceled', finished_at=? WHERE status='pending' AND id IN ({qmarks})",
                [time.time(), *ids],
            )
            self._conn.commit()
            count = cur.rowcount
        if count:
            from publisher.events import bus
            bus.publish("tasks_changed", {"action": "cancel"})
        return count

    def update_task(
        self,
        task_id: int,
        fields: dict[str, Any],
        requeue: bool = False,
    ) -> tuple[bool, str]:
        """更新非 running 任务的元信息。requeue=True 时同时重置为 pending 重新排队。"""
        allowed = {"title", "description", "tags", "cover_path", "extra", "dry_run"}
        clean = {k: v for k, v in fields.items() if k in allowed}
        with self._lock:
            row = self._conn.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not row:
                return False, "任务不存在"
            if row["status"] == "running":
                return False, "任务正在执行中，不能修改或重新入队"
            sets: list[str] = []
            params: list[Any] = []
            for k, v in clean.items():
                if k == "tags":
                    v = json.dumps(list(v or []), ensure_ascii=False)
                elif k == "extra":
                    v = json.dumps(dict(v or {}), ensure_ascii=False)
                elif k == "dry_run":
                    v = 1 if v else 0
                sets.append(f"{k}=?")
                params.append(v)
            if requeue:
                sets += [
                    "status='pending'", "attempts=0", "next_run_at=?",
                    "finished_at=NULL", "error=''", "step='排队中'", "progress=0",
                ]
                params.append(time.time())
            if not sets:
                return True, "无字段变更"
            params.append(task_id)
            self._conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id=?", params)
            self._conn.commit()
        from publisher.events import bus
        bus.publish("tasks_changed", {"action": "update", "id": task_id})
        return True, ("已保存并重新入队" if requeue else "已保存修改")

    def delete_tasks(self, ids: list[int]) -> tuple[int, list[int]]:
        """仅删除非 running 任务的数据库记录，绝不触碰磁盘上的任何文件。返回 (删除数, 跳过的ID)。"""
        if not ids:
            return 0, []
        unique_ids = sorted({int(i) for i in ids})
        qmarks = ",".join("?" for _ in unique_ids)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT id FROM tasks WHERE status='running' AND id IN ({qmarks})", unique_ids
            ).fetchall()
            skipped = [int(r["id"]) for r in rows]
            cur = self._conn.execute(
                f"DELETE FROM tasks WHERE id IN ({qmarks}) AND status != 'running'", unique_ids
            )
            self._conn.commit()
            count = cur.rowcount
        if count:
            from publisher.events import bus
            bus.publish("tasks_changed", {"action": "delete"})
        return count, skipped


def row_to_task(row: dict[str, Any]) -> PublishTask:
    return PublishTask(
        id=row["id"],
        platform=row["platform"],
        account=row["account"],
        video_path=row["video_path"],
        cover_path=row["cover_path"],
        title=row["title"],
        description=row["description"],
        tags=json.loads(row["tags"] or "[]"),
        extra=json.loads(row["extra"] or "{}"),
        dry_run=bool(row["dry_run"]),
    )
