# 事件总线与 Web 控制台

<cite>
**本文档引用的文件**
- [events.py](file://publisher/events.py)
- [app.py](file://publisher/web/app.py)
- [live_stream.py](file://publisher/web/live_stream.py)
- [index.html](file://publisher/web/static/index.html)
- [worker.py](file://publisher/worker.py)
- [queue.py](file://publisher/queue.py)
</cite>

## 目录
1. [简介](#简介)
2. [项目结构（Web 层）](#项目结构web-层)
3. [核心组件：EventBus 进程内发布/订阅总线](#核心组件eventbus-进程内发布订阅总线)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能考虑](#性能考虑)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 简介

本章聚焦于"视频发布工作台"中负责**实时状态广播**与**浏览器前端交互**的两条主线：

- **后端侧**：`publisher/events.py` 中的 `EventBus` 提供了进程内发布/订阅总线，所有模块通过它对外广播日志、任务变更、Worker 生命周期、账号登录态与实时画面等信息；`publisher/web/app.py` 基于 FastAPI 暴露 REST 接口与 SSE（Server-Sent Events）推送流。
- **前端侧**：`publisher/web/static/index.html` 通过 `EventSource` 订阅 `/api/events`，根据 task 状态刷新列表、按需发起截图轮询或 MJPEG 实时流请求。

理解这两部分后，读者可以回答以下关键问题：为什么修改 HTML 能即时生效而修改 Python 需要重启？为什么 SSE 会断开？为什么 Worker 未恢复时看不到任何事件？

## 项目结构（Web 层）

与事件总线直接相关的源码按职责分层如下：

```mermaid
graph TB
    subgraph "浏览器前端 index.html"
        FE["EventSource 客户端<br/>订阅 /api/events"]
        UI["任务列表 / 素材库 / 日志面板"]
        MJPEG["img 标签<br/>GET /api/live/mjpg/{task_id}"]
    end

    subgraph "FastAPI 服务 app.py"
        SSE["SSE 路由 /api/events"]
        API["REST 路由<br/>/api/state /api/scan /api/enqueue<br/>/api/worker/start|stop<br/>/api/accounts/* /api/tasks/*"]
        MEDIA["/api/media (Range 分片)"]
        LIVE["/api/live/mjpg/{task_id}"]
        WS["StreamingResponse (multipart/x-mixed-replace)"]
    end

    subgraph "LiveStreamHub live_stream.py"
        HUB["LiveStreamHub<br/>+ _TaskStream"]
        CDP["CDP WebSocket<br/>Page.startScreencast"]
    end

    subgraph "事件总线 events.py"
        BUS["EventBus 单例 bus"]
        LOG["log_history"]
    end

    subgraph "队列与执行器 queue.py + worker.py"
        Q["TaskQueue"]
        W["Worker"]
    end

    FE --> SSE
    FE --> API
    FE --> MEDIA
    MJPEG --> LIVE
    SSE --> BUS
    API --> BUS
    API --> Q
    API --> W
    API --> HUB
    HUB --> CDP
    Q --> BUS
    W --> BUS
```

**图源**
- [app.py:500-747](file://publisher/web/app.py#L500-L747)
- [live_stream.py:1-200](file://publisher/web/live_stream.py#L1-L200)
- [events.py:1-51](file://publisher/events.py#L1-L51)

**本节源**
- [app.py:1-200](file://publisher/web/app.py#L1-L200)
- [index.html:200-400](file://publisher/web/static/index.html#L200-L400)

## 核心组件：EventBus 进程内发布/订阅总线

### 设计要点

`EventBus` 是一个**进程内**的发布/订阅总线，被所有模块共享。它的核心特点是：

1. **全局单例**：文件末尾导出 `bus = EventBus()`，各处直接 `from publisher.events import bus` 使用，避免重复创建实例。
2. **线程安全**：内部持有一个 `threading.Lock()`，`publish` 与 `subscribe` 的注册/注销均加锁保护。
3. **顺序号与时间戳**：每次发布自增 `_seq`，并记录 `ts`（`time.time()`），便于前端排序与去抖。
4. **日志历史**：`log_history` 是 `deque(maxlen=history_size)`，默认保留最近 500 条日志；仅当事件类型为 `"log"` 时才入队，避免污染历史记录。
5. **消费者丢弃机制**：若某个订阅者的队列已满（`queue.Full`），该队列会被自动从 `_subscribers` 中剔除，防止阻塞整个 `publish` 流程。

### 关键方法说明

| 方法 | 作用 | 返回值 / 上下文 |
| --- | --- | --- |
| `publish(event_type, data)` | 分发事件到全部订阅者 | 返回事件字典 `{"seq","type","ts","data"}` |
| `log(message, task_id=None, level="info")` | 便捷方式写入一条日志事件 | 无返回值 |
| `subscribe()` | 以上下文管理器形式获取订阅队列 | 返回 `queue.Queue(maxsize=500)` |

### 支持的事件类型及其载荷字段

| 事件类型 | 触发方 | 载荷字段（`data`） | 用途 |
| --- | --- | --- | --- |
| `log` | 各模块通用 | `message`、`task_id`、`level` | 推送到前端日志面板，同时进入 `log_history` |
| `tasks_changed` | `queue.py` | `action`、`id` | 告知前端任务队列发生变更，需刷新列表 |
| `task_finished` | `worker.py` | `id` | 单个任务已完成，可触发进度清理 |
| `task_progress` | `worker.py` | `id`、`step`、`progress`、`screenshot` | 推送实时步骤与进度百分比，可能附带截图路径 |
| `worker_state` | `worker.py` / `app.py` | `running`、`mode` | 通知 Worker 守护进程启停状态 |
| `account_login` | `app.py` | `account`、`state`、`logged_in`、`source` | 同步账号扫码登录进度与登录结果 |
| `live_stream` | `worker.py` | `state`、`task_id`、`cdp_port` | 通知实时画面会话的开始与结束 |

> 注：`tasks_changed` 由 `queue.py` 在入队、置运行、成功、取消、重试等节点发布；`task_progress` / `live_stream` / `account_login` 由 `worker.py` 在执行过程中发布。

### 观察者模式的使用位置

- **Worker 广播**：`worker.py` 在任务开始、失败、完成、步骤推进时调用 `bus.publish`，让前端能够"零轮询"地更新 UI。
- **Web 端订阅**：`web/app.py` 中 `sse_events()` 通过 `bus.subscribe()` 挂起一个消费循环，把事件序列化为 SSE 数据帧；同时 `WebState` 内部启动 `login_sync_loop`，也用 `bus.subscribe()` 接收 `account_login` 事件并写回 `account_logged_in` 共享状态。
- **LiveStreamHub 接收 CDP 事件**：`live_stream.py` 通过 CDP WebSocket 拉取 `Page.screencastFrame`，封装为帧字节并通过 `Queue` 下发给正在订阅的前端连接。

**本节源**
- [events.py:1-51](file://publisher/events.py#L1-L51)
- [queue.py:94-231](file://publisher/queue.py#L94-L231)
- [worker.py:92-231](file://publisher/worker.py#L92-L231)

## 架构总览

整体数据流可分为三股：**事件总线（SSE）**、**媒体接口（media/livestream）**、**REST 控制接口**。

```mermaid
sequenceDiagram
    participant 前端 as "前端 index.html"
    participant 路由 as "FastAPI app.py"
    participant 总线 as "EventBus bus"
    participant 队列 as "TaskQueue"
    participant 执行器 as "Worker"
    participant 画布 as "LiveStreamHub"

    前端->>路由: GET /api/events (EventSource)
    路由->>总线: subscribe()
    总线-->>路由: q (queue.Queue)
    Note over 路由: yield "data: {\"type\":\"hello\",...}" 及历史日志

    执行器->>总线: publish("task_progress", {...})
    总线-->>路由: q.get_nowait()
    路由-->>前端: data: {"type":"task_progress",...}

    前端->>路由: GET /api/state
    路由->>队列: list(limit)
    队列-->>路由: tasks[]
    路由-->>前端: {counts,tasks,worker,accounts,...}

    前端->>路由: GET /api/live/mjpg/{task_id}
    路由->>画布: subscribe(task_id, quality)
    画布-->>路由: sub_q, st
    路由-->>前端: multipart/x-mixed-replace 帧

    前端->>路由: POST /api/enqueue
    路由->>队列: enqueue(task)
    队列-->>路由: task_id
    队列->>总线: publish("tasks_changed")
    路由-->>前端: {created,skipped,rejected}
```

**图源**
- [app.py:500-747](file://publisher/web/app.py#L500-L747)
- [events.py:20-45](file://publisher/events.py#L20-L45)

**本节源**
- [app.py:500-747](file://publisher/web/app.py#L500-L747)
- [index.html:200-400](file://publisher/web/static/index.html#L200-L400)

## 详细组件分析

### 组件 A：EventBus（发布/订阅核心）

`EventBus` 是整条实时通道的基石。它的设计遵循"生产者-队列-消费者"模型：

- `publish` 持有全局锁，生成带 `seq` / `type` / `ts` / `data` 的事件字典；对每个订阅者队列尝试 `put_nowait`，捕获 `queue.Full` 后收集待丢弃的队列并在锁内统一清理。
- `log` 是对 `publish("log", ...)` 的封装，把 message / task_id / level 打包成载荷。
- `subscribe` 是 `contextmanager`：进入时创建 `maxsize=500` 的 `queue.Queue` 并加入集合，退出时在 `finally` 中移除，保证即使消费者异常也不会留下孤儿队列。

```mermaid
classDiagram
    class EventBus {
        -Lock _lock
        -set~Queue~ _subscribers
        -int _seq
        -deque~dict~ log_history
        +publish(event_type, data) dict
        +log(message, task_id, level) void
        +subscribe() Iterator~Queue~
    }
    class TaskQueue {
        +enqueue(...) int
        +list(...) list
        +retry(...) int
        +cancel(ids) int
    }
    class Worker {
        +run_forever(poll_interval)
        +run_once() int
        +stop() void
    }
    class LiveStreamHub {
        +start()
        +stop()
        +subscribe(task_id, quality)
        +unsubscribe(task_id, q)
        +status() dict
    }
    TaskQueue ..> EventBus : "publish('tasks_changed')"
    Worker ..> EventBus : "publish('task_progress'|'worker_state')"
    LiveStreamHub ..> EventBus : "publish('live_stream')"
```

**图源**
- [events.py:9-51](file://publisher/events.py#L9-L51)

**本节源**
- [events.py:1-51](file://publisher/events.py#L1-L51)

---

### 组件 B：FastAPI 应用与路由（`web/app.py`）

`create_app(config_path)` 构建 FastAPI 应用，并通过 `lifespan` 钩子实现资源生命周期管理：

- **启动阶段**：调用 `state.start_login_sync_loop()` 和 `state.live_hub.start()`。
- **关闭阶段**：`state.stop_login_sync()`、`state.live_hub.stop()`、`state.stop_worker()`、`state.queue.close()`。

#### 路由清单

| 方法 | 路径 | 行为摘要 |
| --- | --- | --- |
| `GET` | `/` | 返回静态页 `static/index.html` |
| `mount` | `/static` | 托管静态资源（HTML/CSS/JS） |
| `GET` | `/api/state` | 聚合 `counts`、`tasks`、`worker`、`accounts`、`plugins`、`inbox_dir`、`scan_recursive`、`default_platforms`、`live_streams` |
| `GET` | `/api/live/status` | 输出 `LiveStreamHub.status()` |
| `GET` | `/api/live/mjpg/{task_id}` | 返回 `multipart/x-mixed-replace; boundary=liveframe` 流，供 `<img src>` 直接播放 |
| `GET` | `/api/media` | 按 `Range` 头分块返回视频/图片，含 MIME 校验与 `is_media_allowed` 白名单 |
| `GET` | `/api/scan` | 扫描目录并生成带封面预览的任务项数组 |
| `POST` | `/api/upload` | 接受多格式上传并保存到 inbox |
| `POST` | `/api/enqueue` | 将多个素材逐项构建 `PublishTask` 并加入队列 |
| `POST` | `/api/worker/start` | 启动 / 恢复 Worker 守护线程 |
| `POST` | `/api/worker/stop` | 停止正在运行的 Worker |
| `POST` | `/api/tasks/retry` | 重新入队指定/全部失败任务 |
| `POST` | `/api/tasks/cancel` | 取消指定 pending 任务 |
| `POST` | `/api/accounts/{account_name}/login` | 启动扫码登录窗口 |
| `POST` | `/api/accounts/check` | 异步批量检测登录态 |
| `GET` | `/api/events` | **SSE 推送入口** |

#### 关键实现细节

**SSE 推送接口 `/api/events`**：使用 `StreamingResponse`，中间 `yield` 三条语句：先发送一条 `hello` 事件携带 `log_history[-200:]`，随后循环 `q.get(timeout=15)`，超时时发送心跳 `": heartbeat\n\n"`。返回的 `Content-Type` 为 `text/event-stream`，并带上 `no-cache`、`keep-alive`、`X-Accel-Buffering: no` 等头。

**`POST /api/worker/start`**：验证 `mode` 必须在 `("daemon", "once")` 之间；若已有活跃线程则返回 `409 Conflict`；否则在 `_worker_lock` 下合并参数、构造 `Worker` 实例并启动守护线程。线程入口即 `bus.publish("worker_state", {"running": True, "mode": mode})`，结束处再发一次 `running: False`。

**扫描与入队**：`/api/scan` 调用 `scan_directory(...)` 并动态把扫描出的目录追加进 `allowed_roots`；`/api/enqueue` 逐个 `build_task_for_platform`、`plugin.validate`、`queue.enqueue`，并统计 `created/skipped/rejected`。

**MJPEG 实时画面**：`/api/live/mjpg/{task_id}` 内部嵌套 `stream()` 生成器，先用 `state.live_hub.subscribe(task_id, quality)` 拿到订阅队列与状态对象，若有 `st.latest` 先发一帧，随后 `while True` 消费队列；最后 `finally` 中调用 `unsubscribe` 释放资源。响应 `media_type="multipart/x-mixed-replace; boundary=liveframe"`，头部携带 `Cache-Control: no-cache, no-store, must-revalidate`、`Pragma: no-cache`、`Connection: close`、`X-Accel-Buffering: no`。

#### 类图（WebState 相关）

```mermaid
classDiagram
    class WebState {
        +cfg
        +base_dir
        +plugins
        +queue
        +default_inbox
        +_worker Lock
        +_worker
        +_worker_thread
        +worker_opts
        +account_logged_in
        +account_login_checked_at
        +_login_running set
        +_check_running set
        +_login_guard
        +_login_sync_stop Event
        +_login_sync_thread
        +login_check_interval
        +live_hub
        +is_media_allowed(target) bool
        +worker_status() dict
        +start_worker(opts) bool
        +stop_worker() bool
        +start_login(account_name, timeout) tuple
        +check_accounts_async(manual) tuple
        +start_login_sync_loop() void
        +stop_login_sync() void
        +_set_account_status(name, ok, event_state, source) void
        +_worker_busy_accounts() set
    }
    class EnqueueItem {
        +video_path str
        +cover_path str|None
        +title str
        +description str
        +tags list
        +extra dict
        +platforms list
        +dry_run bool
        +platform_overrides dict
    }
    class EnqueueRequest {
        +items list~EnqueueItem~
        +force bool
    }
    class WorkerStartRequest {
        +mode str
        +workers int|None
        +headless bool|None
        +browser_mode str|None
        +dry_run_override bool|None
        +hold_seconds float|None
    }
    EnqueueRequest *-- EnqueueItem : "包含"
    WebState --> TaskQueue : "持有"
    WebState --> Worker : "启动"
    WebState --> LiveStreamHub : "持有"
```

**图源**
- [app.py:47-199](file://publisher/web/app.py#L47-L199)

**本节源**
- [app.py:47-200](file://publisher/web/app.py#L47-L200)
- [app.py:500-747](file://publisher/web/app.py#L500-L747)

---

### 组件 C：`StreamingResponse` 用于 MJPEG 分发

后端使用 `fastapi.responses.StreamingResponse` 把逐帧字节当作 `multipart/x-mixed-replace` 媒体流推出去，其工作方式如下：

1. **边界帧头**：每帧前拼接 `--liveframe\r\nContent-Type: <mime>\r\nCache-Control: no-cache\r\n\r\n`，形成 HTTP multipart 边界。
2. **帧体**：`item[0]` 为 JPEG/PNG 字节串，`item[1]` 为其 `Content-Type`。
3. **帧尾**：每帧末尾补 `\r\n`，满足 HTTP multipart 规范。
4. **首次帧优先**：若 `st.latest` 存在，立即发出这一帧，保证客户端不会卡在等待首帧。
5. **空队列退避**：`get(timeout=2.5)` 超时视为保活，若无最新帧且会话已停则 `break`，避免无限占用连接。
6. **优雅清理**：`finally` 中调用 `state.live_hub.unsubscribe(task_id, sub_q)`，解除 Hub 端的订阅引用。

前端配合的是原生 `<img src="/api/live/mjpg/{tid}?q=...">`——浏览器会自行把 multipart body 解码为一张张 PNG/JPEG 图片依次替换，无需任何 JS 解析逻辑。画质档位对应 `png` / `hd` / `sd` 三种预置（分辨率、压缩率、采样间隔不同）。

```mermaid
flowchart TD
    Start(["/api/live/mjpg/{task_id}"]) --> SubQ["state.live_hub.subscribe(task_id, quality)"]
    SubQ --> Valid{"sub_q 有效?"}
    Valid -->|否| ReturnEmpty["return（不发送内容）"]
    Valid -->|是| HasLatest{"有 st.latest ?"}
    HasLatest -->|是| SendFirst["发送 first frame"]
    HasLatest -->|否| Loop["循环消费 sub_q"]
    SendFirst --> Loop
    Loop --> GetItem["sub_q.get(timeout=2.5)"]
    GetItem --> IsNone{"item is None?"}
    IsNone -->|是| Break["break"]
    IsNone -->|否| Emit["yield header + item[0] + b'\\r\\n'"]
    Emit --> Loop
    Break --> Cleanup["unsubscribe(task_id, sub_q)"]
    Cleanup --> End(["响应结束"])
```

**图源**
- [app.py:345-395](file://publisher/web/app.py#L345-L395)

**本节源**
- [app.py:345-395](file://publisher/web/app.py#L345-L395)

---

### 组件 D：LiveStreamHub 接收 CDP 事件

`LiveStreamHub` 位于 `publisher/web/live_stream.py`，是 SSE 之外的第二条数据通道（HTTP 直连视频流）的中枢：

- **`_TaskStream`** 表示一个任务的视频流会话，维护订阅队列 `_subs`、CDP 连接 `_ws`、最近帧 `latest`、FPS 指标与空闲判定。
- **空闲回收策略**：`_should_exit` 综合判断是否仍在活跃状态、观看者数量、上次取消时间点；无人观看超过 `VIEWER_IDLE_GRACE`（6s）后回收线程，避免长期占用 CDV WebSocket。
- **CDP 握手**：`_resolve_ws_url` 从 `http://127.0.0.1:{cdp_port}/json/list` 枚举页面，匹配目标 `target_id`、平台域名或直接取首个调试地址。
- **截屏帧处理**：`Page.enable` → `Page.startScreencast`（按画质配置参数），收到 `Page.screencastFrame` 后回发 `Page.screencastFrameAck`，按 `PRESET_INTERVAL` 节流（`png`=0.2s / `hd`=0.1s / `sd`=0.08s）后再解码 base64 数据并发放。

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Connecting : "ensure_thread()"
    Connecting --> Streaming : "CDP 连接成功"
    Streaming --> Idle : "观看者归零达阈值"
    Streaming --> Connecting : "CDP 断线重连"
    Streaming --> Closed : "_closed.set()"
    Idle --> Closed : "close()"
```

**图源**
- [live_stream.py:18-160](file://publisher/web/live_stream.py#L18-L160)

**本节源**
- [live_stream.py:1-200](file://publisher/web/live_stream.py#L1-L200)

---

### 组件 E：前端 `index.html` 的 SSE 订阅与状态刷新

前端脚本通过 `EventSource('/api/events')` 建立长连接，核心回调分支包括：

| 事件 `type` | 前端行为 |
| --- | --- |
| `hello` | 追加 `data.logs` 中的历史日志 |
| `log` | 渲染日志行（含时间、级别、`task_id` 前缀），最多 600 行 |
| `tasks_changed` / `task_finished` | `scheduleLoadState()` 延时 350ms 后拉取 `/api/state` |
| `account_login` | 更新账号卡片状态（`logging_in` / `success` / `failed` / `checked`） |
| `worker_state` | 触发刷新状态 |
| `task_progress` | 更新卡片进度条与步骤描述；若开启自动跟随或选中该任务，更新实时画面 |
| `live_stream` | 维护 `liveStreams` 字典并触发 `syncLiveStream()` |

此外，前端还保持一个 `setInterval(() => loadState(), 15000)`，在 SSE 失效或无新事件时兜底刷新，确保长时间在线的用户界面最终一致。截图轮询通过 `mediaUrl(path) + '&t=' + Date.now()` 防缓存；实时流则用 `img.src = liveStreamUrl(tid)`，带 `v=` 时间戳参数。

```mermaid
flowchart LR
    S1["connectSSE()"] --> S2["EventSource('/api/events')"]
    S2 --> H["onmessage 分支"]
    H --> L["appendLog / renderAccounts"]
    H --> R["scheduleLoadState -> /api/state"]
    H --> V["syncLiveStream -> img.src = /api/live/mjpg/{tid}"]
    R --> I["renderTasks / renderStatChips"]
    I --> V
    T1["setInterval 15s loadState"] --> R
```

**图源**
- [index.html:850-1057](file://publisher/web/static/index.html#L850-L1057)

**本节源**
- [index.html:200-400](file://publisher/web/static/index.html#L200-L400)
- [index.html:650-900](file://publisher/web/static/index.html#L650-L900)
- [index.html:850-1057](file://publisher/web/static/index.html#L850-L1057)

---

### 前端 vs 后端改动须知

| 改动范围 | 是否需重启 | 原因 |
| --- | --- | --- |
| HTML / CSS / JS（`static/index.html` 等） | **否** | 通过 `STATIC_DIR` 下的静态文件直接提供，浏览器加载后即生效 |
| `web/app.py`、`live_stream.py`、`events.py` 等 Python 代码 | **是** | Python 解释器在进程启动时编译 `.pyc`，热重载未被启用 |
| 配置文件 `config.yaml` | **取决于用法** | 若通过命令行传递 `--config-path` 则以 CLI 为准；`WebState.__init__` 只读一次配置 |

> 建议：开发期修改 Python 文件后务必重启服务；修改前端文件后只需刷新网页即可看到效果。

**本节源**
- [app.py:335-345](file://publisher/web/app.py#L335-L345)
- [app.py:47-199](file://publisher/web/app.py#L47-L199)

## 依赖关系分析

```mermaid
graph LR
    EVT["events.EventBus"]
    APP["web.app.create_app"]
    WS["web.app.WebState"]
    Q["queue.TaskQueue"]
    W["worker.Worker"]
    LS["web.live_stream.LiveStreamHub"]
    HTML["static.index.html"]

    HTML --> APP
    APP --> WS
    WS --> Q
    WS --> W
    WS --> LS
    Q --> EVT
    W --> EVT
    WS --> EVT
    LS --> EVT
    EVT -.->|"bus.subscribe()"| APP
```

**图源**
- [events.py:1-51](file://publisher/events.py#L1-L51)
- [app.py:47-199](file://publisher/web/app.py#L47-L199)
- [queue.py:94-231](file://publisher/queue.py#L94-L231)
- [worker.py:92-231](file://publisher/worker.py#L92-L231)

**本节源**
- [app.py:47-199](file://publisher/web/app.py#L47-L199)
- [events.py:1-51](file://publisher/events.py#L1-L51)

## 性能考虑

- **事件消费阻塞防护**：`EventBus._subscribers` 中的每个 `queue.Queue` 均为 `maxsize=500`，一旦积压到满，`publish` 会跳过该消费者并剔除队列，避免某一条慢消费者拖慢全局 `publish`。
- **日志历史有界**：`log_history` 使用 `deque(maxlen=...)`，常驻内存上限固定，不会随运行时长线性增长。
- **SSE 心跳保活**：`/api/events` 的 `q.get(timeout=15)` 在空闲时产出 `: heartbeat` 帧，帮助网络中间设备（如 Nginx、CDN）识别长连接仍活跃。
- **前端轮询去抖**：`scheduleLoadState` 用 `setTimeout(..., 350)` 合并多次事件，避免因密集事件造成频繁全量刷新。
- **MJPEG 流量节制**：`LiveStreamHub` 的 `_push_to_subs` 在 `clear=True` 或队列已满时会清空队列再写入，确保落后帧被丢弃而非堆积；`PRESET_INTERVAL` 按画质档位压制帧率，`sd` 档位最低（0.08s）以降低带宽。
- **空闲资源回收**：`_TaskStream._should_exit` 在无观看者超过 6 秒时终止 CDP 线程，避免长期占用浏览器端口与内存。
- **Range 分片下载**：`/api/media` 通过 `bytes=*-*` 范围头实现大视频文件的惰性读取，分块大小 64 KiB，减少单次内存峰值。

## 故障排查指南

### 问题一：SSE 断开重连

**现象**：前端顶部 "实时通道..." 变为橙色，日志面板不再新增条目。

**成因**：浏览器侧 `EventSource` 出错触发 `onerror`；服务端可能由于反向代理超时、长连接被 GC、或中间网络设备关闭空闲连接。

**处理方式**：
- 浏览器会**自动重试**（这是 `EventSource` 的行为），但不会自动同步断开的历史日志，因此 `hello` 中的 `logs` 只会在新建连接时补齐。
- 前端在 `onerror` 中把状态文案改为 "实时通道重连中..."，属于预期行为。
- 可在网关层设置较长的 `proxy_read_timeout`，并确保 `Keep-Alive` 与 `X-Accel-Buffering: no` 被正确透传（见 `/api/events` 响应头）。
- 若连接迟迟不恢复，检查是否有大量订阅者积压导致 `queue.Full` 触发消费者剔除（极端情况下会导致某次订阅丢包）。

### 问题二：Worker 未恢复导致的无事件

**现象**：页面打开后没有任何日志，也没有任务变更推送。

**成因**：
- `POST /api/worker/start` 返回 `409`，提示 "Worker 已在运行中" —— 上一次实例退出不彻底，残留了 `_worker_thread`。
- 若从未调用过启动接口，`run_target` 中的 `bus.publish("worker_state", ...)` 永远不会执行，SSE 上也就没有 `worker_state` 事件。
- 账号登录后事件不发：`_worker_busy_accounts()` 检测到该账号正被执行中任务，会拒绝扫码，避免档案冲突。

**处理方式**：
- 通过 `POST /api/worker/stop` 强制停止旧线程，再重新调用 `start`。
- 检查 `/api/state` 中 `worker.running` 字段；若为 `False` 且没有日志，说明后台线程未存活。
- 日志中出现 "Worker 异常退出" 说明线程内部抛错，注意查看 `level=error` 的日志行。

### 问题三：端口占用

**现象**：服务无法启动或 Worker 无法连接 CDP。

**成因**：
- FastAPI 默认监听端口已被其他进程占用。
- `LiveStreamHub` 通过 `http://127.0.0.1:{cdp_port}/json/list` 与 Chrome 通信，若 CDP 端口与已有进程冲突，`_resolve_ws_url` 返回 `None`，流会话不会建立。

**处理方式**：
- 更换服务监听端口或关闭占用进程。
- 确认浏览器启动时附加了 `--remote-debugging-port=<port>`，且该端口不被防火墙拦截。
- 检查 `/json/list` 能否正常返回页面列表；若 `cdp_port` 为空，`_resolve_ws_url` 直接返回 `None`，需在 `live_stream` 事件中观察到对应的端口信息。

**本节源**
- [app.py:335-395](file://publisher/web/app.py#L335-L395)
- [live_stream.py:96-160](file://publisher/web/live_stream.py#L96-L160)
- [events.py:20-45](file://publisher/events.py#L20-L45)

## 结论

"事件总线与 Web 控制台"这条链路的核心在于**解耦**：

- `EventBus` 把所有生产事件统一收敛到一个带序号的队列上，Web 端与 `WebState` 各自订阅，互不感知对方的存在；
- `app.py` 用 `StreamingResponse` 同时承担了两条流式职责——SSE 文本流与 MJPEG 媒体流，并把日志历史在初次连接时一次性补齐；
- `index.html` 通过单一 `EventSource` 接入全部实时信号，辅以 15 秒的 `loadState` 兜底轮询，保证了在断线、跨 tab 切换等场景下的最终一致性。

实践中最值得留意的三点：**SSE 断连会自动重连但历史日志只在 `hello` 中补齐**、**Worker 未恢复则 `worker_state` 事件永远不会出现**、以及**前端改 HTML 无需重启、改 Python 必须重启**。掌握这三点后，日常的排障与迭代效率都会显著提升。