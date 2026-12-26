# SSE 与 MJPEG 实时流接口

<cite>
**本文引用的文件**
- [live_stream.py](file://publisher/web/live_stream.py)
- [app.py](file://publisher/web/app.py)
- [events.py](file://publisher/events.py)
- [queue.py](file://publisher/queue.py)
- [models.py](file://publisher/models.py)
</cite>

## 目录
1. [简介](#简介)
2. [项目结构定位](#项目结构定位)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能注意事项](#性能注意事项)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 简介

本章节聚焦 FastAPI Web 服务中的两条实时流接口：SSE 日志与任务事件推送接口，以及基于 `multipart/x-mixed-replace` 的浏览器录制投屏接口。前者面向任务状态变更、发布队列状态、业务日志等高频低频混合的消息广播；后者面向同一 `task_id` 对应的 CDP 屏幕录制帧序列，供前端以 `image/jpeg` 或 `image/png` 直接渲染。两者都建立在同一个进程内的事件总线之上，但消费模型完全不同：SSE 是订阅式事件流，MJPEG 是固定边界的分块视频流。

## 项目结构定位

相关实现分布在三个文件中：Web 应用路由集中在入口模块，事件总线抽象在独立模块中，视频流目标管理与多客户端队列维护则集中在流媒体模块中。

```mermaid
graph TB
    App["FastAPI 应用<br/>GET /api/events<br/>GET /api/live/mjpg/{task_id}"]
    Bus["进程内事件总线<br/>EventBus"]
    Hub["LiveStreamHub<br/>按 task_id 分片"]
    TaskStream["_TaskStream<br/>CDP 抓帧 + 消费者队列"]
    WS["浏览器远程调试 WebSocket<br/>Page.startScreencast"]

    App --> Bus
    App --> Hub
    Hub --> TaskStream
    TaskStream --> WS
```

**图表来源**
- [app.py:443-472](file://publisher/web/app.py#L443-L472)
- [app.py:723-747](file://publisher/web/app.py#L723-L747)
- [live_stream.py:1-328](file://publisher/web/live_stream.py#L1-L328)
- [events.py:1-51](file://publisher/events.py#L1-L51)

**章节来源**
- [app.py:443-472](file://publisher/web/app.py#L443-L472)
- [app.py:723-747](file://publisher/web/app.py#L723-L747)
- [live_stream.py:1-328](file://publisher/web/live_stream.py#L1-L328)
- [events.py:1-51](file://publisher/events.py#L1-L51)

## 核心组件

| 组件 | 职责 | 关键位置 |
|---|---|---|
| `EventBus` | 提供线程安全的 `publish`、`log` 和可迭代 `subscribe`，内部维护最近 `history_size` 条日志 | [events.py:11-50](file://publisher/events.py#L11-L50) |
| `_TaskStream` | 针对单个 `task_id` 发起并维护 CDP `startScreencast`，输出最新帧和 `None` 清理信号 | [live_stream.py:29-186](file://publisher/web/live_stream.py#L29-L186) |
| `LiveStreamHub` | 接收 `bus` 中的 `live_stream` 事件，维护 target 映射、`_TaskStream` 实例和订阅者集合 | [live_stream.py:194-328](file://publisher/web/live_stream.py#L194-L328) |
| SSE 路由函数 | 返回 `text/event-stream`，首帧为 `hello`，随后输出事件或心跳 | [app.py:723-747](file://publisher/web/app.py#L723-L747) |
| MJPEG 路由函数 | 返回 `multipart/x-mixed-replace; boundary=liveframe`，每帧前带分隔头和可选旧帧降级 | [app.py:443-472](file://publisher/web/app.py#L443-L472) |

**章节来源**
- [events.py:1-51](file://publisher/events.py#L1-L51)
- [live_stream.py:1-328](file://publisher/web/live_stream.py#L1-L328)
- [app.py:443-472](file://publisher/web/app.py#L443-L472)
- [app.py:723-747](file://publisher/web/app.py#L723-L747)

## 架构总览

SSE 与 MJPEG 共享同一后台消息通道，但对外协议边界清晰：

```mermaid
sequenceDiagram
    participant Browser as "浏览器"
    participant API as "FastAPI 应用"
    participant Bus as "EventBus"
    participant Hub as "LiveStreamHub"
    participant Stream as "_TaskStream"
    participant CDP as "CDP Page.screencastFrame"

    Note over Browser,API: SSE 连接建立
    Browser->>API: GET /api/events
    API->>Bus: subscribe() 获取队列入口
    API-->>Browser: data: hello（包含最近 200 条日志）
    Browser->>API: keep-alive 长连接
    Bus->>API: q.get(timeout=15s) 收到事件后 yield

    Note over Browser,CDP: MJPEG 连接建立
    Browser->>API: GET /api/live/mjpg/{task_id}
    API->>Hub: subscribe(task_id, quality)
    Hub->>Stream: ensure_thread()
    Stream->>CDP: startScreencast + screencastFrameAck
    API-->>Browser: --liveframe + 帧头 + 图像数据
```

**图表来源**
- [app.py:723-747](file://publisher/web/app.py#L723-L747)
- [app.py:443-472](file://publisher/web/app.py#L443-L472)
- [live_stream.py:186-328](file://publisher/web/live_stream.py#L186-L328)
- [events.py:31-50](file://publisher/events.py#L31-L50)

## 详细组件分析

### SSE 日志与事件流

SSE 端点通过 FastAPI 的 `StreamingResponse` 构造生成器，将每个事件包装成 `data:` 行并以空行结束。

#### 请求约束

- 响应媒体类型必须为 `text/event-stream`。
- 响应头需要声明 `Cache-Control: no-cache`、`Connection: keep-alive`、`X-Accel-Buffering: no`，以保证反向代理不过滤事件文本，也不提前关闭空闲连接。
- 前端应附加 `Cache-Control: no-cache`、`Connection: keep-alive`，避免中间层缓存或提前终止连接。

#### 协议帧定义

| 阶段 | 内容特征 | 说明 |
|---|---|---|
| 首帧 | `data: {"type":"hello","data":{"logs":[...]}}` | 使用最近 `maxlen` 条日志切片补齐历史，当前历史最大 500 |
| 后续事件 | `data: <完整 JSON>` | JSON 内含 `seq`、`type`、`ts`、`data` |
| 心跳 | `: heartbeat\n\n` | 队列 15 秒无新事件时发送，保持 `keep-alive` 语义 |

#### 后端流处理逻辑

```mermaid
flowchart TD
    Start(["GET /api/events"]) --> Subscribe["bus.subscribe() 获取队列"]
    Subscribe --> Hello["序列化 log_history 最后 200 条"]
    Hello --> SendHello["yield data: hello"]
    SendHello --> LoopStart{"继续消费"}
    LoopStart --> GetEvt["q.get(timeout=15)"]
    GetEvt --> HasEvent{"是否超时"}
    HasEvent -->|"否"| EmitEvent["yield data: event JSON"]
    HasEvent -->|"是"| EmitHeartbeat["yield heartbeat"]
    EmitEvent --> LoopStart
    EmitHeartbeat --> LoopStart
```

**图表来源**
- [app.py:723-747](file://publisher/web/app.py#L723-L747)
- [events.py:11-50](file://publisher/events.py#L11-L50)

#### 断线重连语义

浏览器在 SSE 丢失时会自动重新发起连接。由于 `log_history` 只随首次 `hello` 返回，第二次及以后连接不会重新投递历史日志，因此前端必须维护已渲染日志列表，并仅对新增 `seq` 做增量更新。此外，若 HTTP 层处于代理之后，需配置长连接超时以覆盖 15 秒心跳间隔，否则代理可能在应用层仍活跃的情况下先切断连接。

**章节来源**
- [app.py:723-747](file://publisher/web/app.py#L723-L747)
- [events.py:11-50](file://publisher/events.py#L11-L50)

### MJPEG 直播投屏

MJPEG 端点不是真正编码为 MPEG，而是复用 `multipart/x-mixed-replace` 协议，把 JPEG/PNG 帧当作 multipart 子段反复推送。

#### 查询参数优先级

- `q_preset` 优先于 `q`。
- 两者都传入 `LiveStreamHub.subscribe(task_id, quality)`。
- 质量值若不在预设集合中，`_TaskStream.set_quality()` 会忽略变更，保留当前质量；最终默认走 `png` 预设。

| 预设键 | 格式 | 典型用途 |
|---|---|---|
| `png` | `image/png` | 清晰截图，帧间隔最宽 |
| `hd` | `image/jpeg` | 高清投屏 |
| `sd` | `image/jpeg` | 较低分辨率与更低带宽消耗 |

#### 分界符与帧头

每一帧由三部分组成：

1. 二进制分隔头 `--liveframe\r\nContent-Type: {mime}\r\nCache-Control: no-cache\r\n\r\n`。
2. 图像字节体。
3. 尾部 `\r\n`。

外层 `StreamingResponse` 设置 `media_type="multipart/x-mixed-replace; boundary=liveframe"`，并把分隔头作为每条子段的协议前缀，而不是交给框架处理。

#### 消费循环与空帧退化

```mermaid
flowchart TD
    Start(["GET /api/live/mjpg/{task_id}"]) --> Sub["state.live_hub.subscribe(task_id, quality)"]
    Sub --> Valid{"sub_q 与 st 均有效?"}
    Valid -->|"否"| Empty["返回空流"]
    Valid -->|"是"| CheckLatest{"st.latest 是否存在?"}
    CheckLatest -->|"存在"| PushFirst["输出首帧"]
    CheckLatest -->|"不存在"| WaitLoop
    PushFirst --> WaitLoop["sub_q.get(timeout=2.5)"]
    WaitLoop --> Got{"是否抛出 Empty"}
    Got -->|"否"| OutputItem["输出帧头与图像"]
    Got -->|"是"| Fallback["取 st.latest"]
    Fallback --> LatestValid{"latest 是否为 None?"}
    LatestValid -->|"否"| OutputFallback
    LatestValid -->|"是"| Running{"st.is_running() 为真?"}
    Running -->|"是"| WaitLoop
    Running -->|"否"| End["break 结束连接"]
    OutputItem --> WaitLoop
    OutputFallback --> WaitLoop
```

**图表来源**
- [app.py:443-472](file://publisher/web/app.py#L443-L472)
- [live_stream.py:186-231](file://publisher/web/live_stream.py#L186-L231)
- [live_stream.py:288-320](file://publisher/web/live_stream.py#L288-L320)

当底层抓取线程因页面关闭、导航或 CDP 断开而退出时，`_push_to_subs(item, clear=True)` 会向所有订阅队列写入一次 `None`；该值在输出分支中会导致循环结束，从而主动释放订阅。

#### 响应头契约

| 响应头 | 作用 |
|---|---|
| `media_type=multipart/x-mixed-replace; boundary=liveframe` | 声明分帧边界 |
| `Cache-Control: no-cache, no-store, must-revalidate` | 防止浏览器或代理缓存整张流 |
| `Pragma: no-cache` | 兼容旧版 HTTP 客户端 |
| `Connection: close` | 每个观看者独占一个连接，避免连接复用抢占队列 |
| `X-Accel-Buffering: no` | 禁止 Nginx 缓冲 |

**章节来源**
- [app.py:443-472](file://publisher/web/app.py#L443-L472)
- [live_stream.py:29-186](file://publisher/web/live_stream.py#L29-L186)
- [live_stream.py:186-328](file://publisher/web/live_stream.py#L186-L328)

### LiveStreamHub 与 _TaskStream 协作

`LiveStreamHub` 负责跨任务的 target 管理和 `bus` 事件分发；`_TaskStream` 负责具体 `task_id` 的 CDP 生命周期与消费者队列广播。

```mermaid
classDiagram
    class EventBus {
        +publish(event_type, data) dict
        +log(message, task_id, level) void
        +subscribe() Iterator[Queue]
    }

    class LiveStreamHub {
        -_targets dict
        -_streams dict
        -_stop Event
        -_started bool
        +start() void
        +stop() void
        +status() dict
        +subscribe(task_id, quality) tuple
        +unsubscribe(task_id, queue) void
    }

    class _TaskStream {
        +quality str
        +latest bytes_and_mime
        +fps float
        +is_running() bool
        +set_quality(quality) void
        +add_sub(queue) void
        +remove_sub(queue) void
        +close() void
    }

    class WebState {
        +live_hub LiveStreamHub
    }

    WebState --> LiveStreamHub : "持有实例"
    LiveStreamHub --> _TaskStream : "按 task_id 创建"
    LiveStreamHub --> EventBus : "订阅 live_stream 事件"
    _TaskStream --> _TaskStream : "广播到多个 Queue"
```

**图表来源**
- [live_stream.py:29-328](file://publisher/web/live_stream.py#L29-L328)
- [events.py:11-51](file://publisher/events.py#L11-L51)
- [app.py:29-120](file://publisher/web/app.py#L29-L120)

#### 订阅契约

`LiveStreamHub.subscribe(task_id, quality)` 返回 `(queue_or_None, stream_state)`：

- 未找到 active target 时同时返回 `None`，调用方可提前退出 MJPEG 流。
- 成功路径下返回最大长度为 2 的 `queue.Queue` 和 `_TaskStream` 引用。
- `unsubscribe(task_id, q)` 用于 `finally` 中从集合移除队列，防止长期持有引用。
- 同一 `task_id` 的多个客户端会共用同一段 CDP 抓取线程，并通过各自独立队列接收帧，从而实现多客户端同时观看；但“抢占”实质上是共享生产者，而非竞争同一内存引用。

#### 生命周期判定

`_TaskStream._should_exit()` 综合以下条件决定采集线程是否退出：

- 显式 `close()` 被调用。
- 上游 target 已标记 inactive 超过等待窗口。
- 没有任何观察者且最后取消订阅时间超过空闲容忍阈值。
- 抓取线程异常后再次进入循环时会休眠短暂间隔后重试解析 CDP URL。

**章节来源**
- [live_stream.py:29-186](file://publisher/web/live_stream.py#L29-L186)
- [live_stream.py:186-328](file://publisher/web/live_stream.py#L186-L328)

### 与传统队列模型的关联

虽然 `Publisher` 的任务持久化由 SQLite 队列完成，但实时推送通道并不直接读取数据库，而是在任务入队、认领、完成或失败时通过 `bus.publish("tasks_changed", ...)` 通知前端。日志则由 `bus.log(...)` 统一写入 `log_history`，SSE 首帧据此补齐最近条目。

| 事件源 | 事件类型 | 前端表现 |
|---|---|---|
| 任务入库 | `tasks_changed.action = enqueue` | 刷新待发布任务 |
| 任务认领 | `tasks_changed.action = running` | 标记执行中 |
| 任务成功 | `tasks_changed.action = success` | 刷新结果 |
| 任务失败或重试 | `tasks_changed.action = failed/pending` | 展示错误与重试次数 |
| 业务日志 | `log` | 追加滚动日志，首帧最多补齐 200 条 |
| 录制开始/停止 | `live_stream.state = started/stopped` | 更新 `LiveStreamHub` 目标表 |

**章节来源**
- [queue.py:76-82](file://publisher/queue.py#L76-L82)
- [queue.py:109-114](file://publisher/queue.py#L109-L114)
- [queue.py:136-144](file://publisher/queue.py#L136-L144)
- [queue.py:155-172](file://publisher/queue.py#L155-L172)
- [events.py:19-30](file://publisher/events.py#L19-L30)

## 依赖关系分析

```mermaid
graph LR
    FastAPI["FastAPI 路由"]
    SSE["SSE 事件流"]
    MJPEG["MJPEG 视频流"]
    EventsModule["events.py"]
    ModelsModule["models.py"]
    QueueModule["queue.py"]
    LiveStreamModule["live_stream.py"]

    FastAPI --> SSE
    FastAPI --> MJPEG
    SSE --> EventsModule
    SSE --> QueueModule
    MJPEG --> LiveStreamModule
    LiveStreamModule --> EventsModule
    QueueModule --> EventsModule
    QueueModule --> ModelsModule
```

**图表来源**
- [app.py:443-472](file://publisher/web/app.py#L443-L472)
- [app.py:723-747](file://publisher/web/app.py#L723-L747)
- [events.py:1-51](file://publisher/events.py#L1-L51)
- [queue.py:1-60](file://publisher/queue.py#L1-L60)
- [live_stream.py:1-40](file://publisher/web/live_stream.py#L1-L40)

- 耦合面集中在 `FastAPI`、`EventBus` 和 `LiveStreamHub`。
- 外部依赖主要是浏览器的 CDP WebSocket 和 Uvicorn 提供的异步 I/O。
- 同步队列由标准库 `queue` 承担，适合单进程内低延迟广播；SQLite 负责任务落盘，二者职责解耦。

## 性能注意事项

| 关注点 | 影响 | 建议 |
|---|---|---|
| SSE 心跳周期 | 15 秒为空时产生心跳包，有助于穿越空闲代理 | 将代理 idle timeout 调整为更长值，不要低于 15 秒 |
| SSE 日志历史上限 | 默认 500 条，首帧最多裁剪为 200 条 | 首次连接过大时可考虑分页，避免首帧过长 |
| MJPEG 队列深度 | 帧队列最大长度为 2 | 过慢的下游不会产生堆积，但也不会追赶落后帧 |
| 画面最小发射间隔 | 不同预设对应不同毫秒间隔 | 高并发观看时应选择 `sd`，降低 CDP 解码压力 |
| 多客户端共享 | 同一 `task_id` 多个订阅者共享 CDP 采集线程 | 控制实际观看数，避免过多浏览器 tab 竞争解码资源 |
| `Connection: close` | MJPEG 每个观看者独占连接 | 代理须允许大量短期长连接，否则需合理调整 worker 数与 keep-alive |
| 反向代理缓冲 | 默认可能缓冲文本或图片流 | 明确设置 `X-Accel-Buffering: no` 与不启用 gzip 压缩 |
| Python 代码变更 | SSE/MJPEG 依赖服务端进程 | 修改后端代码必须重启 Uvicorn；静态 HTML/CSS/JS 刷新即生效 |

[本节为通用指导，不直接分析特定源码片段，故不列出章节来源]

## 故障排查指南

| 现象 | 常见原因 | 排查方向 |
|---|---|---|
| SSE 连接很快被关闭 | 代理 idle timeout 小于 15 秒，或未透传 `keep-alive` | 检查网关 idle-timeout、Uvicorn `timeout_keep_alive`、`Connection: keep-alive` 是否到达应用层 |
| SSE 首次正常、重连后无历史日志 | 首帧才发送 `logs`，重连不补发 | 前端自行维护已显示列表并按 `seq` 去重 |
| MJPEG 黑屏或只有首帧 | 未在 `try/finally` 中 `unsubscribe`，或 `Latest` 从未赋值 | 确认 `finally` 块执行；查看 `_should_exit()` 和 `mark_inactive()` 触发条件 |
| 同 `task_id` 多客户端画面互相干扰 | 误以为互斥抢占 | 实际上共享采集线程、各自独立队列；若出现掉帧，优先降质量至 `sd` |
| 连接立即结束 | `LiveStreamHub` 尚未调用 `start()`，或 target 未标记 active | 启动流程必须先 `hub.start()`，再由任务侧通过 bus 广播 `cdp_port` 等信息 |
| 无法解析 CDP 地址 | `cdp_port` 为空或 `/json/list` 返回页面类型不符 | 检查目标浏览器端口、`devtools://` 过滤逻辑和目标页 URL 域名规则 |
| MJPEG 被浏览器或代理缓存 | 缺少 `no-store` 或中间层开启缓存 | 确保 `Cache-Control: no-cache, no-store, must-revalidate` 和 `X-Accel-Buffering: no` 透传到客户端 |
| 改代码后流行为不变 | Uvicorn 仍在加载旧字节码 | 重启后端服务；仅改动静态资源则前端刷新即可生效 |

**章节来源**
- [app.py:443-472](file://publisher/web/app.py#L443-L472)
- [app.py:723-747](file://publisher/web/app.py#L723-L747)
- [live_stream.py:186-328](file://publisher/web/live_stream.py#L186-L328)
- [events.py:1-51](file://publisher/events.py#L1-L51)

## 结论

SSE 与 MJPEG 在此项目中扮演互补角色：

- **SSE 适用于低频到中频事件与日志推送**。它以首帧补齐 `logs`，后续每 15 秒发出心跳，天然适配前端用 `EventSource` 维持长连接并增量渲染界面。
- **MJPEG 适用于浏览器自动化阶段的屏幕录制投屏**。它复用 `multipart/x-mixed-replace` 的分帧语义，通过 `Connection: close` 与 `no-store` 保证浏览器不会跨观看者复用或缓存帧数据。
- **选型关键点不在技术难度，而在消费模型**：SSE 是广播与状态同步，MJPEG 是高吞吐帧序列。生产环境还需在反向代理层明确空闲超时、禁用缓冲，并在后端正确管理 `LiveStreamHub` 的生命周期，以避免连接静默中断或队列泄漏。

[本节为总结性内容，不直接分析特定源码片段，故不列出章节来源]