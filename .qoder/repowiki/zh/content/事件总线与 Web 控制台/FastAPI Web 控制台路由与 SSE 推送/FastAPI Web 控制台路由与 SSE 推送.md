# FastAPI Web 控制台路由与 SSE 推送

<cite>
**本文档引用的文件**
- [publisher/web/app.py](file://publisher/web/app.py)
- [publisher/web/live_stream.py](file://publisher/web/live_stream.py)
- [publisher/events.py](file://publisher/events.py)
- [publisher/models.py](file://publisher/models.py)
- [publisher/queue.py](file://publisher/queue.py)
- [publisher/config.py](file://publisher/config.py)
- [publisher/web/__main__.py](file://publisher/web/__main__.py)
</cite>

## 目录
1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能考虑](#性能考虑)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 引言
本章面向「FastAPI Web 控制台路由与 SSE 推送」，聚焦视频发布工作台在浏览器中的运行入口、状态对象生命周期、静态资源、API 契约以及实时事件推送实现。读者无需深入源码细节即可理解服务如何对外提供任务队列、素材扫描、登录态管理、MJPEG 直播预览和事件订阅能力，并可根据文档进行对接或排障。

## 项目结构
Web 控制台的代码集中在 `publisher/web` 包中：应用创建、请求路由与 `WebState` 状态对象位于 `app.py`；MJPEG 直播流中心位于 `live_stream.py`；进程内消息总线 `EventBus` 位于根级 `events.py`；任务模型、任务队列、配置加载分别由 `models.py`、`queue.py`、`config.py` 提供；程序入口脚本为 `__main__.py`。启动时默认监听本地主机与端口 8765，可通过命令行参数调整主机、端口及是否自动打开浏览器。

```mermaid
graph TB
    A["命令行入口<br/>web/__main__.py"] --> B["FastAPI 应用工厂<br/>web/app.py create_app"]
    B --> C["WebState 状态对象<br/>配置/插件/队列/白名单/Worker/LiveStreamHub"]
    B --> D["静态资源<br/>index.html + /static"]
    B --> E["路由集合<br/>/api/state, /api/scan, /api/upload, /api/enqueue,<br/>/api/worker/*, /api/accounts/*,<br/>/api/media, /api/live/*, /api/events"]
    C --> F["EventBus 进程内总线<br/>events.py"]
    C --> G["LiveStreamHub MJPEG 流中心<br/>web/live_stream.py"]
    C --> H["TaskQueue 持久化队列<br/>queue.py"]
```

**图表来源**
- [publisher/web/__main__.py:1-24](file://publisher/web/__main__.py#L1-L24)
- [publisher/web/app.py:300-335](file://publisher/web/app.py#L300-L335)
- [publisher/web/live_stream.py:201-328](file://publisher/web/live_stream.py#L201-L328)
- [publisher/events.py:1-51](file://publisher/events.py#L1-L51)
- [publisher/queue.py:1-100](file://publisher/queue.py#L1-L100)
- [publisher/config.py:1-107](file://publisher/config.py#L1-L107)

**小节来源**
- [publisher/web/__main__.py:1-24](file://publisher/web/__main__.py#L1-L24)
- [publisher/web/app.py:1-100](file://publisher/web/app.py#L1-L100)

## 核心组件
- `WebState` 负责一次进程内全局状态的初始化与管理：加载配置、发现平台插件、创建 `TaskQueue`、准备 inbox 与截图目录、维护允许被媒体接口访问的 `allowed_roots` 白名单、启动 Worker 线程池、初始化 `LiveStreamHub`、守护账号登录态同步循环。
- `create_app` 工厂函数创建 `FastAPI` 实例，注入生命周期钩子、挂载静态资源、注册全部 API 路由。
- `LiveStreamHub` 按 `task_id` 采集浏览器屏幕帧，通过质量预设切换分辨率，并在多客户端之间广播分片帧。
- `EventBus` 提供进程内发布/订阅通道、日志历史队列、安全批量投递机制，支撑 `/api/events` 的 SSE 推送。

**小节来源**
- [publisher/web/app.py:46-120](file://publisher/web/app.py#L46-L120)
- [publisher/web/app.py:300-340](file://publisher/web/app.py#L300-L340)
- [publisher/web/live_stream.py:201-328](file://publisher/web/live_stream.py#L201-L328)
- [publisher/events.py:1-51](file://publisher/events.py#L1-L51)

## 架构总览
下图展示 Web 控制台从请求到事件回流的端到端流程：HTTP 请求进入 FastAPI 路由后委托给 `WebState`；状态对象可能调用 Worker、扫描器、任务队列与平台插件；结果或进度事件经 `EventBus` 发布，SSE 消费者在浏览器中以 `text/event-stream` 接收。

```mermaid
sequenceDiagram
    participant U as "浏览器前端"
    participant S as "FastAPI Server"
    participant R as "路由处理器"
    participant W as "WebState"
    participant Q as "TaskQueue"
    participant E as "EventBus"
    participant L as "LiveStreamHub"

    U->>S: GET /api/events
    S->>R: 进入 SSE 路由
    R->>E: bus.subscribe()
    E-->>R: 事件队列
    R-->>U: text/event-stream hello(最近200条日志)
    loop 心跳与事件
        R->>E: q.get(timeout=15)
        E-->>R: log / account_login / tasks_changed 等
        R-->>U: data: json
        alt 无事件超时
            R-->>U: : heartbeat
        end
    end
    U->>S: POST /api/enqueue
    S->>R: enqueue_items
    R->>W: build_task_for_platform + plugin.validate
    R->>Q: queue.enqueue(task)
    Q-->>R: id
    R->>E: publish tasks_changed
    R-->>U: created/skipped/rejected
```

**图表来源**
- [publisher/web/app.py:600-650](file://publisher/web/app.py#L600-L650)
- [publisher/events.py:12-51](file://publisher/events.py#L12-L51)
- [publisher/queue.py:55-95](file://publisher/queue.py#L55-L95)

## 详细组件分析

### WebState 状态对象
`WebState` 在构造阶段完成如下职责：读取配置文件，解析基础目录；根据扩展插件目录发现 `bilibili`、`douyin` 等 `PublishTask` 所需平台插件；初始化 SQLite 任务队列 `TaskQueue`，落库路径位于应用数据目录下的 `data/queue.db`；准备 inbox 与截图目录；建立 `allowed_roots` 白名单，包括当前 inbox 与 `data` 目录，避免外部任意路径上传至静态目录或被媒体接口越权读取；创建 Worker 相关锁与选项；维护 `account_logged_in`、检查时间戳以及登录守卫；构建 `LiveStreamHub`。

```mermaid
flowchart TD
    A["WebState.__init__"] --> B["load_config"]
    B --> C["discover_plugins"]
    C --> D["TaskQueue(data/queue.db)"]
    D --> E["default_inbox 创建"]
    E --> F["allowed_roots 加入 inbox 与 data"]
    F --> G["Worker 选项: workers/headless/browser_mode/dry_run_override/hold_seconds"]
    G --> H["LiveStreamHub()"]
    H --> I["账户登录守卫与守护线程预留位"]
```

**图表来源**
- [publisher/web/app.py:46-120](file://publisher/web/app.py#L46-L120)

#### 白名单与媒体安全
`is_media_allowed` 会尝试解析目标路径是否为真实文件，并逐层判断是否位于任一 `allowed_roots` 白名单根目录下。若不在白名单内，则回退扫描最近任务记录（最多 500 条）中的 `video_path`、`cover_path`、`screenshot` 以及 `extra.cover_43/169/34` 字段对应的路径，以放行数据库已验证过的素材。这是防止路径遍历的核心安全检查点，任何 `/api/media` 访问必须先经过该校验，否则返回 `403`。

**小节来源**
- [publisher/web/app.py:88-118](file://publisher/web/app.py#L88-L118)

#### Worker 生命周期
`worker_status` 返回当前线程存活情况及合并后的 `worker_opts`。`start_worker` 内部使用 `_worker_lock` 防止重复启动；将传入的非空参数覆盖默认项，其中 `browser_mode` 需归一化、`headless` 强制转为布尔值、`dry_run_override` 必须保留显式传参语义。后台工作线程执行两种模式：
- `once`：仅执行一轮任务处理并上报本次完成数量。
- `daemon`：以固定间隔持续轮询队列直至停止事件触发。

线程退出前统一发布 `worker_state` 并写入日志，保障 UI 能感知运行变化。

**小节来源**
- [publisher/web/app.py:121-185](file://publisher/web/app.py#L121-L185)

#### 账号登录态守护循环
登录态同步包含三个关键点：
- `start_login_sync_loop`：首次启动或已停止时新建同步线程与消息监听线程，清理停止标志并循环检测。每次周期最多发起一次 `check_accounts_async(manual=False)`；其余时间用于等待停止信号，睡眠时长控制在区间 `[min(5.0, max(1.0, login_check_interval / 4)), ∞]` 以内，兼顾响应速度与控制 CPU。
- `check_accounts_async`：先取所有未处于登录中或未检测中的账号，再排除正在被 Worker 使用的账号；对合法待检账号逐个开启无头浏览器上下文调用 `plugin.is_logged_in`，将变更通过 `_set_account_status` 发布为 `account_login` 事件。
- `start_login`：拒绝已运行登录流程、已被 Worker 占用、未找到平台插件等场景；随后通过带窗口上下文调用 `plugin.login`，并将结果与错误统一归入 `_set_account_status`。

最终由 `stop_login_sync` 释放所有循环线程。

**小节来源**
- [publisher/web/app.py:186-300](file://publisher/web/app.py#L186-L300)

### 生命周期 lifespan
生命周期通过 `@asynccontextmanager` 在应用启动与关闭时分别执行登录态守护循环、`LiveStreamHub.start()`，并在 `yield` 之后顺序执行关闭逻辑：停止登录同步、停止直播_hub、停止 Worker、关闭任务队列连接。这保证了事件总线不再消费、直播帧采集线程能够回收、SQLite 连接被释放，从而避免僵尸线程与句柄泄漏。

```mermaid
stateDiagram-v2
    [*] --> 初始化
    初始化 --> 登录态守护循环 : lifespan 启动
    登录态守护循环 --> 直播Hub启动 : start_login_sync_loop 完成
    直播Hub启动 --> 提供服务 : yield
    提供服务 --> 停止登录同步 : lifespan 结束
    停止登录同步 --> 停止直播Hub
    停止直播Hub --> 停止Worker
    停止Worker --> 关闭队列连接
    关闭队列连接 --> [*]
```

**图表来源**
- [publisher/web/app.py:300-315](file://publisher/web/app.py#L300-L315)

**小节来源**
- [publisher/web/app.py:300-315](file://publisher/web/app.py#L300-L315)

### 静态资源
应用默认提供以下静态能力：
- `GET /`：返回模板主页 `index.html`。
- `app.mount('/static', ...)`：将同目录下的 `static` 目录暴露为静态文件服务，前端 JS/CSS 等资源可相对引用 `/static/...`。

由于 `STATIC_DIR` 直接指向当前模块所在目录的 `static` 子目录，新增图片、脚本或样式后浏览器刷新即可生效，无需改动 Python 路由。

**小节来源**
- [publisher/web/app.py:310-320](file://publisher/web/app.py#L310-L320)

### 路由清单与契约

| HTTP 方法与 URL | 主要参数 | 成功响应体关键字段 | 失败与异常 |
|---|---|---|---|
| `GET /` | — | HTML 文档 `index.html` | — |
| `GET /api/state?limit=80` | `limit`，默认 80 | `counts`、`tasks`、`worker`、`accounts`、`plugins`、`inbox_dir`、`scan_recursive`、`default_platforms`、`live_streams` | — |
| `GET /api/scan?dir=&recursive=` | `dir`、`recursive`（可省略由配置决定） | `dir`、`items[]`（含每素材 `cover_previews`） | 扫描异常时 `400` |
| `POST /api/upload` | Query `filename`、multipart 表单正文 | `saved`、`name` | 后缀不匹配 `400` |
| `POST /api/enqueue` | 请求体 `EnqueueRequest{ items[], force }` | `created`、`skipped`、`rejected` | — |
| `POST /api/worker/start` | 请求体 `WorkerStartRequest{ mode, workers, headless, browser_mode, dry_run_override, hold_seconds }` | `ok`、`worker` | `mode` 非法 `400`；已运行 `409` |
| `POST /api/worker/stop` | — | `ok`、`worker` | — |
| `POST /api/tasks/retry` | 请求体 `IdsRequest{ ids[], all_failed }` | `ok`、`count` | — |
| `POST /api/tasks/cancel` | 请求体 `IdsRequest{ ids[] }` | `ok`、`count` | — |
| `POST /api/accounts/{account_name}/login?timeout=` | 路径 `account_name`、Query `timeout`，默认 300 | `ok`、`message` | 账号不存在/被占用/已在登录中时 `400` |
| `POST /api/accounts/check` | — | `ok`、`message` | — |
| `GET /api/media?path=&Range=` | Query `path`、Header `Range` | `200` 全量流或 `206` 分片流、`Accept-Ranges`、`Content-Range` | 越界 `403`；范围无效 `416` |
| `GET /api/live/status` | — | `streams` | — |
| `GET /api/live/mjpg/{task_id}?q_preset=&q=` | 路径 `task_id`、可选质量预设 | `multipart/x-mixed-replace; boundary=liveframe` 二进制帧 | 无活跃流时返回空帧序列 |
| `GET /api/events` | — | `text/event-stream`，首帧携带最近 200 条日志，后续 `data:` 事件，空闲时发 `heartbeat` | — |

#### `/api/state`
聚合当前控制台快照：队列计数、最近任务列表、Worker 状态、已配置账号及其登录态、可用平台插件名与显示名、inbox 目录、扫描递归开关、默认平台集合、直播流状态。`accounts` 中的每个条目包含账号名、平台键、是否已登录、是否正在登录、是否正在检测、最近一次检查时间。

**小节来源**
- [publisher/web/app.py:322-355](file://publisher/web/app.py#L322-L355)

#### `/api/scan`
按目录扫描素材，将每个素材展开为可提交任务所需的元信息，同时基于各平台插件的 `build_task_for_platform` 推导封面预览：默认封面、`douyin` 的 4:3/3:4，以及其他平台的 16:9 与 4:3 变体。每份被加入 `cover_previews` 的路径都会加入 `allowed_roots`，使后续 `/api/media` 可直接播放。成功返回的 `dir` 使用绝对路径。

**小节来源**
- [publisher/web/app.py:502-575](file://publisher/web/app.py#L502-L575)

#### `/api/upload`
仅允许特定视频与图片后缀，以及 YAML/JSON 类元数据文件。保存时使用去重序号命名，避免覆盖已有素材，并写入一条用户友好日志。

**小节来源**
- [publisher/web/app.py:577-598](file://publisher/web/app.py#L577-L598)

#### `/api/enqueue`
逐项构造 `ScannedAsset`，依据 `platforms` 或默认账号集合推送到各个平台。每个平台分支中依次完成：
1. 解析目标账号；
2. `build_task_for_platform` 生成任务字典；
3. 跳过标记任务继续下一条；
4. 合并平台独立的 `tags` 与 `cover_*` 覆盖；
5. 通过 `PublishTask(**built)` 构建模型；
6. 调用 `plugin.validate` 做平台侧强校验；
7. 非强制情况下跳过同一平台/账号/视频的活跃任务；
8. 调用 `queue.enqueue` 入库并收集 `created`。

返回列表包含 `created`、`skipped`、`rejected`，便于前端差异化提示。

**小节来源**
- [publisher/web/app.py:600-650](file://publisher/web/app.py#L600-L650)
- [publisher/models.py:1-48](file://publisher/models.py#L1-L48)
- [publisher/queue.py:1-100](file://publisher/queue.py#L1-L100)

#### Worker 管理
`/api/worker/start` 会先校验 `mode` 取值，仅接受 `daemon` 或 `once`。非法值立即返回 `400`；`start_worker` 内部已在存在活线程时返回失败，上层据此返回 `409`。`/api/worker/stop` 发送停止指令后立即返回最新 Worker 状态，方便前端刷新 UI。

```mermaid
flowchart TD
    Start(["POST /api/worker/start"]) --> CheckMode{"mode 是 daemon/once?"}
    CheckMode -->|否| Err400["返回 400：mode 必须是 daemon 或 once"]
    CheckMode -->|是| TryStart["state.start_worker(options)"]
    TryStart --> Running{"已有存活线程?"}
    Running -->|是| Err409["返回 409：Worker 已在运行中"]
    Running -->|否| RunThread["启动后台工作线程"]
    RunThread --> Done["返回 ok 与 worker 状态"]
```

**图表来源**
- [publisher/web/app.py:652-668](file://publisher/web/app.py#L652-L668)
- [publisher/web/app.py:121-185](file://publisher/web/app.py#L121-L185)

**小节来源**
- [publisher/web/app.py:652-676](file://publisher/web/app.py#L652-L676)

#### 重试与取消
- `/api/tasks/retry`：支持指定任务 ID 列表或 `all_failed=true` 重试所有失败任务，成功后写入日志并返回 `count`。
- `/api/tasks/cancel`：按 ID 取消 `pending` 任务，同样返回实际取消数量。两者共用 `IdsRequest` 数据契约。

**小节来源**
- [publisher/web/app.py:678-690](file://publisher/web/app.py#L678-L690)

#### 账号登录与检查
- `POST /api/accounts/{account_name}/login?timeout=`：超时秒数默认为 300；后端会在几秒内等待可能冲突的检测流程释放后再打开扫码窗口，降低档案抢占风险。
- `POST /api/accounts/check`：手动触发一次账号登录态批量检测。

**小节来源**
- [publisher/web/app.py:250-300](file://publisher/web/app.py#L250-L300)
- [publisher/web/app.py:692-700](file://publisher/web/app.py#L692-L700)

#### `/api/media` 分片播放
该接口支持 Range 协议以满足视频/封面分段播放需求：
- 读取请求头 `Range`，解析字节范围；
- 计算有效 `Content-Range` 与 `Content-Length`；
- 非法范围返回 `416`；
- 文件未被 `allowed_roots` 覆盖时抛出 `403`；
- 使用 MIME 覆盖表优先返回预期类型，避免播放器误判；
- 使用迭代器分批读取，块大小为 64KB，降低内存峰值。

```mermaid
flowchart TD
    A["GET /api/media?path=&Range="] --> B["is_media_allowed(path)"]
    B -->|False| E["返回 403：不在允许预览范围内"]
    B -->|True| C["stat 获取 size<br/>_guess_mime 推断 MIME"]
    C --> D{"请求头含 bytes=?"}
    D -->|是| S["解析起始与终止字节"]
    S --> V{"范围合法?"}
    V -->|否| R["返回 416：Range Not Satisfiable"]
    V -->|是| P["返回 206 StreamingResponse<br/>Content-Range + Content-Length"]
    D -->|否| F["返回 200 全量流<br/>Content-Length"]
```

**图表来源**
- [publisher/web/app.py:440-500](file://publisher/web/app.py#L440-L500)
- [publisher/web/app.py:60-70](file://publisher/web/app.py#L60-L70)

**小节来源**
- [publisher/web/app.py:440-500](file://publisher/web/app.py#L440-L500)

#### `/api/live/status` 与 `/api/live/mjpg/{task_id}`
- `GET /api/live/status`：返回当前活跃的 `streams` 字典，含 `fps`、`viewers`、`streaming` 等指标。
- `GET /api/live/mjpg/{task_id}`：订阅 `LiveStreamHub.subscribe(task_id, quality)`，拿到 `(q, st)` 后通过迭代器按 `--liveframe` 边界逐帧输出。首个 `st.latest` 若非空，先立刻发送一帧，再以 2.5 秒超时的队列阻塞等待新帧；队列空且无最新帧时，若仍在运行则继续循环，直到流关闭。响应头携带 `Cache-Control=no-cache`、`Pragma=no-cache`、`Connection=close`、`X-Accel-Buffering=no`，配合浏览器 MediaSource 渲染。

**小节来源**
- [publisher/web/app.py:357-438](file://publisher/web/app.py#L357-L438)
- [publisher/web/live_stream.py:201-328](file://publisher/web/live_stream.py#L201-L328)

#### `/api/events` SSE
该路由返回 `text/event-stream`，并在首帧通过 `bus.log_history` 回放最近 200 条日志，让前端即使断线重建也能立即恢复可见状态。此后按 `q.get(timeout=15)` 等待事件；15 秒超时则发送 `: heartbeat` 心跳消息；正常事件通过 `json.dumps` 序列化后以 `data:` 协议行推送。头部必须包含 `Connection: keep-alive`、`X-Accel-Buffering: no`、`Cache-Control: no-cache`，以保证反向代理不会缓冲长连接。

**小节来源**
- [publisher/web/app.py:702-722](file://publisher/web/app.py#L702-L722)
- [publisher/events.py:12-51](file://publisher/events.py#L12-L51)

### LiveStreamHub 与 MJPEG 实现要点
`LiveStreamHub` 使用 `threading.Lock` 保护 `_targets` 与 `_streams` 两个映射，避免并发读写。核心行为如下：
- `subscribe(task_id, quality)` 返回队列与任务流对象；若对应 `_TaskStream` 不存在则创建，并同时保证采集线程已启动。
- 子队列最大长度为 2，当子队列已满时会清空旧帧，确保客户端尽可能看到最新画面而不至于堆积阻塞。
- 质量预设支持 `png`、`hd`、`sd`，不同预设具有不同最大宽高、格式与最小发射间隔；修改预设时若底层 WebSocket 已连接则会主动关闭并重连。
- 帧抓取过程通过 DevTools `Page.screencastFrame` 回调取得 base64 图像，解码后更新 `latest`，并在最近 3 秒滑动窗口上估算 FPS。
- 当没有观众或目标标记不活跃时，延迟 2.5~6 秒后才真正退出采集线程，减少频繁建连带来的浏览器与网络抖动。

```mermaid
classDiagram
    class LiveStreamHub {
        -dict _targets
        -dict _streams
        -Event _stop
        -bool _started
        +start() void
        +stop() void
        +status() dict
        +subscribe(task_id, quality) (queue, TaskStream)
        +unsubscribe(task_id, queue) void
    }
    class _TaskStream {
        -int task_id
        -str quality
        -dict _target
        -set _subs
        -Thread _thread
        -tuple latest
        -float fps
        +set_quality(q) void
        +update_target(info) void
        +mark_inactive() void
        +add_sub(queue) void
        +remove_sub(queue) void
        +ensure_thread() void
        +is_running() bool
        +close() void
    }
    class EventBus {
        -set _subscribers
        -deque log_history
        +publish(type, data) dict
        +log(msg, task_id, level) void
        +subscribe() Iterator[queue]
    }

    LiveStreamHub --> _TaskStream : "按 task_id 维护"
    LiveStreamHub --> EventBus : "消费 live_stream 事件"
```

**图表来源**
- [publisher/web/live_stream.py:201-328](file://publisher/web/live_stream.py#L201-L328)
- [publisher/events.py:1-51](file://publisher/events.py#L1-L51)

**小节来源**
- [publisher/web/live_stream.py:201-328](file://publisher/web/live_stream.py#L201-L328)

### Web vs Python 热更新差异
- 修改 `index.html` 或其引入的资源：浏览器刷新后即可生效，因为静态文件直接由 `StaticFiles` 提供，不经过 Python 解释器缓存。
- 修改 `.py` 源文件：FastAPI 默认不重载，必须重启服务。推荐在编辑器中设置独立运行终端，调试完成后再次运行入口脚本即可。

**小节来源**
- [publisher/web/app.py:310-320](file://publisher/web/app.py#L310-L320)
- [publisher/web/__main__.py:1-24](file://publisher/web/__main__.py#L1-L24)

### 前端对接指南
建议在 JavaScript 侧采用以下步骤：
1. 使用 `new EventSource('/api/events')` 建立事件订阅；
2. 首次收到 `type === 'hello'` 后，把 `data.logs` 渲染为控制台日志，并作为断线重连时的初始历史；
3. 监听业务事件，如 `tasks_changed`、`account_login`、`worker_state`，按需刷新任务表格、账号登录图标与 Worker 按钮；
4. 需要查看实时画面时，向 `/api/live/mjpg/{task_id}` 发起 `GET`，并以 `q_preset=hd` 或 `sd` 控制质量；如需兼容部分客户端也可用 `q` 替代；
5. 对于视频与封面，通过 `/api/media?path=<URL编码绝对路径>` 拉取，必要时发送 `Range` 头部请求 206 分段；
6. 断线时保持指数退避重连，并在下次 `hello` 事件里增量补齐丢失的日志，而不重新发起历史全量查询。

**小节来源**
- [publisher/web/app.py:702-722](file://publisher/web/app.py#L702-L722)
- [publisher/web/app.py:357-438](file://publisher/web/app.py#L357-L438)

## 依赖关系分析
Web 应用对外暴露的路由并不直接耦合具体平台逻辑，而是依赖以下模块：
- `PublisherTask` 与 `PublishOptions` 作为任务模型；
- `TaskQueue` 提供持久化队列、重试与取消语义；
- `EventBus` 提供进程内事件分发与日志历史；
- `LiveStreamHub` 提供直播采集与广播；
- `config.py` 提供配置合并、账户解析与资料目录定位。

```mermaid
graph LR
    App["web/app.py 路由层"] --> Queue["queue.TaskQueue"]
    App --> Models["models.PublishTask"]
    App --> Events["events.EventBus"]
    App --> Config["config.load_config / resolve_*"]
    App --> Hub["web/live_stream.LiveStreamHub"]
    Hub --> Bus["publisher.events.bus"]
```

**图表来源**
- [publisher/web/app.py:1-45](file://publisher/web/app.py#L1-L45)
- [publisher/web/live_stream.py:1-15](file://publisher/web/live_stream.py#L1-L15)
- [publisher/events.py:1-12](file://publisher/events.py#L1-L12)
- [publisher/config.py:75-107](file://publisher/config.py#L75-L107)

**小节来源**
- [publisher/web/app.py:1-45](file://publisher/web/app.py#L1-L45)
- [publisher/queue.py:1-40](file://publisher/queue.py#L1-L40)
- [publisher/models.py:1-48](file://publisher/models.py#L1-L48)

## 性能考虑
- SSE 使用长连接 + 心跳，避免轮询造成的请求洪泛；`bus.subscribe` 内部队列有上限，溢出时会自动丢弃落后客户端，因此前端应尽量避免长时间挂起连接后一次性积压大量历史。
- `LiveStreamHub` 仅在有人订阅时建立底层屏幕采集线程；队列长度限制为 2，可抑制突发流量。
- Worker 后台线程采用守护线程设计，随主进程退出而销毁；`run_forever` 使用 5 秒轮询间隔，避免空转。
- `/api/media` 使用 64KB 块迭代读取，适合较大视频片段播放，同时依赖操作系统级文件缓存。
- `TaskQueue` 使用 SQLite WAL 模式，并发读取与追加更高效，并在进程重启时将遗留的 `running` 任务重新置为 `pending`，提高恢复稳定性。

## 故障排查指南
- **SSE 断开后无重连**：确认浏览器侧已捕获 `open`/`error` 并重连；检查后端是否正确返回 `text/event-stream`、`Connection: keep-alive`、`X-Accel-Buffering: no`；观察连续 15 秒是否收到 `heartbeat`。
- **只有日志，没有任务与账号事件**：说明 `EventBus` 未收到相关业务事件；优先通过 `/api/state` 核对 `counts`、`tasks`、`accounts`；确认 `/api/worker/start` 已成功且 `worker.running` 为真。
- **Worker 未启动时无事件**：若 `worker.running` 为 `false`，队列不会自动出队，此时即使 `/api/enqueue` 成功，也不会有运行态事件；应先调用 `/api/worker/start`。
- **端口 8765 占用**：`__main__.py` 默认监听 8765；可使用 `--host` 与 `--port` 调整，或用系统工具查找并释放占用进程。
- **`/api/scan` 路径越界 403 或 400**：扫描本身可能因权限问题抛出异常并被包装为 `400`；扫描成功后其目录会被加入 `allowed_roots`，但 `/api/media` 的 403 仍取决于文件是否在白名单或任务记录中；请检查 `dir` 是否为绝对路径或与 `_base_dir` 合并后的路径是否存在。
- **`/api/upload` 类型拒绝**：正则仅放行常见视频、图片与 YAML/JSON 后缀；请确认 `filename` 符合期望，并通过 `saved` 字段获取落盘位置。
- **账号扫码报“Worker 正在使用该账号”**：说明任务仍在执行，请先等待任务完成或调用 `/api/worker/stop` 后再尝试登录。
- **MJPEG 画面为空白**：确认 `/api/live/status` 中对应任务的 `active` 为 `true`；检查 `streaming` 与 `fps`；可在无活跃帧时观察是否正常回落至 `st.latest` 或等待下一帧。

**小节来源**
- [publisher/web/app.py:702-722](file://publisher/web/app.py#L702-L722)
- [publisher/web/app.py:502-598](file://publisher/web/app.py#L502-L598)
- [publisher/web/app.py:652-690](file://publisher/web/app.py#L652-L690)
- [publisher/web/__main__.py:9-24](file://publisher/web/__main__.py#L9-L24)

## 结论
本章节梳理了 FastAPI Web 控制台的状态初始化、生命周期、静态资源与完整 API 契约，并给出了 SSE、MJPEG、Range 分片、Worker 管理与白名单安全的落地实现要点。对外接口在保证安全边界的同時，为前端提供了统一的实时事件通道与媒体播放方式；结合 `index.html` 的热更新特性，开发者可以在不重启服务的条件下快速调整界面体验。若遇到连接、路径或端口相关问题，可按故障排查部分的逐项指引定位，并在必要时通过 `/api/state` 与 `/api/live/status` 观察整体运行态势。