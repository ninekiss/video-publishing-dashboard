# 进程内事件总线（EventBus）

<cite>
**本文档引用的文件**   
- [publisher/events.py](file://publisher/events.py)
- [publisher/__init__.py](file://publisher/__init__.py)
- [publisher/worker.py](file://publisher/worker.py)
- [publisher/web/app.py](file://publisher/web/app.py)
</cite>

## 目录
1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能考量](#性能考量)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 引言

EventBus 是本项目中用于"同一 Python 进程内部各模块之间异步通信"的基础设施。它承担了以下职责：

- **统一的事件协议**：所有事件以 `{seq, type, ts, data}` 的字典形式流通，序列号 `seq` 单调递增、时间戳 `ts` 为发布时刻。
- **日志历史聚合**：类型为 `log` 的事件会被持久保存在一个有界双端队列中，新请求可通过 SSE 接口一次性拿回最近 200 条，避免前端丢失启动期间的日志。
- **生产/消费解耦**：`Worker`、Web 线程、登录检查循环等互不直接引用，仅通过 `bus.publish` / `bus.subscribe()` 交换信息。
- **资源安全的订阅生命周期管理**：`subscribe()` 使用 `contextmanager` 包装，确保退出作用域后订阅者被安全移除。

该文档面向需要理解或扩展事件系统的开发者，既给出类级设计说明，也展示实际调用位置与常见陷阱。

## 项目结构

事件总线位于 `publisher/events.py`，被 Worker（任务执行方）、Web 层（SSE 实时推送、登录态同步）以及 Web 初始化入口共同消费。`publisher/__init__.py` 仅提供项目根路径常量，不参与事件流。

```mermaid
graph TB
    subgraph "事件总线"
        BUS["EventBus<br/>events.py"]
    end

    subgraph "生产者"
        W["Worker<br/>worker.py"]
        WL["login_check_async<br/>web/app.py"]
        API["Web API<br/>/api/*<br/>web/app.py"]
    end

    subgraph "消费者"
        SSE["SSE 流<br/>/api/events<br/>web/app.py"]
        SYNC["login-bus-listener<br/>web/app.py"]
    end

    W -->|bus.publish("task_progress"/"tasks_changed")| BUS
    W -->|bus.publish("live_stream")| BUS
    W -->|bus.publish("account_login")| BUS
    W -->|bus.log(...)| BUS
    W -->|bus.publish("worker_state")| BUS
    WL -->|bus.publish("account_login")| BUS
    API -->|bus.log(...)| BUS
    SSE -->|bus.subscribe()| BUS
    SYNC -->|bus.subscribe()| BUS
```

**图表来源**
- [publisher/events.py:1-51](file://publisher/events.py#L1-L51)
- [publisher/worker.py:1-231](file://publisher/worker.py#L1-L231)
- [publisher/web/app.py:280-370](file://publisher/web/app.py#L280-L370)
- [publisher/web/app.py:690-747](file://publisher/web/app.py#L690-L747)

**小节来源**
- [publisher/events.py:1-51](file://publisher/events.py#L1-L51)
- [publisher/__init__.py:1-3](file://publisher/__init__.py#L1-L3)

## 核心组件

`EventBus` 是一个极简的进程内发布/订阅实现，围绕三个核心字段工作：

| 字段 | 类型 | 默认值 | 用途 |
| --- | --- | --- | --- |
| `_lock` | `threading.Lock` | — | 保护 `_subscribers`、`_seq` 并发安全 |
| `_subscribers` | `set[queue.Queue]` | `set()` | 所有已注册订阅者的队列集合 |
| `_seq` | `int` | `0` | 单调递增事件序列号 |
| `log_history` | `deque[dict]` | `deque(maxlen=history_size)` | 保存 `type == 'log'` 的事件，容量上限由构造参数控制 |

**构造函数参数**

- `history_size: int = 500`：日志历史最大条目数。超出时最旧的条目自动丢弃，保证内存不上涨。

**关键行为**

- `publish(event_type, data)`：原子递增 `seq`，组装事件字典；若 `event_type == "log"` 则追加进 `log_history`；遍历订阅者队列尝试 `put_nowait`，捕获 `queue.Full` 的订阅者收集到 `dead` 列表并在循环结束后批量移除；返回事件字典。
- `log(message, task_id=None, level='info')`：便捷方法，等价调用 `publish("log", {"message", "task_id", "level"})`，返回值忽略。
- `subscribe()`：上下文管理器，创建 `Queue(maxsize=500)`、加锁加入 `_subscribers`，`yield` 出队列，`finally` 中加锁从集合移除。

**全局单例**：模块尾部 `bus = EventBus()`，供全仓统一通过 `from publisher.events import bus` 导入。

**小节来源**
- [publisher/events.py:1-51](file://publisher/events.py#L1-L51)

## 架构总览

下面的架构图展示了事件总线在系统整体中的角色：`Worker` 是主要的事件生产者（任务进度、直播连接、账号登录状态），Web 层通过两个独立的 `bus.subscribe()` 通道消费事件——SSE 接口将事件和初始日志片段推给浏览器，登录监听器把 `account_login` 写回共享状态 `account_logged_in`。

```mermaid
sequenceDiagram
    participant W as "Worker (任务线程)"
    participant B as "EventBus.bus"
    participant S as "SSE 客户端"
    participant L as "login-bus-listener"
    participant WS as "WebState.account_logged_in"

    Note over W: 任务开始
    W->>B: publish("task_progress", {...})
    B-->>W: event dict
    B->>S: q.put_nowait(event)
    B->>L: q.put_nowait(event)

    Note over W: 打开 CDP 直播连接
    W->>B: publish("live_stream", {"state":"started",...})

    Note over W: 检查账号登录态
    W->>B: publish("account_login", {"logged_in":bool,...})
    B-->>L: 事件到达
    L->>WS: account_logged_in[name] = bool(d["logged_in"])

    Note over S: 浏览器建立 /api/events
    S->>B: subscribe() -> q
    B-->>S: yield q
    S->>B: log_history[-200:] (初始快照)
    loop 每 15 秒超时心跳
        S->>B: q.get(timeout=15)
        B-->>S: event 或 Empty
    end
```

**图表来源**
- [publisher/events.py:20-49](file://publisher/events.py#L20-L49)
- [publisher/worker.py:130-231](file://publisher/worker.py#L130-L231)
- [publisher/web/app.py:320-370](file://publisher/web/app.py#L320-L370)
- [publisher/web/app.py:710-747](file://publisher/web/app.py#L710-L747)

**小节来源**
- [publisher/worker.py:120-231](file://publisher/worker.py#L120-L231)
- [publisher/web/app.py:320-370](file://publisher/web/app.py#L320-L370)
- [publisher/web/app.py:710-747](file://publisher/web/app.py#L710-L747)

## 详细组件分析

### EventBus 类设计

`EventBus` 的设计遵循"无状态调度 + 有限历史缓存"的原则：事件本身只保留时间维度，不携带业务冗余；日志历史通过 `maxlen` 实现滑动窗口，避免无限增长。

- 线程安全性：`_lock` 同时保护 `publish` 与 `subscribe` 中对 `_subscribers` 的读写、以及对 `_seq` 的递增，从而保证 `seq` 全局唯一且不重复。
- 发布语义：`publish` 先计算 `seq` 再拼装事件字典，因此每个事件具有严格的全局顺序；随后才分发到队列，意味着即使有订阅者被剔除，当前事件仍会按递增序分配完毕。
- 死亡订阅者回收：`queue.Full` 表示消费者处理过慢导致队列积压，此时主动 `discard` 掉该订阅者，避免持有失效队列造成内存泄漏与发布成本浪费。注意：这可能导致该订阅者遗漏部分中间事件，消费侧应容忍重放或增量读取。
- 历史记录粒度：只有 `type == "log"` 的事件进入 `log_history`，其他事件（如 `task_progress`、`live_stream`）不会占用历史空间。

```mermaid
flowchart TD
    Start(["publish(event_type, data)"]) --> Acquire["获取 _lock"]
    Acquire --> IncSeq["_seq += 1"]
    IncSeq --> Build{"组装事件<br/>{seq, type, ts, data}"}
    Build --> LogCheck{"event_type == 'log' ?"}
    LogCheck -->|是| AppendLog["log_history.append(event)"]
    LogCheck -->|否| NextQ
    AppendLog --> NextQ["遍历 _subscribers"]
    NextQ --> PutNowait["q.put_nowait(event)"]
    PutNowait --> FullCheck{"queue.Full ?"}
    FullCheck -->|是| CollectDead["dead.append(q)"]
    FullCheck -->|否| MoreQ
    CollectDead --> MoreQ["更多订阅者?"]
    MoreQ -->|继续| NextQ
    MoreQ -->|结束| DiscardDead["for q in dead: _subscribers.discard(q)"]
    DiscardDead --> Release["释放 _lock"]
    Release --> Return(["返回 event"])
```

**图表来源**
- [publisher/events.py:20-49](file://publisher/events.py#L20-L49)

#### 类关系图

```mermaid
classDiagram
    class EventBus {
        -Lock _lock
        -set~Queue~ _subscribers
        -int _seq
        -deque~dict~ log_history
        +__init__(history_size=500)
        +publish(event_type, data) dict~str~
        +log(message, task_id, level) None
        +subscribe() Iterator~Queue~
    }

    class Queue {
        +maxsize
        +put_nowait(item)
        +get(timeout) item
    }

    class deque {
        +maxlen
        +append(item)
    }

    EventBus --> Queue : "拥有多个订阅队列"
    EventBus --> deque : "log_history"
```

**图表来源**
- [publisher/events.py:9-51](file://publisher/events.py#L9-L51)

**小节来源**
- [publisher/events.py:1-51](file://publisher/events.py#L1-L51)

### 在 Worker 中的使用位置

`Worker` 是事件系统最主要的生产者，涉及多种事件类型：

| 触发时机 | 事件类型 | 负载要点 | 代码位置 |
| --- | --- | --- | --- |
| `run_forever` 启动 | `worker_state` | `running=True, mode="daemon"` | `run_forever` 开头 |
| `run_forever` finally | `worker_state` | `running=False` | `run_forever` finally |
| 后台线程 `run_target` 启动 | `worker_state` | `running=True, mode=opts.mode` | `start_worker` → `run_target` |
| 后台线程 `run_target` finally | `worker_state` | `running=False` | `run_target` finally |
| 任务开始 | `log` | `[开始] #id [platform/account] title` | `_safe_execute` |
| 任务成功 | `log` | `[发布成功] ...`，`level="success"` | `_safe_execute` |
| 任务失败（不可重试） | `log` | `[失败(不重试)] ...`，`level="error"` | `_safe_execute` |
| 任务异常（可重试） | `log` | `[失败/将自动重试] ...`，`level="error"` | `_safe_execute` |
| 任务完成通知 | `task_finished` | `id` | `_safe_execute` |
| 步骤进度回调 | `task_progress` | `id, step, progress, screenshot, ts` | `_execute` → `on_progress` |
| 直播连接建立 | `live_stream` | `state="started", task_id, cdp_port, target_id, platform, account` | `_execute` |
| 直播连接关闭 | `live_stream` | `state="stopped", task_id, cdp_port` | `_execute` finally |
| 账号登录态检查 | `account_login` | `account, state="checked", logged_in, source="worker"` | `_execute` |

其中 `bus.log(...)` 与 `bus.publish("log", ...)` 语义完全一致，前者仅做入参转换。

**小节来源**
- [publisher/worker.py:1-231](file://publisher/worker.py#L1-L231)

### 在 Web 层中的使用位置

Web 层有两个独立的消费者通道，分别承担 UI 推送与共享状态落盘。

1. **SSE 事件流 `/api/events`**：每次新建连接时进入 `with bus.subscribe() as q:`，首先一次性拉取 `bus.log_history[-200:]` 作为启动快照发送，随后循环 `q.get(timeout=15)`，收到 `Empty` 时发送 keepalive 心跳 `: heartbeat\n\n`。
2. **登录态同步监听器 `bus_listener`**：运行在独立后台线程 `login-bus-listener` 中，同样 `with bus.subscribe()` 获取队列，`q.get(timeout=1.0)` 循环读取，仅处理 `type == "account_login"` 且账户属于配置内的事件，最终写入 `self.account_logged_in[name]` 与 `self.account_login_checked_at[name]`。
3. **`_set_account_status`**：在 `_login_guard` 下更新 `account_logged_in` 与时间戳，然后调用 `bus.publish("account_login", ...)`，把本地变更再次广播出去，形成"修改 → 广播 → 自身消费 → 写回"的闭环。
4. **登录态轮询 `check_accounts_async` / `sync_loop`**：周期性（`login_check_interval`，默认 30 秒）启动检测线程，其结果也会通过 `_set_account_status` 触发 `account_login` 事件。

```mermaid
sequenceDiagram
    participant AP as "Web API /api/accounts/check"
    participant ST as "WebState.check_accounts_async"
    participant TH as "check-accounts 线程"
    participant PL as "PlatformPlugin.is_logged_in"
    participant BU as "bus"
    participant LI as "login-bus-listener"
    participant WS as "account_logged_in"

    AP->>ST: check_accounts_async(manual=True)
    ST->>TH: threading.Thread(start)
    TH->>PL: is_logged_in(context, page)
    PL-->>TH: ok
    TH->>BU: publish("account_login", {...})
    BU->>LI: put_nowait(event)
    LI->>WS: account_logged_in[name] = bool(logged_in)
    LI->>BU: publish("account_login", {...}) 经 _set_account_status
    BU-->>SSE 客户端: 推送同一事件
```

**图表来源**
- [publisher/web/app.py:280-370](file://publisher/web/app.py#L280-L370)
- [publisher/web/app.py:710-747](file://publisher/web/app.py#L710-L747)

**小节来源**
- [publisher/web/app.py:280-370](file://publisher/web/app.py#L280-L370)
- [publisher/web/app.py:710-747](file://publisher/web/app.py#L710-L747)

### 典型代码片段与用法模式

以下为推荐的生产者 / 消费者配对写法参考，实际实现请对照源码文件位置。

**生产者（Publish）**
- 使用 `bus.log(message, task_id=..., level=...)` 记录结构化日志，便于前端按 `task_id` 过滤。
- 使用 `bus.publish("task_progress", {...})` 上报任务步骤进度，载荷含 `step`、`progress`、`screenshot`、`ts`。
- 使用 `bus.publish("worker_state", {"running": True/False, "mode": ...})` 对外暴露 Worker 生命周期。

**消费者（Subscribe）**
- 必须使用 `with bus.subscribe() as q:`，保证任何分支（含异常）都会走 `finally` 移除订阅。
- 读取时使用 `q.get(timeout=...)` 而非阻塞 `q.get()`，以便订阅可以被正常关闭。
- 对 `queue.Empty` 做 `continue`，让循环回到 `timeout` 检查，而不是卡死。

**错误处理与资源释放**
- 消费者内 `try/except` 包裹 `q.get()`，遇到 `Empty` 即跳过，避免中断主循环。
- 通过 `finally` 或在 `with` 末尾自然退出来释放队列，避免订阅者泄露累积导致 `publish` 遍历开销放大。
- 当出现 `queue.Full` 被删除的订阅者时，下游逻辑不应认为"一定收到了全部事件"，需接受可能缺失中间帧的事实。

**小节来源**
- [publisher/events.py:34-49](file://publisher/events.py#L34-L49)
- [publisher/web/app.py:325-340](file://publisher/web/app.py#L325-L340)
- [publisher/web/app.py:726-747](file://publisher/web/app.py#L726-L747)

## 依赖关系分析

```mermaid
graph LR
    EVT["publisher/events.py<br/>EventBus + bus"]
    WRK["publisher/worker.py<br/>Worker"]
    WEB["publisher/web/app.py<br/>WebState + app"]

    EVT -->|import bus| WRK
    EVT -->|import bus| WEB
    WRK -->|bus.publish / bus.log| EVT
    WEB -->|bus.subscribe / bus.log| EVT
```

**图表来源**
- [publisher/events.py:1-51](file://publisher/events.py#L1-L51)
- [publisher/worker.py:1-10](file://publisher/worker.py#L1-L10)
- [publisher/web/app.py:1-35](file://publisher/web/app.py#L1-L35)

**小节来源**
- [publisher/events.py:1-51](file://publisher/events.py#L1-L51)
- [publisher/worker.py:1-10](file://publisher/worker.py#L1-L10)
- [publisher/web/app.py:1-35](file://publisher/web/app.py#L1-L35)

## 性能考量

- **发布复杂度**：`publish` 是 O(N)，N 为活跃订阅者数量。单个事件的 CPU 成本与订阅者数量线性相关，通常 N 很小（SSE 连接 + 登录监听线程），影响可忽略。但若存在大量未退出的订阅者（例如忘记 `with` 导致的泄漏），`publish` 会显著变慢，表现为日志抖动、SSE 延迟增大。
- **队列满阈值**：订阅队列 `maxsize=500`，发布端 `put_nowait` 非阻塞。一旦达到上限，发布者立即知道并剔除该订阅者，不会产生背压等待，但也意味着该订阅者之后收到的消息会全部丢弃——这是有意为之的防御策略，适合"最终一致、允许丢帧"的 UI 场景。
- **历史日志空间**：`log_history` 使用 `deque(maxlen=500)`，无论历史如何增长都最多保留 500 条事件，每条事件为一个小字典，内存开销可控。SSE 首次握手仅截取最近 200 条，网络体积也在合理范围内。
- **线程安全边界**：`_lock` 覆盖 `publish` 与 `subscribe` 的全部可变操作；`log_history` 仅在 `publish` 内部被写入，但外部通过 `bus.log_history[...]` 进行只读访问（如切片），**没有加锁**，因此在高并发下读取可能出现不一致视图，属于已知的线程安全边界，应避免在非 `publish` 上下文中做长期持锁的扫描。

[本节为通用性能指导，不涉及具体源码行]

## 故障排查指南

**问题一：订阅者突然消失，收不到后续事件**

现象：前端断开或消费者处理缓慢时，日志与进度事件不再推送。

原因：订阅队列达到 `maxsize=500` 后，`publish` 捕获 `queue.Full` 并将该订阅者从 `_subscribers` 中 `discard`。

排查思路：
1. 确认消费者是否及时消费；若处理逻辑耗时过长，会导致队列迅速打满。
2. 确认是否在 `finally` / `with` 之外手动移除了队列。
3. 解决方向：提升消费速度、降低事件频率、或重新建立订阅（SSE 断开重连会自动新建 `subscribe`）。

**问题二：`subscribe()` 未进入 `with` 导致订阅泄漏**

现象：进程运行越久，CPU 占用越高，日志推送越慢。

原因：未使用 `with` 语句时，`_subscribers.add(q)` 不会被对应的 `discard(q)` 取消，集合持续增长，`publish` 的遍历开销不断上升。

排查思路：
- 搜索代码库中 `bus.subscribe()` 的所有使用点，确认都在 `with` 中；当前仓库中的使用点均位于 `app.py` 的 `with bus.subscribe()` 块内。
- 修复方式：用 `with bus.subscribe() as q:` 包裹消费者循环。

**问题三：跨线程读取 `log_history` 的线程安全边界**

现象：偶发的日志内容不完整或顺序错乱。

原因：`log_history` 只在 `publish` 内部（持锁）追加，但外部直接切片 `list(bus.log_history)[-200:]` 时没有加锁。

排查思路：
- 对于 SSE 首包读取这种"尽力而为的不一致性"场景，可以接受；若有强一致性需求，应在外层加 `with bus._lock:` 后再拷贝。
- 注意：外部持锁的时间应尽量短，否则会影响 `publish` 的吞吐。

**问题四：事件乱序或 `seq` 重复**

理论上不可能：`_seq` 递增发生在 `with self._lock` 内部，`publish` 的整个流程都被保护。

排查思路：
- 检查是否有人绕开 `EventBus` 自行维护自己的队列。
- 确认事件源是否被多次 `publish` 调用（比如同一个任务状态在多处重复上报）。

**小节来源**
- [publisher/events.py:20-49](file://publisher/events.py#L20-L49)
- [publisher/web/app.py:325-340](file://publisher/web/app.py#L325-L340)
- [publisher/web/app.py:726-747](file://publisher/web/app.py#L726-L747)

## 结论

`EventBus` 以极小的代码量实现了进程内发布/订阅的核心能力：有序事件流、结构化日志历史、基于信号量的订阅生命周期管理，以及与 `Worker` / Web 层之间清晰的双向职责划分。它的价值体现在三个方面：

1. **简洁可靠**：仅 51 行代码即可支撑日志、进度、直播、账号状态四类事件的稳定流转。
2. **防御性设计**：通过 `queue.Full` 主动剔除死亡订阅者，避免内存泄漏与背压灾难；通过 `maxlen` 兜住历史日志大小。
3. **生态友好**：统一的 `seq/type/ts/data` 协议使新增事件类型无需改动既有消费者，只需判断 `type` 分派。

在使用时请牢记三条经验法则：始终用 `with bus.subscribe()`；消费者必须使用带超时的 `q.get(timeout=...)`；接受因队列满而丢弃中间事件的语义，必要时通过重新订阅恢复完整视图。

[本节为总结性内容，不涉及具体源码行]