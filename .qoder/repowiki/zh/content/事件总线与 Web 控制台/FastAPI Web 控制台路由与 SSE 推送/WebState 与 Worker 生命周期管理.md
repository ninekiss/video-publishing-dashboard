# WebState 与 Worker 生命周期管理

<cite>
**本文引用的文件**
- [app.py](file://publisher/web/app.py)
- [worker.py](file://publisher/worker.py)
- [config.py](file://publisher/config.py)
- [events.py](file://publisher/events.py)
- [__main__.py](file://publisher/__main__.py)
- [browser.py](file://publisher/browser.py)
- [live_stream.py](file://publisher/web/live_stream.py)
- [queue.py](file://publisher/queue.py)
</cite>

## 目录
1. [简介](#简介)
2. [相关文件与职责划分](#相关文件与职责划分)
3. [WebState 初始化过程](#webstate-初始化过程)
4. [媒体路径安全校验 is_media_allowed](#媒体路径安全校验-is_media_allowed)
5. [Worker 线程池与启动停止流程](#worker-线程池与启动停止流程)
6. [账号登录守护循环](#账号登录守护循环)
7. [FastAPI 生命周期](#fastapi-生命周期)
8. [手动构造 WebState 与调用 start_worker 的示例](#手动构造-webstate-与调用-start_worker-的示例)
9. [组件关系与依赖分析](#组件关系与依赖分析)
10. [常见问题与排查](#常见问题与排查)
11. [总结](#总结)

## 简介

本节说明 `WebState`、后台 `Worker` 线程以及账号登录守护循环的设计与生命周期。  
`WebState` 是 FastAPI 应用的实例级状态对象：它加载配置、发现插件、创建任务队列、准备收件箱与截图目录、维护允许的媒体根目录、管理 Worker 进程，并同步账号登录态。  
`Worker` 负责从数据库队列取任务、按平台插件发布视频、处理成功/失败/重试、并发控制与浏览器会话清理。  
`start_login_sync_loop` 提供账号登录态的自动检测与事件回写，使前端 `/api/state`、`/api/events` 能够实时显示已登录状态。

```mermaid
flowchart LR
    Start["应用启动"] --> Config["load_config<br/>解析默认值与用户配置"]
    Config --> Plugins["discover_plugins<br/>resolve_extra_plugin_dirs"]
    Plugins --> Queue["TaskQueue<br/>data/queue.db"]
    Queue --> Dirs["inbox / data / screenshots"]
    Dirs --> Roots["allowed_roots"]
    RootsWithState["WebState 持有<br/>队列、插件、Roots、Worker 与账号状态"] --> App["FastAPI lifespan"]
    App --> Loop["start_login_sync_loop"]
    Loop --> Hub["live_hub.start()"]
    Hub --> Yield["请求处理"]
    Yield --> StopLogin["stop_login_sync()"]
    StopLogin --> StopHub["live_hub.stop()"]
    StopHub --> StopWorker["stop_worker()"]
    StopWorker --> CloseQueue["queue.close()"]
```

[该图展示整体生命周期概念，未直接绑定具体代码行，因此不列出图示来源]

## 相关文件与职责划分

| 文件 | 角色 |
| --- | --- |
| `publisher/web/app.py` | 定义 `WebState`、FastAPI 路由、SSE 事件、`lifespan` 钩子 |
| `publisher/worker.py` | 定义 `Worker`、任务执行、并发执行器、错误分类、账户锁 |
| `publisher/config.py` | 定义 `DEFAULT_CONFIG`、`load_config`、`resolve_from_base`、账号解析等 |
| `publisher/browser.py` | 提供 `normalize_browser_mode` 与 `persistent_context` |
| `publisher/web/live_stream.py` | 直播预览 `LiveStreamHub` |
| `publisher/queue.py` | 队列实现、`list(limit)`、`count()`、关闭逻辑 |
| `publisher/events.py` | 全局事件总线 `bus` |

**章节来源**
- [app.py:20-120](file://publisher/web/app.py#L20-L120)
- [worker.py:1-70](file://publisher/worker.py#L1-L70)
- [config.py:1-107](file://publisher/config.py#L1-L107)

## WebState 初始化过程

`WebState.__init__` 是一个串行准备阶段，顺序对后续模块都至关重要：先配置、再插件、再队列、再目录与根目录白名单，最后构造账号状态集合与 Worker 默认参数。

### 初始化顺序

1. 调用 `load_config(config_path)`，得到合并后的配置字典。  
   `load_config` 会使用 `config.yaml`；若不存在则使用 `DEFAULT_CONFIG`，并通过 `_deep_merge` 将默认值与用户配置合并。  
   关键默认值包括：`inbox_dir`、`browser.channel`、`browser.headless`、`browser.mode=dev`、`queue.workers=1`、`queue.login_check_interval=30`、`accounts`、`defaults.platforms`。
2. 设置 `self.base_dir = Path(self.cfg["_base_dir"])`。
3. 通过 `resolve_extra_plugin_dirs(self.cfg, None)` 获得扩展插件目录，再交给 `discover_plugins` 构建插件映射。
4. 初始化任务队列 `self.queue = TaskQueue(self.base_dir / "data" / "queue.db")`。
5. 解析收件箱目录并保证存在：`default_inbox = resolve_from_base(cfg, cfg.get("inbox_dir", "inbox"))`，然后创建该目录。
6. 创建 `data/screenshots` 目录。
7. 构造允许访问的根目录集合：`allowed_roots = {default_inbox.resolve(), (base_dir/data).resolve()}`。
8. 初始化锁与工作线程引用：`_worker_lock`、`_worker`、`_worker_thread`。
9. 初始化 `worker_opts` 默认值。
10. 初始化账号状态集合与间隔。
11. 初始化 `LiveStreamHub`。

**章节来源**
- [app.py:20-120](file://publisher/web/app.py#L20-L120)
- [config.py:14-66](file://publisher/config.py#L14-L66)

### worker_opts 默认值语义

| 选项 | 数据来源 | 默认值 | 含义 |
| --- | --- | --- | --- |
| `workers` | `cfg.queue.workers` | `1` | Worker 线程池中同时处理的并发任务数 |
| `headless` | 硬编码 | `False` | 是否隐藏浏览器窗口；默认保持有头模式便于调试 |
| `browser_mode` | `cfg.browser.mode` | `"dev"` | 浏览器运行模式，由 `normalize_browser_mode` 规范化 |
| `dry_run_override` | 硬编码 | `None` | 覆盖任务 `dry_run` 开关 |
| `hold_seconds` | 硬编码 | `0.0` | 发布成功后等待观察时间 |

其中 `mode` 不在 `worker_opts` 中保存，而是在 `start_worker(opts)` 接收时单独处理，用于区分“守护”和“跑一轮”。

**章节来源**
- [app.py:38-116](file://publisher/web/app.py#L38-L116)
- [config.py:16-33](file://publisher/config.py#L16-L33)

### 账号状态集合的语义

| 属性 | 类型 | 语义 |
| --- | --- | --- |
| `account_logged_in` | `dict[str,bool|None]` | 账号当前是否已登录，值为 `True`、`False` 或未知 `None` |
| `account_login_checked_at` | `dict[str,float]` | 最近一次检查登录态的时间戳 |
| `_login_running` | `set[str]` | 正在进行扫码登录流程的账号集合 |
| `_check_running` | `set[str]` | 正在后台检测登录态的账号集合 |
| `_login_guard` | `threading.Lock` | 保护上述共享状态的锁 |
| `_login_sync_stop` | `threading.Event` | 登录同步循环的中断信号 |

这些集合共同保证：同一账号不会同时被手动登录与自动检测抢占，也不会重复发起相同流程。

**章节来源**
- [app.py:80-116](file://publisher/web/app.py#L80-L116)

## 媒体路径安全校验 is_media_allowed

`is_media_allowed(target)` 是 `/api/media` 前置的安全门。它的目标是防止任意路径穿越到服务器敏感目录。

### 校验流程

```mermaid
flowchart TD
    Entry["进入 is_media_allowed(target)"] --> Resolve["target.resolve()"]
    Resolve --> ResolveOk{"Resolve 成功?"}
    ResolveOk -->|否| Block["返回 False"]
    ResolveOk -->|是| FileCheck["rp.is_file()"]
    FileCheck --> IsFile{"是普通文件?"}
    IsFile -->|否| Block
    IsFile -->|是| LoopRoots["遍历 allowed_roots"]
    LoopRoots --> CheckRel{"rp.is_relative_to(root)"}
    CheckRel -->|命中| Allow["返回 True"]
    CheckRel -->|未命中| Continue["继续下一 root"]
    Continue --> AllChecked{"所有 root 已检查"}
    AllChecked -->|是| QueryDB["读取 queue.list(limit=500)"]
    QueryDB --> ScanRows["检查 video_path / cover_path / screenshot"]
    ScanRows --> ScanExtra["尝试 extra.cover_43 / cover_169 / cover_34"]
    ScanExtra --> DBMatch{"数据库路径匹配?"}
    DBMatch -->|是| Allow
    DBMatch -->|否| Block
```

**图示来源**
- [app.py:100-140](file://publisher/web/app.py#L100-L140)

### 防御要点

1. **绝对化后再比对**。`target.resolve()` 会解析相对路径、`.`、`..`、符号链接，使比较在真实文件系统位置上进行。
2. **逐根放行而非全量包含**。只有 `rp.is_relative_to(root)` 为真时才放行，根目录来自显式初始化的 `allowed_roots`。
3. **数据库放行范围受 limit=500 限制**。只扫描 `queue.list(limit=500)`，避免无限列表造成性能退化。
4. **数据库字段取值统一 resolve 后比较**。无论 `video_path`、`cover_path`、`screenshot` 还是 `extra` 中的三种封面，都经 `Path(...).resolve()` 比较，避免不同写法绕过。
5. **异常短路**。`resolve` 抛异常返回 `False`；`is_relative_to` 抛异常继续下一根；`json.loads(extra)` 抛异常跳过该行；文件不存在返回 `False`。
6. **配合 HTTP 层拒绝**。`/api/media` 中未通过即抛出 403；成功时再读取文件并按 `Range` 分块响应。

设计核心：**白名单优先 + 历史数据库窄幅白名单补充 + 全部失败才阻止**。

**章节来源**
- [app.py:100-140](file://publisher/web/app.py#L100-L140)
- [app.py:550-600](file://publisher/web/app.py#L550-L600)

## Worker 线程池与启动停止流程

`worker_status`、`start_worker` 与 `stop_worker` 组成 Worker 的生命入口。

### worker_status

`worker_status()` 返回 `{running, opts}`。  
`running` 通过“线程引用不为空且 `is_alive()`”判定；`opts` 是 `self.worker_opts` 的浅拷贝副本。

### start_worker

`start_worker(opts)` 的核心逻辑：

1. 获取 `_worker_lock`。
2. 如果 `_worker_thread` 不为空且仍在运行，直接返回 `False`，重复启动被静默忽略，而不是抛出错误。
3. 以 `self.worker_opts` 为基础合并传入 `opts`；仅合并非 `None` 键。
4. `dry_run_override` 与 `headless` 支持显式覆盖；`browser_mode` 走 `normalize_browser_mode`。
5. 创建内部 `stop_event = threading.Event()`。
6. 构造 `Worker`，并把 `headless`、`browser_mode`、`dry_run_override`、`hold_seconds`、`workers`、`stop_event` 传入。
7. 根据 `opts.get("mode", "daemon")` 决定运行策略：
   - `once`：调用 `worker.run_once()`，结束后返回本次完成数量。
   - 其他：调用 `worker.run_forever(poll_interval=5.0)`。
8. 启动线程前发布 `worker_state:{running:true}`。
9. 线程以 `daemon=True` 启动，名称为 `web-worker`。
10. `run_target` 的 `finally` 分支始终发布 `worker_state:{running:false}`，确保异常退出也能更新状态。

```mermaid
sequenceDiagram
    participant API as "FastAPI 路由"
    participant State as "WebState"
    participant W as "Worker"
    participant Thread as "后台线程"
    participant Bus as "事件总线 bus"

    API->>State: start_worker({"workers","headless","browser_mode","mode"})
    State->>State: worker_opts 合并 normalize_browser_mode
    State->>W: Worker(cfg, plugins, queue, stop_event,...)
    State->>Thread: 以 daemon 方式启动 run_target
    Thread->>Bus: publish(worker_state, running=true)
    alt mode == once
        Thread->>W: run_once()
        W-->>Thread: 完成计数
    else 持续守护
        Thread->>W: run_forever(poll_interval=5.0)
    end
    Thread->>Bus: publish(worker_state, running=false)
```

**图示来源**
- [app.py:120-190](file://publisher/web/app.py#L120-L190)
- [worker.py:70-140](file://publisher/worker.py#L70-L140)

### stop_worker

`stop_worker()` 只在“工作线程仍存活”时才调用 `worker.stop()`。  
`Worker.stop()` 的设置动作是 `self.stop_event.set()`。随后返回成功标记；否则返回 `False`。

```mermaid
flowchart TD
    Call["stop_worker()"] --> Lock["进入 _worker_lock"]
    Lock --> Alive{"线程存活?"}
    Alive -->|是| SetEvent["worker.stop()<br/>设置 stop_event"]
    SetEvent --> Log["记录停止日志"]
    Log --> ReturnTrue["返回 True"]
    Alive -->|否| ReturnFalse["返回 False"]
```

**图示来源**
- [app.py:185-196](file://publisher/web/app.py#L185-L196)
- [worker.py:60-64](file://publisher/worker.py#L60-L64)

### Worker 运行时行为

`run_forever(poll_interval=5.0)` 不断调用 `run_once()`；当一次无任务空闲时睡眠 `poll_interval`。  
`run_once()` 通过 `ThreadPoolExecutor(max_workers=self.workers)` 控制并发任务数；每次 `wait(FIRST_COMPLETED)` 推进已完成任务。  
`_safe_execute` 负责成功标记、失败标记、可重试延迟、异常日志写入与 `task_finished` 事件广播。

**章节来源**
- [worker.py:70-185](file://publisher/worker.py#L70-L185)
- [app.py:120-196](file://publisher/web/app.py#L120-L196)

## 账号登录守护循环

`start_login_sync_loop` 提供两个协作的子线程：事件监听器和定时检测器。两者都由 `_login_sync_stop` 控制退出。

### start_login_sync_loop

1. 若 `_login_sync_thread` 已存在且存活，直接返回，避免重复启动。
2. 调用 `_login_sync_stop.clear()` 复位中断标志。
3. `bus_listener`：
   - 通过 `bus.subscribe()` 获取订阅队列。
   - 每次 `get(timeout=1.0)` 超时则继续。
   - 只处理 `type="account_login"` 的事件。
   - 校验 `data.account` 属于当前配置账号。
   - 若 `logged_in` 是布尔，则在 `_login_guard` 下写回 `account_logged_in` 与 `account_login_checked_at`。
4. `sync_loop`：
   - 周期内判断距上次检查是否超过 `login_check_interval`（默认 30 秒）。
   - 超时时调用 `check_accounts_async(manual=False)`。
   - 使用 `_login_sync_stop.wait(...)` 打断，等待时间为 `min(5.0, max(1.0, login_check_interval / 4))`。
5. 分别以 `login-sync-loop` 和 `login-bus-listener` 名称启动两个 `daemon` 线程。

### check_accounts_async

`check_accounts_async` 主要责任：

- 过滤掉正在登录或正在检测的账号。
- 跳过 Worker 正在使用的账号：这些账号的浏览器档案可能被占用。
- 实际检测时以无头模式开启浏览器上下文，调用平台插件的 `is_logged_in`。
- 成功时通过 `_set_account_status` 写回状态并发布 `account_login` 事件。
- 若前后登录态发生变化，打印变更日志。
- `finally` 中释放 `_check_running`。

### 互斥保护

- `start_login` 与 `check_accounts_async` 共同受到 `_login_running` 与 `_check_running` 控制。
- `start_login` 会等待最多 12 秒，避免后台检测刚结束时的浏览器档案锁冲突。
- `_login_guard` 保护所有共享账号集合读写。

**章节来源**
- [app.py:201-360](file://publisher/web/app.py#L201-L360)
- [config.py:26-33](file://publisher/config.py#L26-L33)

## FastAPI 生命周期

`create_app` 中定义了 `lifespan`，其完整顺序必须保证资源在异常下也被清理。

```mermaid
sequenceDiagram
    participant App as "FastAPI"
    participant State as "WebState"
    participant Hub as "LiveStreamHub"
    participant Queue as "TaskQueue"

    App->>State: start_login_sync_loop()
    App->>Hub: start()
    Note over App,Hub: yield 期间响应请求
    App->>State: stop_login_sync()
    App->>Hub: stop()
    App->>State: stop_worker()
    App->>Queue: close()
```

**图示来源**
- [app.py:360-380](file://publisher/web/app.py#L360-L380)

### 生命周期步骤

| 步骤 | 操作 | 为什么重要 |
| --- | --- | --- |
| 1 | `state.start_login_sync_loop()` | 启动登录态自动检测与事件回写 |
| 2 | `state.live_hub.start()` | 启动直播流状态追踪 |
| 3 | `yield` | 进入正常请求处理 |
| 4 | `state.stop_login_sync()` | 通知两子线程退出 |
| 5 | `state.live_hub.stop()` | 释放直播相关资源 |
| 6 | `state.stop_worker()` | 让 Worker 线程优雅退出 |
| 7 | `state.queue.close()` | 关闭队列数据库连接与文件句柄 |

需要注意：`/api/events` 使用 SSE 长连接订阅事件总线；即使前端断开，异步资源仍需在 `lifespan` 出口被回收。Uvicorn 关闭时会执行 `lifespan` 收尾，因此 `queue.close()` 必须放在最后一个清理步骤。

**章节来源**
- [app.py:355-380](file://publisher/web/app.py#L355-L380)

## 手动构造 WebState 与调用 start_worker 的示例

在 FastAPI 之外手动使用时，推荐以下步骤：

1. 导入 `WebState`、`WorkerStartRequest`、`create_app`。
2. 调用 `state = WebState(config_path=None)`，让默认 `config.yaml` 生效。
3. 若需要立即开始运行，可调用 `state.start_worker({"workers": 2, "mode": "once"})`。
4. 若希望长期守护，可使用 `{"workers": 2, "mode": "daemon", "browser_mode": "online"}`。
5. 查询状态时使用 `state.worker_status()`，得到 `running` 与 `opts`。
6. 退出时主动调用 `state.stop_worker()`。

```mermaid
sequenceDiagram
    participant User as "外部脚本"
    participant State as "WebState"
    participant Queue as "TaskQueue"
    participant Bus as "事件总线"

    User->>State: WebState(config_path=None)
    State->>State: load_config / plugins / queue / dirs
    User->>State: start_worker({"workers":2,"mode":"once"})
    State->>State: 合并 worker_opts 并标准化 browser_mode
    State->>State: 新建 Worker 与 stop_event
    State->>Bus: worker_state running=true
    State->>User: 返回 True
    State->>State: run_once()
    State->>Bus: worker_state running=false
    User->>State: stop_worker()
```

**图示来源**
- [app.py:38-120](file://publisher/web/app.py#L38-L120)
- [app.py:120-196](file://publisher/web/app.py#L120-L196)
- [config.py:35-66](file://publisher/config.py#L35-L66)

注意事项：

- `start_worker` 返回 `False` 时表示“Worker 已在运行”，不会抛错。这是容错语义，不是错误。
- `stop_worker` 在 Worker 未运行时也安全返回 `False`。
- 手动场景建议显式调用 `stop_worker()`；而 FastAPI 场景中则由 `lifespan` 统一收尾。

**章节来源**
- [app.py:120-196](file://publisher/web/app.py#L120-L196)
- [app.py:355-380](file://publisher/web/app.py#L355-L380)

## 组件关系与依赖分析

```mermaid
classDiagram
    class WebState {
        +dict cfg
        +Path base_dir
        +dict plugins
        +TaskQueue queue
        +Path default_inbox
        +set~Path~ allowed_roots
        +dict worker_opts
        +dict account_logged_in
        +dict account_login_checked_at
        +set _login_running
        +set _check_running
        +Worker _worker
        +Thread _worker_thread
        +LiveStreamHub live_hub
        +is_media_allowed(target) bool
        +worker_status() dict
        +start_worker(opts) bool
        +stop_worker() bool
        +start_login_sync_loop() void
        +stop_login_sync() void
        +check_accounts_async(manual) tuple
        +start_login(account_name, timeout) tuple
    }

    class Worker {
        +dict cfg
        +dict plugins
        +TaskQueue queue
        +int workers
        +bool headless
        +str browser_mode
        +Event stop_event
        +run_once() int
        +run_forever(poll_interval) void
        +stop() void
    }

    class TaskQueue {
        +close() void
        +list(limit) list
        +counts() dict
    }

    WebState --> Worker : "创建并管理"
    WebState --> TaskQueue : "拥有"
    WebState --> LiveStreamHub : "拥有"
    Worker --> TaskQueue : "消费与回调"
```

**图示来源**
- [app.py:38-120](file://publisher/web/app.py#L38-L120)
- [worker.py:30-75](file://publisher/worker.py#L30-L75)

### 关键依赖链

| 上层 | 下层 | 作用 |
| --- | --- | --- |
| `WebState` | `TaskQueue` | 入队、出队、重试、取消、统计、关闭 |
| `WebState` | `plugins` | 插件校验、登录、封面生成、平台信息 |
| `WebState` | `Worker` | 后台任务执行与生命周期 |
| `Worker` | `platform.*plugin` | 平台发布逻辑 |
| `Worker` | `persistent_context` | 浏览器会话、CDP 端口分配、截图输出 |
| `WebState` | `bus` | `worker_state`、`account_login`、`task_finished`、`task_progress` |

**章节来源**
- [app.py:38-196](file://publisher/web/app.py#L38-L196)
- [worker.py:30-185](file://publisher/worker.py#L30-L185)

## 常见问题与排查

### 重复启动 Worker 没有抛错

现象：第二次调用 `start_worker(...)` 时返回 `False`。

原因：`start_worker` 在持有锁时发现 `self._worker_thread` 不为空且仍存活，就直接返回 `False`。

处理方式：

- 先用 `worker_status()` 查询 `running`。
- 前端可用 `/api/worker/start` 接口，它会返回 409 `Worker 已在运行中`。
- 后端应基于返回值决定是否报错，而不是假设一定成功。

**章节来源**
- [app.py:126-133](file://publisher/web/app.py#L126-L133)
- [app.py:700-710](file://publisher/web/app.py#L700-L710)

### 未启动 Worker 时 /api/events 无 tasks

原因：`/api/state` 的 `tasks` 字段直接来自 `state.queue.list(limit=limit)`。  
没有 Worker 只会让队列任务不被消费，但任务仍然存在于数据库中。真正导致“完全没有任务”的原因通常是：

- 尚未调用 `/api/enqueue` 入队；
- 入队时任务被去重跳过；
- 平台插件校验失败导致任务被拒绝；
- 只关注 SSE 消息中的 task 事件，而未调用 `/api/state` 读取完整队列。

建议先调用 `/api/state`，确认 `counts`、`tasks`、`worker.running` 三项内容。

**章节来源**
- [app.py:380-420](file://publisher/web/app.py#L380-L420)
- [app.py:650-720](file://publisher/web/app.py#L650-L720)

### 端口 8000 被占导致 Uvicorn 退出

这不是 `WebState` 自身的行为，而是 WebServer 层的约束。若本机已占用 8000，Uvicorn 会在启动阶段退出，此时：

- `lifespan` 可能未完整进入 `yield`；
- `lifespan` 后置清理也可能因提前失败而不可靠；
- 前端无法建立 `/api/events` 连接。

排查建议：

1. 查找占用 8000 的进程。
2. 释放端口或使用其他端口重新运行服务。
3. 不要通过直接杀死 WebServer 进程来测试生命周期；优先使用 `/api/worker/stop` 终止 Worker，再观察 `worker_state` 事件。

**章节来源**
- [app.py:360-380](file://publisher/web/app.py#L360-L380)

### 浏览器档案冲突或登录态无法刷新

症状：`check_accounts_async` 报告账号被占用，或手动登录后长时间未刷新。

原因：

- Worker 正在使用该账号的浏览器档案；
- 上一次检测还未释放 `_check_running`；
- 登录同步线程被 `_login_sync_stop` 重置但未重新启动。

处理方式：

- 等待 Worker 结束或显式 `stop_worker`；
- 调用 `/api/accounts/check` 触发一次手动检测；
- 查看 `account_logged_in` 与 `account_login_checked_at`；
- 注意 `start_login` 会自动等待最多 12 秒以避免档案锁冲突。

**章节来源**
- [app.py:201-300](file://publisher/web/app.py#L201-L300)
- [app.py:300-360](file://publisher/web/app.py#L300-L360)

## 总结

`WebState` 把配置文件、插件发现、任务队列、路径白名单、Worker 线程与账号登录态收敛到一个实例中，使 FastAPI 请求处理保持无状态。

重点理解以下几点：

1. `__init__` 的顺序决定状态完整性：配置 → 插件 → 队列 → 目录 → 根白名单 → 默认 Worker 选项 → 账号状态。
2. `is_media_allowed` 采用白名单加数据库历史路径补放的策略，并对所有异常做短路，是预览接口的关键防线。
3. `worker_status` 暴露安全运行态；`start_worker` 防重入；`stop_worker` 仅对存活线程发停信号；`Worker.run_once` 与 `run_forever` 由 `mode` 与 `stop_event` 协同驱动。
4. 登录守护循环由两个 `daemon` 线程组成，受单一 `_login_sync_stop` 事件控制，避免僵尸线程。
5. `lifespan` 保证了正常退出与异常退出时都能调用 `stop_login_sync`、`stop_worker` 与 `queue.close`。
6. 手动调用时要自己管理 `start_worker` 与 `stop_worker`，不要把 WebServer 重启作为唯一的清理手段。