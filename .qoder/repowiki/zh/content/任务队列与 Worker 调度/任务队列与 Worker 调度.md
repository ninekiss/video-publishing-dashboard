# 任务队列与 Worker 调度

<cite>
**本文档引用的文件**
- [queue.py](file://publisher/queue.py)
- [worker.py](file://publisher/worker.py)
- [config.py](file://publisher/config.py)
- [config.yaml](file://config.yaml)
- [events.py](file://publisher/events.py)
- [models.py](file://publisher/models.py)
- [browser.py](file://publisher/browser.py)
- [scanner.py](file://publisher/scanner.py)
- [cli.py](file://publisher/cli.py)
- [app.py](file://publisher/web/app.py)
- [_common.py](file://plugins/_common.py)
</cite>

## 目录
1. [简介](#简介)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能考量](#性能考量)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)
10. [附录：安全红线与最佳实践](#附录安全红线与最佳实践)

## 简介
本章聚焦任务队列与 Worker 调度子系统。该子系统负责把用户放入 `inbox` 的视频素材解析成任务、持久化到 SQLite、由 Worker 线程池按策略分发给各平台插件执行，并对外通过事件总线（EventBus）实时广播进度、日志与 CDP 流信息。理解 `queue.py` 的表结构与接口、`worker.py` 的调度循环与浏览器锁机制、以及 `config.yaml` 中 `queue.*` 字段的语义，是稳定运行发布流程的关键。

## 项目结构
与任务队列和 Worker 直接相关的源码位于 `publisher/` 与 `config.yaml`：

```mermaid
graph TB
    subgraph "配置层"
        CFG["config.yaml<br/>queue.max_attempts / retry_delay_seconds<br/>workers / login_check_interval"]
        PYCFG["publisher/config.py<br/>DEFAULT_CONFIG + load_config"]
    end

    subgraph "队列层"
        QP["publisher/queue.py<br/>TaskQueue + tasks 表"]
    end

    subgraph "调度层"
        WP["publisher/worker.py<br/>Worker.run_once / run_forever"]
        BROWSER["publisher/browser.py<br/>persistent_context + CDP"]
        MODELS["publisher/models.py<br/>PublishTask / PublishOptions"]
    end

    subgraph "接入层"
        CLI["publisher/cli.py<br/>cmd_scan / cmd_run / cmd_retry"]
        WEB["publisher/web/app.py<br/>HTTP + SSE + Worker 启动参数"]
        EVENTS["publisher/events.py<br/>EventBus (SSE 订阅源)"]
    end

    subgraph "插件层"
        PLUGB["plugins/bilibili/plugin.py"]
        PLUGD["plugins/douyin/plugin.py"]
        COMMON["plugins/_common.py<br/>report_progress / wait_and_set_file"]
    end

    CFG --> PYCFG
    PYCFG --> QP
    CLI --> QP
    CLI --> WP
    WP --> QP
    WP --> BROWSER
    WP --> MODELS
    WP --> PLUGB
    WP --> PLUGD
    PLUGB --> COMMON
    PLUGD --> COMMON
    QP --> EVENTS
    WP --> EVENTS
    WEB --> EVENTS
    WEB --> QP
    WEB --> WP
```

**图表来源**
- [config.yaml:1-26](file://config.yaml#L1-L26)
- [config.py:1-107](file://publisher/config.py#L1-L107)
- [queue.py:1-247](file://publisher/queue.py#L1-L247)
- [worker.py:1-231](file://publisher/worker.py#L1-L231)
- [browser.py:1-80](file://publisher/browser.py#L1-L80)
- [models.py:1-48](file://publisher/models.py#L1-L48)
- [cli.py:1-447](file://publisher/cli.py#L1-L447)
- [app.py:1-747](file://publisher/web/app.py#L1-L747)
- [events.py:1-51](file://publisher/events.py#L1-L51)

**章节来源**
- [config.yaml:1-26](file://config.yaml#L1-L26)
- [config.py:1-107](file://publisher/config.py#L1-L107)

## 核心组件

### TaskQueue（SQLite 任务队列）
- 表 `tasks`：使用 `AUTOINCREMENT id` 主键；`platform`、`account`、`video_path`、`title` 为必填字段；`cover_path`、`description`、`tags`、`extra`、`result_url`、`result_message`、`screenshot`、`error`、`step` 等可空；`status` 默认 `pending`；`attempts` / `max_attempts` 默认 0 / 2；`next_run_at` 默认为当前时间戳，用于延迟重试。
- 增量迁移：构造函数会检查列是否存在，不存在则 `ALTER TABLE tasks ADD COLUMN step TEXT NOT NULL DEFAULT ''` 与 `progress INTEGER NOT NULL DEFAULT 0`，因此旧数据库升级后自动补列。
- 索引：`idx_tasks_claim` 对 `(status, next_run_at, id)` 建索引，加速 `claim_next` 的查询。
- 并发保护：内部 `threading.Lock()`，且 `sqlite3.connect(..., check_same_thread=False)` 支持跨线程访问；WAL 模式开启以提升并发写性能。
- 异常恢复：构造时把所有仍处 `running` 的任务回滚为 `pending`，避免进程崩溃后残留“僵尸运行态”。

关键接口语义与返回值（参数名均与实际签名一致）：
- `enqueue(task: PublishTask, max_attempts: int = 2) -> int`：插入一条 `pending` 任务，返回自增 ID。写入成功后发布 `tasks_changed{action:'enqueue'}`。
- `has_active(platform, account, video_path) -> bool`：判断同一视频是否已有处于 `pending/running/success` 的任务，用于防止重复入队。
- `claim_next() -> dict | None`：按 `id ASC` 取第一条 `pending` 且 `next_run_at <= now` 的任务，原子地置为 `running`、`attempts+1`、`started_at=now`、`step='开始执行'`、`progress=0`；无任务返回 `None`。
- `update_progress(task_id, step, progress=None) -> None`：仅更新 `step`，或同时更新 `step` 与 `progress`。
- `mark_success(task_id, message, url="", screenshot="") -> None`：置 `success`、`finished_at`、`step='已完成'`、`progress=100`、清空 `error`。
- `mark_failure(task_id, error, retry_delay=60, retryable=True) -> str`：失败分支的核心——若 `retryable` 为真且 `attempts < max_attempts`，状态改为 `pending`，并把 `next_run_at` 设为 `now + retry_delay`，步长为 `等待重试`；否则置 `failed`，步长 `发布失败`。返回新状态码（`pending` 或 `failed`）。
- `list(limit=30, status=None) -> list[dict]`：按 `id DESC` 返回最近 N 条，可按状态过滤。
- `counts() -> dict[str, int]`：按 `status` 分组计数。
- `retry(ids=None, all_failed=False) -> int`：把指定 `ids` 或全部 `failed` 的任务重置为 `pending`（`attempts=0`、`next_run_at=0`），返回影响行数。
- `cancel(ids: list[int]) -> int`：只取消 `pending` 的任务，置 `canceled` 并记录 `finished_at`。

**章节来源**
- [queue.py:1-247](file://publisher/queue.py#L1-L247)

### Worker（调度循环与浏览器锁）
- `hold_seconds`：传递给 `PublishOptions`，插件用于上传完成后在页面上停留的秒数，便于人工验收。
- `workers`：线程池最大并发；内部 `max(1, workers)` 保底为 1。
- `_account_lock(platform, account)`：以 `"platform:account"` 为键维护 `threading.Lock`，保证同一账号同一时刻只有一个任务持有浏览器上下文。这是“同一时刻只允许一个任务持有浏览器”的实现方式。
- `run_once() -> int`：每次迭代用 `ThreadPoolExecutor(max_workers=self.workers)`，不断 `claim_next()` 提交 `_safe_execute`，并用 `wait(FIRST_COMPLETED)` 等待任一完成后再拉新任务。
- `run_forever(poll_interval=5.0, stop_after_idle=False)`：外层循环调用 `run_once`，当一回合没有处理任何任务时递增空闲计数器；若 `stop_after_idle` 且连续两轮为空，则退出。空闲时调用 `self.stop_event.wait(poll_interval)` 实现轮询休眠。
- `_safe_execute(task_id)`：线程安全的执行入口。先校验视频/封面文件是否存在、插件是否存在、`validate` 是否通过，再进入 `_execute`。捕获异常：`NonRetryableError` 走不重试路径（`mark_failure(..., retryable=False)`），其他异常写错误日志到 `data/logs/task_<id>_...log` 并带 `retry_delay` 触发重试。最后发布 `task_finished{id}`。
- `_execute(row)`：从 `plugins` 取插件，用 `_account_lock` 加锁，在 `persistent_context(...)` 上下文中获取 page 并建立 CDP session；随后 `plugin.is_logged_in` 检测登录态，未登录且插件提供 `upload_url` 时会跳转登录页再次检测；通过 `bus.publish("live_stream", ...)` 发出 `state: started/stopped` 与 `cdp_port/target_id/platform/account` 等元数据；最终调用 `plugin.publish(...)` 并回调截图。
- `stop()`：设置 `stop_event`，使调度循环安全退出。

**章节来源**
- [worker.py:1-231](file://publisher/worker.py#L1-L231)
- [browser.py:1-80](file://publisher/browser.py#L1-L80)
- [models.py:1-48](file://publisher/models.py#L1-L48)

### EventBus（实时事件总线）
- `EventBus.publish(event_type, data)`：按类型分发，`log` 类型还会追加到 `log_history` 双端队列（容量 500，由 `history_size` 控制）。
- `EventBus.log(message, task_id, level)`：包装后的日志发布接口。
- `EventBus.subscribe()`：上下文管理器返回 `queue.Queue`，Web/SSE 侧可据此拉取消息；满队列会丢弃订阅者以退避。
- Web 侧 `LiveStreamHub` 基于该总线向 HTTP 客户端推送 SSE 流，`publisher/live_stream.py` 与之集成。

**章节来源**
- [events.py:1-51](file://publisher/events.py#L1-L51)
- [app.py:1-747](file://publisher/web/app.py#L1-L747)

## 架构总览
从素材入队到任务完成的完整时序如下：

```mermaid
sequenceDiagram
    participant User as "用户/CLI"
    participant Scanner as "scanner.scan_directory"
    participant Queue as "TaskQueue.enqueue"
    participant Bus as "EventBus"
    participant Worker as "Worker.run_forever"
    participant Exec as "_safe_execute/_execute"
    participant Plugin as "PlatformPlugin.publish"
    participant Browser as "persistent_context / CDP"

    User->>Scanner: scan(inbox)
    Scanner-->>User: ScannedAsset[]
    User->>Queue: enqueue(PublishTask, max_attempts)
    Queue->>Bus: publish(tasks_changed{enqueue,id})
    Note over Queue,Worker: 任务以 pending 落入 queue.db

    Worker->>Queue: claim_next()
    Queue-->>Worker: row 或 None
    Worker->>Exec: _safe_execute(id)
    Exec->>Queue: update_progress(开始执行, 0)
    Exec->>Browser: persistent_context(profile, cdp_port)
    Browser-->>Exec: Page + context
    Exec->>Bus: publish(live_stream{started, cdp_port, target_id})
    Exec->>Plugin: validate / is_logged_in
    Plugin->>Queue: report_progress(step, progress, shot)
    Queue->>Bus: publish(tasks_changed{step}, task_progress)
    Plugin->>Exec: result = plugin.publish(...)
    Exec->>Queue: mark_success 或 mark_failure(retryable?)
    Exec->>Bus: publish(task_finished)
    Note over Browser,Exec: finally 释放 CDP 并 publish(stopped)
```

**图表来源**
- [scanner.py:1-336](file://publisher/scanner.py#L1-L336)
- [queue.py:1-247](file://publisher/queue.py#L1-L247)
- [worker.py:1-231](file://publisher/worker.py#L1-L231)
- [events.py:1-51](file://publisher/events.py#L1-L51)
- [browser.py:1-80](file://publisher/browser.py#L1-L80)

## 详细组件分析

### 任务状态机
状态流转由 `queue.mark_failure` 与 `mark_success` 共同驱动，配合 `worker._safe_execute` 中的异常处理：

```mermaid
stateDiagram-v2
    [*] --> pending : "enqueue()"
    pending --> running : "claim_next()"
    running --> success : "mark_success()"
    running --> failed : "标记失败且不再重试"
    running --> pending : "mark_failure(可重试) with next_run_at=now+retry_delay"
    pending --> canceled : "cancel()"
    failed --> pending : "retry(all_failed=true 或 ids=[...])"
    success --> [*] : "完成"
    failed --> [*] : "达到 max_attempts 或不可重试"
    canceled --> [*] : "取消"
    note right of pending
      pending 中间态 hold_seconds 由插件
      在执行阶段体现（页面停留秒数）
    end note
```

要点说明：
- `hold_seconds` 并不是一个独立的数据库状态列，而是 `PublishOptions.hold_seconds`，由 Worker 传入插件，插件在执行完成后按此秒数保留浏览器页面，便于人工确认。因此 `hold_seconds` 表现为 `running` 阶段的“中间态停留”，不会额外增加一个状态。
- `next_run_at` 用于延迟重试：`retry_delay_seconds` 越大，任务越晚重新变为可被 `claim_next` 拾取。
- `attempts` 自增于 `claim_next` 的 UPDATE，与 `max_attempts` 共同决定 `mark_failure` 是否还能重试。

**图表来源**
- [queue.py:95-190](file://publisher/queue.py#L95-L190)
- [worker.py:105-140](file://publisher/worker.py#L105-L140)
- [models.py:35-48](file://publisher/models.py#L35-L48)

### 重试机制：`max_attempts` 与 `retry_delay_seconds`
- `max_attempts`：定义于 `config.yaml` 的 `queue.max_attempts`（默认 2，见 `config.py` 的 `DEFAULT_CONFIG`）。值写入任务的 `max_attempts` 列。
- `retry_delay_seconds`：默认 60 秒，定义于 `config.yaml` 的 `queue.retry_delay_seconds`，Worker 在捕获普通异常时通过 `self.cfg["queue"]["retry_delay_seconds"]` 取值传给 `mark_failure`，从而计算 `next_run_at`。
- `NonRetryableError`：插件抛出的这类异常（如视频不存在、标题超限、账号未登录）会以 `retryable=False` 调用 `mark_failure`，即直接失败、不走重试。

**章节来源**
- [config.yaml:10-14](file://config.yaml#L10-L14)
- [config.py:15-24](file://publisher/config.py#L15-L24)
- [worker.py:125-140](file://publisher/worker.py#L125-L140)
- [queue.py:145-172](file://publisher/queue.py#L145-L172)

### 登录态检测与账号切换
- 每个账号的浏览器资料目录为 `data/profiles/<platform>/<account_name>`（由 `account_profile_dir` 决定），通过 Playwright `launch_persistent_context` 复用 Cookie/Session，从而实现一次登录后长期有效。
- Worker 执行前调用 `plugin.is_logged_in(context, page)` 检测；若未登录且插件提供了 `upload_url`，则导航到上传页并再次检测。
- 检测与结果通过 `bus.publish("account_login", {..., source:"worker"})` 广播，Web 前端显示登录状态。
- 仍未登录则抛出 `NonRetryableError`，提示先用 `python -m publisher login --account <name>` 登录。
- 账号隔离：`_account_lock(platform, account_name)` 确保同账号串行执行，避免多个 Worker 抢占同一浏览档案。

**章节来源**
- [worker.py:160-200](file://publisher/worker.py#L160-L200)
- [browser.py:20-80](file://publisher/browser.py#L20-L80)
- [config.py:84-96](file://publisher/config.py#L84-L96)

### CDP 实时流事件广播
- Worker 通过 `context.new_cdp_session(page)` 获取 CDP Session，并读取 `Target.getTargetInfo` 的 `targetId`；通过 `bus.publish("live_stream", {state:"started", cdp_port, target_id, platform, account, task_id})` 告知前端。
- 插件侧可利用 CDP 实时捕获网络/Console 等事件，再由 `report_progress` / `bus.publish("task_progress", ...)` 推送到 SSE。
- 浏览器上下文退出时使用 `finally` 块发布 `state:"stopped"`，保证断线重连。

**章节来源**
- [worker.py:200-231](file://publisher/worker.py#L200-L231)
- [events.py:1-51](file://publisher/events.py#L1-L51)

### `config.yaml` 中 `queue` 字段对工作线程数与检查间隔的影响
| 字段 | 默认值 | 作用位置 |
| --- | --- | --- |
| `queue.max_attempts` | 2 | 任务 `max_attempts` 上限，`cmd_scan` 中以该值入队 |
| `queue.retry_delay_seconds` | 60 | Worker 异常路径计算 `next_run_at` |
| `queue.workers` | 1 | `cmd_run` 中 `workers = args.workers or qcfg.get("workers", 1)`；Web 侧同样读取 |
| `queue.login_check_interval` | 30 | Web 侧 `LoginMonitor` 周期检查账号登录状态，避免频繁打开浏览器 |

此外，`browser.channel/headless/mode` 影响是否有头运行及窗口最小化策略（线上模式下新页最小化），进而影响人工验收体验；这些不是 `queue` 字段，但与调度交互密切。

**章节来源**
- [config.yaml:1-26](file://config.yaml#L1-L26)
- [cli.py:247-275](file://publisher/cli.py#L247-L275)
- [app.py:71-84](file://publisher/web/app.py#L71-L84)
- [app.py:340-380](file://publisher/web/app.py#L340-L380)

## 依赖关系分析
任务相关模块之间的依赖呈现清晰的分层：

```mermaid
graph LR
    models["models.py"] --> queue["queue.py"]
    config["config.py"] --> queue
    queue --> events["events.py"]
    browser["browser.py"] --> queue
    worker["worker.py"] --> queue
    worker --> browser
    worker --> models
    worker --> events
    cli["cli.py"] --> queue
    cli --> worker
    web["web/app.py"] --> queue
    web --> worker
    plugins["_common.py"] --> worker
```

- `queue.py` 仅依赖 `models.PublishTask` 与标准库/SQLite，低耦合。
- `worker.py` 向上聚合 `queue`、`browser`、`models`、`events` 与平台插件，是调度中枢。
- CLI 与 Web 都是外部装配点，均通过 `load_config` 读取 `queue` 配置。

**图表来源**
- [queue.py:1-247](file://publisher/queue.py#L1-L247)
- [worker.py:1-231](file://publisher/worker.py#L1-L231)
- [cli.py:1-447](file://publisher/cli.py#L1-L447)
- [app.py:1-747](file://publisher/web/app.py#L1-L747)

## 性能考量
- 数据库层面：`PRAGMA journal_mode=WAL`、`check_same_thread=False` 与显式 `_lock` 保证了多线程写队列的安全性与吞吐量；`idx_tasks_claim(status,next_run_at,id)` 让 `claim_next` 在高吞吐下仍快速命中。
- 线程池：`workers` 限制并发度，结合账号锁（`_account_lock`），真实并行来自不同账号之间。对于单账号场景，实际并发为 1，符合“浏览器互斥”要求。
- 轮询成本：`run_forever` 在无任务时休眠 `poll_interval`，避免忙轮询。Web 模式固定 `5.0s`，CLI 可通过 `--interval` 指定。
- 重试退避：`retry_delay_seconds` 越大，数据库中被延迟占位的任务越少，降低 `claim_next` 的筛选压力。
- 截图开销：`report_progress` 在每次进度上报时可能落盘截图，建议在高刷屏率场景下按需采样。

## 故障排查指南
- **大量任务卡在 `running`**：进程崩溃导致遗留，`TaskQueue.__init__` 已自动将其回滚为 `pending`。若发现仍有异常，可用 `queue.retry(all_failed=True)` 批量重置。
- **无限重试**：检查 `max_attempts` 与 `retry_delay_seconds`；确认失败原因是否为 `NonRetryableError`（这类异常本就不应重试，若业务逻辑误抛也会走 `retryable=False`）。
- **账号未登录**：查看 `bus` 推送的 `account_login` 事件，使用 `python -m publisher login --account <name>` 重新登录，或使用 `cmd_check` 检查状态。
- **并发冲突**：同账号任务会被 `_account_lock` 串行；若出现并发抢占，应增大 `workers` 仅在多账号场景才真正生效。
- **日志缺失**：异常会落盘到 `data/logs/task_<id>_<time>.log`，优先查看该文件定位上层插件堆栈。

**章节来源**
- [queue.py:30-60](file://publisher/queue.py#L30-L60)
- [queue.py:201-232](file://publisher/queue.py#L201-L232)
- [worker.py:125-140](file://publisher/worker.py#L125-L140)

## 结论
任务队列与 Worker 调度采用 SQLite + 线程池 + 事件总线的经典组合：`TaskQueue` 负责状态机与幂等重试，`Worker` 负责并发调度与浏览器资源互斥，`EventBus` 打通 Web 实时预览。通过 `queue.*` 配置即可调整重试上限、重试延迟与工作线程数；账号级浏览器锁保证安全性；`hold_seconds` 在运行期提供人工验收窗口。遵循附录中的安全红线，可在生产环境中稳定地自动化发布视频。

## 附录：安全红线与最佳实践
以下为本项目的硬性约束，违反可能导致他人任务被误删或系统行为异常：

1. **严禁批量删除他人任务**：禁止对 `tasks` 表执行全表或无精确条件的 `UPDATE/DELETE`（例如 `WHERE status='pending'` 不带 `id` 列表）。所有变更必须限定在调用方自己创建的任务 ID 上。
2. **只能按自己创建的任务 ID 精确删除**：若需删除，应通过 `TaskQueue.cancel([task_id])` 或显式的 `UPDATE ... WHERE id=? AND owner=?` 语义（需在接口侧补充归属校验）执行，且必须有操作人身份上下文。
3. **不能干扰用户鼠标与焦点**：Worker 使用的浏览器必须通过独立的 profile 目录运行；插件不得主动把窗口置顶抢焦点，不得调用系统级热键；`online` 模式下新窗口自动最小化，`dev` 模式最大化以便观察但不抢占前台。
4. **重试可控**：不要为了“兜底”而把 `max_attempts` 设得过大；对确定性失败（如文件不存在、账号未登录）请使用 `NonRetryableError`。
5. **进度可观测**：插件应持续调用 `report_progress` / `update_progress`，让 `step` 与 `progress` 及时反映真实进度，便于超时判定。
6. **截图留痕**：成功时尽量携带截图或引用 `last_shot_holder` 中的路径，便于事后回溯。

**章节来源**
- [queue.py:140-190](file://publisher/queue.py#L140-L190)
- [worker.py:160-200](file://publisher/worker.py#L160-L200)
- [browser.py:20-80](file://publisher/browser.py#L20-L80)
- [_common.py:75-113](file://plugins/_common.py#L75-L113)