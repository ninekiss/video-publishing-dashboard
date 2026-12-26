# 实时执行画面（CDP 投屏）

<cite>
**本文档引用的文件**   
- [publisher/worker.py](file://publisher/worker.py)
- [publisher/browser.py](file://publisher/browser.py)
- [publisher/events.py](file://publisher/events.py)
- [publisher/web/live_stream.py](file://publisher/web/live_stream.py)
- [publisher/web/app.py](file://publisher/web/app.py)
- [publisher/web/static/index.html](file://publisher/web/static/index.html)
</cite>

## 目录
1. [引言](#引言)
2. [架构总览](#架构总览)
3. [核心组件](#核心组件)
4. [详细组件分析](#详细组件分析)
5. [依赖分析](#依赖分析)
6. [性能与延迟对比：为何不用截图轮询而用 CDP 流](#性能与延迟对比为何不用截图轮询而用-cdp-流)
7. [常见问题排查](#常见问题排查)
8. [结论](#结论)

## 引言

本章聚焦于系统的“实时执行画面”能力：在 Worker 执行发布任务期间，把浏览器页面的连续画面以视频流形式推送到 Web 控制台。它不是周期性截屏的拼合，而是基于 Chromium DevTools Protocol（CDP）的 `Page.startScreencast` 原生帧流，再由服务端封装成 MJPEG HTTP 响应，前端使用一个普通 `<img>` 直接播放。这样可以在最小化窗口、甚至 headless 模式下依然得到接近实时的画面，同时保证零内存堆积。

## 架构总览

整个链路可以理解为四个阶段：端口分配 → 事件广播 → 采集转发 → HTTP 分发 + 前端渲染。

```mermaid
graph LR
    subgraph "Worker 进程"
        A["Worker._execute"] --> B["_alloc_free_port()"]
        A --> C["persistent_context(..., cdp_port=port)"]
        C --> D["Target.getTargetInfo<br/>取 target_id"]
        A --> E["bus.publish('live_stream', started)"]
    end
    subgraph "LiveStreamHub"
        F["_listen 守护线程<br/>订阅 bus 事件"]
        F --> G["_TaskStream._run 独立守护线程"]
        G --> H["websockets.sync.client.connect(ws_url)"]
        H --> I["Page.enable + Page.startScreencast"]
        I --> J["每帧 screencastFrameAck"]
    end
    subgraph "HTTP 层"
        K["GET /api/live/mjpg/{task_id}"]
        K --> L["StreamingResponse(multipart/x-mixed-replace)"]
    end
    subgraph "浏览器端"
        M["index.html <img id='liveImg'>"]
    end
    E --> F
    J --> K
    L --> M
```

**Diagram sources**   
- [publisher/worker.py:199-206](file://publisher/worker.py#L199-L206)   
- [publisher/browser.py:30-45](file://publisher/browser.py#L30-L45)   
- [publisher/events.py:19-42](file://publisher/events.py#L19-L42)   
- [publisher/web/live_stream.py:250-315](file://publisher/web/live_stream.py#L250-L315)   
- [publisher/web/app.py:443-472](file://publisher/web/app.py#L443-L472)

关键要点：
- **每个任务独占本地端口**。`_alloc_free_port()` 通过临时 socket 向操作系统申请空闲端口，随后通过 Playwright 启动参数 `--remote-debugging-port=<port>` 透传给 Chromium。
- **target_id 精准定位页面**。拿到上下文后立刻新建一次 CDP 会话调用 `Target.getTargetInfo`，取得当前页面的 `targetId` 后分离会话，避免长期占用。
- **通过总线解耦**。Worker 只负责发出 `live_stream started/stopped` 事件，`LiveStreamHub` 独立监听，二者互不阻塞。
- **按需拉取而非始终推流**。`_TaskStream` 只在有观察者时才持续抓取，并在无人观看或任务结束时自动回收线程。

## 核心组件

### 组件职责一览

| 组件 | 文件位置 | 主要职责 |
|---|---|---|
| `_alloc_free_port()` | [publisher/worker.py:20-28](file://publisher/worker.py#L20-L28) | 分配本机空闲 TCP 端口 |
| `persistent_context()` | [publisher/browser.py:30-80](file://publisher/browser.py#L30-L80) | 拉起带调试端口的 Chromium 实例 |
| `EventBus` | [publisher/events.py:10-45](file://publisher/events.py#L10-L45) | 进程内发布/订阅队列 |
| `QUALITY_PRESETS` | [publisher/web/live_stream.py:13-17](file://publisher/web/live_stream.py#L13-L17) | 三档画质定义 |
| `_TaskStream` | [publisher/web/live_stream.py:22-238](file://publisher/web/live_stream.py#L22-L238) | 单任务流状态机 + 抓帧线程 |
| `LiveStreamHub` | [publisher/web/live_stream.py:240-328](file://publisher/web/live_stream.py#L240-L328) | 全局调度器 + 总线订阅者 |
| `/api/live/mjpg/{task_id}` | [publisher/web/app.py:443-472](file://publisher/web/app.py#L443-L472) | MJPEG HTTP 输出 |
| 前端 `<img id="liveImg">` | [publisher/web/static/index.html:247](file://publisher/web/static/index.html#L247) | 单标签直接播放 |

**Section sources**
- [publisher/worker.py:20-28](file://publisher/worker.py#L20-L28)
- [publisher/browser.py:30-45](file://publisher/browser.py#L30-L45)
- [publisher/events.py:10-45](file://publisher/events.py#L10-L45)
- [publisher/web/live_stream.py:13-17](file://publisher/web/live_stream.py#L13-L17)
- [publisher/web/app.py:443-472](file://publisher/web/app.py#L443-L472)

## 详细组件分析

### 一、端口分配与 target_id 获取（Worker 侧）

当 Worker 领取到一个任务并开始执行时，会先在账户锁保护下完成以下动作：

1. 调用 `_alloc_free_port()` 请求一个未被占用的回环端口；
2. 打开 `persistent_context(profile_dir, ..., cdp_port=cdp_port)`，内部会把 `--remote-debugging-port=<port>` 追加到 Chromium 启动参数列表；
3. 从上下文里取第一个页面，新建一个短生命周期的 CDP 会话，发送 `Target.getTargetInfo` 并读取返回的 `targetId`；
4. 立即 `s.detach()` 释放会话；
5. 通过 `bus.publish("live_stream", {...})` 广播 `started` 事件，携带 `task_id`、`cdp_port`、`target_id`、`platform`、`account`；
6. 任务收尾时由 `finally` 块发出对应的 `stopped` 事件。

这个设计有两个重要含义：一是 `cdp_port` 是随任务动态变化的，Hub 不能硬编码任何固定端口；二是 `target_id` 可能为空字符串（例如极端情况下 CDP 会话创建失败），因此消费方必须做好降级策略。

**Section sources**
- [publisher/worker.py:20-28](file://publisher/worker.py#L20-L28)
- [publisher/worker.py:199-231](file://publisher/worker.py#L199-L231)
- [publisher/browser.py:30-45](file://publisher/browser.py#L30-L45)

### 二、LiveStreamHub：事件驱动与按任务隔离

#### 类关系图

```mermaid
classDiagram
    class LiveStreamHub {
        -dict _targets
        -dict _streams
        -threading.Event _stop
        -bool _started
        +start() void
        +stop() void
        +_listen() void
        +status() dict
        +subscribe(task_id, quality) tuple
        +unsubscribe(task_id, q) void
    }

    class _TaskStream {
        -int task_id
        -dict _target
        -str quality
        -set _subs
        -threading.Thread _thread
        -bytes latest
        -float fps
        +viewer_count int
        +set_quality(quality) void
        +update_target(target) void
        +mark_inactive() void
        +add_sub(q) void
        +remove_sub(q) void
        +ensure_thread() void
        +is_running() bool
        +close() void
        +_should_exit() bool
        +_push_to_subs(item, clear) void
        +_resolve_ws_url() str
        +_run() void
    }

    class EventBus {
        -set _subscribers
        +publish(event_type, data) dict
        +log(message, task_id, level) void
        +subscribe() contextmanager
    }

    LiveStreamHub --> _TaskStream : "持有多个"
    LiveStreamHub --> EventBus : "subscribe()"
    _TaskStream --> EventBus : "无直接依赖"
```

**Diagram sources**
- [publisher/web/live_stream.py:22-238](file://publisher/web/live_stream.py#L22-L238)
- [publisher/web/live_stream.py:240-328](file://publisher/web/live_stream.py#L240-L328)
- [publisher/events.py:10-45](file://publisher/events.py#L10-L45)

#### Hub 的工作循环

`LiveStreamHub.start()` 只做一次幂等标记，然后起一条名为 `live-stream-bus` 的守护线程进入 `_listen()`。该循环通过 `bus.subscribe()` 拿到的队列（容量 500）不断读事件，过滤 `type == "live_stream"`：

- 收到 `state == "started"` 且带 `cdp_port`：写入 `_targets[task_id]` 元数据（含 `active=True`、`started_at`）；如果对应 `_TaskStream` 已存在则调用 `update_target` 刷新；
- 收到 `state == "stopped"`：将目标 `active` 置为 False，并对已有 `_TaskStream` 调用 `mark_inactive()` 启动惰性回收。

外部 API `subscribe()` 会根据 task_id 惰性创建 `_TaskStream`，设置本次连接的画质档位，返回一个 `maxsize=2` 的订阅队列，并触发底层抓帧线程启动；`unsubscribe()` 反向清理。

**Section sources**
- [publisher/web/live_stream.py:240-328](file://publisher/web/live_stream.py#L240-L328)
- [publisher/events.py:10-45](file://publisher/events.py#L10-L45)

### 三、_TaskStream：CDP 直连与逐帧 ACK

这是整条链路中最关键的实现体。它的生命周期由两条规则控制：

- **有人观看才抓帧**：`_should_exit()` 判断，若任务 inactive 超过 `TASK_STOP_GRACE`（2.5 秒），或最后一个订阅者退出超过 `VIEWER_IDLE_GRACE`（6 秒），线程主动退出；
- **异常即断线重连**：WS 收包出错（页面导航、浏览器关闭等）不会终止线程，而是等待 0.8 秒后继续外层 while 循环重连。

#### 抓帧主流程时序图

```mermaid
sequenceDiagram
    participant Client as "浏览器 <img>"
    participant App as "/api/live/mjpg"
    participant Hub as "LiveStreamHub"
    participant TS as "_TaskStream 线程"
    participant CDP as "Chromium CDP"

    Client->>App: GET /api/live/mjpg/{id}?q=png
    App->>Hub: subscribe(task_id, quality)
    Hub-->>App: (sub_q, stream)
    App->>TS: ensure_thread()
    TS->>TS: _resolve_ws_url() 经 http://127.0.0.1:{port}/json/list
    TS->>CDP: connect(webSocketDebuggerUrl)
    TS->>CDP: Page.enable
    TS->>CDP: Page.startScreencast(params)
    loop 每一帧
        CDP-->>TS: Page.screencastFrame(sessionId,data)
        TS->>CDP: Page.screencastFrameAck(sessionId)
        TS->>TS: 更新 fps 滚动窗口
        TS->>Hub: _push_to_subs(item)
        Hub-->>App: sub_q.put_nowait(item)
        App-->>Client: multipart 分片 yield
    end
    Note over TS,CDP: 若 WS 断开或 should_exit() 为真，跳出内层重新走外层 while 重连
```

**Diagram sources**
- [publisher/web/live_stream.py:139-238](file://publisher/web/live_stream.py#L139-L238)
- [publisher/web/app.py:443-472](file://publisher/web/app.py#L443-L472)

#### WebSocket URL 解析细节

`_resolve_ws_url()` 会先通过 `urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list")` 拉取 CDP 目标列表，然后依次尝试：

1. 若 target_id 命中，直接返回其 `webSocketDebuggerUrl`；
2. 否则按平台匹配域名关键字（抖音 `douyin.com`、B站 `bilibili.com`）；
3. 最后兜底取任意可用 page。

这一步保证了即使 target_id 缺失也能落到正确页面，也避免了 devtools 自身页面被误选。

#### 每帧 ACK 的重要性

CDP 的 screencast 是“拉式”协议：浏览器每次产生一帧，只有在收到对应的 `Page.screencastFrameAck` 后才会推送下一帧。代码中用一个自增计数器 `self._ack_id += 1` 生成请求 ID，并把收到的 `sessionId` 原样回填。**任何一帧漏 ack 都会造成浏览器停止发帧，从而表现为“画面永久卡住”**，这也是最常见的“内存增长 / 帧停”根因之一。

**Section sources**
- [publisher/web/live_stream.py:22-238](file://publisher/web/live_stream.py#L22-L238)

### 四、分辨率与质量档位

系统预置了三档，均保留最大尺寸上限，但通过 JPEG 质量和尺寸做权衡：

| 档位 key | 图像格式 | maxWidth | maxHeight | everyNthFrame | 采样间隔 PRESET_INTERVAL | 用途说明 |
|---|---|---|---|---|---|---|
| `png` | png（无损） | 3840 | 2160 | 1 | 0.2 s | 超清无损，原生全像素，默认档 |
| `hd` | jpeg (quality=92) | 3840 | 2160 | 1 | 0.1 s | 高清原尺寸，兼顾带宽与清晰度 |
| `sd` | jpeg (quality=75) | 1920 | 1200 | 1 | 0.08 s | 省流画质，缩小尺寸换取流畅度 |

几个关键点：
- **为什么保持 3840×2160**：把 `maxWidth/maxHeight` 设得足够大，等价于告诉 CDP “不要缩放”，从而拿到浏览器的原生分辨率。一旦这里传入了较小值（比如 1280×720），CDP 端就会先把页面位图降采样再编码，最终观感就是“画面模糊”。这是排障时最容易忽略的细节。
- **PRESET_INTERVAL 只是“下发节流”**，并非抓帧节流。所有 CDP 帧都会被 recv、ACK 并缓存到 `latest`，只是在推给订阅者时按档位间隔丢弃中间帧，从而平衡 CPU 与网络。
- **切换画质通过关闭 WS 触发重连**：`set_quality()` 发现档位变化时会 `ws.close()`，外层 while 循环随即用新 params 重新 `connect` 并重发 `Page.startScreencast`。这种方式比运行中动态改参数更稳妥，因为 `Page.startScreencast` 的参数是会话级生效的。

**Section sources**
- [publisher/web/live_stream.py:13-21](file://publisher/web/live_stream.py#L13-L21)
- [publisher/web/live_stream.py:60-70](file://publisher/web/live_stream.py#L60-L70)
- [publisher/web/live_stream.py:158-168](file://publisher/web/live_stream.py#L158-L168)

### 五、MJPEG 分发：StreamingResponse 与队列丢帧策略

`/api/live/mjpg/{task_id}` 是一个长连接流式接口，核心特征如下：

- **Content-Type**：`multipart/x-mixed-replace; boundary=liveframe`；
- **每帧自定义头**：`--liveframe\r\nContent-Type: image/png|image/jpeg\r\nCache-Control: no-cache\r\n\r\n`，紧随其后是该帧原始二进制 + `\r\n`；
- **响应头**：显式关闭缓存（`no-cache, no-store, must-revalidate`）、禁止代理缓冲（`X-Accel-Buffering: no`）、`Connection: close`。

生产者-消费者之间的背压处理是这个接口的精髓：

```mermaid
flowchart TD
    Start(["新帧到达"]) --> LockSub["加锁复制订阅队列列表"]
    LockSub --> Loop{"遍历每个 sub_q"}
    Loop --> FullCheck{"队列已满？"}
    FullCheck -->|"是"| DropOld["get_nowait() 清空旧帧"]
    FullCheck -->|"否"| PutNew["put_nowait(item)"]
    DropOld --> PutNew
    PutNew --> NextSub{"还有下一个订阅者？"}
    NextSub -->|"是"| Loop
    NextSub -->|"否"| Done(["结束"])
```

**Diagram sources**
- [publisher/web/live_stream.py:117-128](file://publisher/web/live_stream.py#L117-L128)

订阅队列固定 `queue.Queue(maxsize=2)`，一旦写满就丢弃最旧的帧——这保证了**任何时刻推给前端的都是最近的一帧，而不是积压的旧帧**，也就是所谓的“零延迟优先”。这也解释了为什么切画质时前端能几乎立刻看到变化：不需要等待积压队列排空。

此外，客户端超时兜底也在路由里：`sub_q.get(timeout=2.5)` 拿不到时退化为发送 `st.latest`；若 `st.latest` 也为空且线程已退出，则正常结束流。

**Section sources**
- [publisher/web/app.py:443-472](file://publisher/web/app.py#L443-L472)
- [publisher/web/live_stream.py:117-128](file://publisher/web/live_stream.py#L117-L128)

### 六、前端 `<img>` 行为约定

前端并没有使用 `<video>` 或 MSE，只是一个普通的 `<img id="liveImg">`，把 MJPEG 响应作为 src。相关行为集中在 index.html 的实时面板逻辑中：

- **流式模式避免反复重置 src**。代码中维护了 `liveStreamTaskId` 与 `img.dataset.mode` 两个哨兵值，只有当“任务 ID 变了”或“模式从 shot 切到 stream”时才真正赋值 `img.src = liveStreamUrl(tid)`。若在流式模式下每次刷新都重写 src，浏览器会中断当前连接并发起新的 GET，导致画面频繁黑屏和反复重连。URL 中携带 `?v=${Date.now()}` 仅用于首次建立连接时绕过缓存，不会在流存活期间再次修改。
- **流结束后回落截图**。`onLiveMainImgError()` 会在 `<img>` 的 onerror 触发时被调用：删除 `liveStreams` 中对应条目、把 mode 改回 `shot`、若有 `liveCurrentPath` 则把 src 指向最近的步骤截图，并更新标题为“（已切换为截图显示）”。这样即便 MJPEG 流被服务端关闭，界面也不会停在空白页。
- **画质与来源持久化**。`liveSrcMode`、`liveQuality` 保存在 localStorage，刷新后沿用上一次选择；切到“步骤截图”模式时会自动禁用画质下拉框。

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Streaming : "选中运行中任务且模式为 stream"
    Streaming --> Streaming : "src 保持不变，仅首帧建立连接"
    Streaming --> FallbackShot : "onerror 触发（流中断）"
    FallbackShot --> Streaming : "切回 stream 模式"
    FallbackShot --> Idle : "无最新截图"
    Streaming --> Idle : "用户手动切换到 shot"
```

**Diagram sources**
- [publisher/web/static/index.html:819-884](file://publisher/web/static/index.html#L819-L884)
- [publisher/web/static/index.html:247](file://publisher/web/static/index.html#L247)

**Section sources**
- [publisher/web/static/index.html:224-249](file://publisher/web/static/index.html#L224-L249)
- [publisher/web/static/index.html:819-884](file://publisher/web/static/index.html#L819-L884)

## 依赖分析

```mermaid
graph TB
    Worker["publisher.worker.Worker"] --> BrowserMod["publisher.browser.persistent_context"]
    Worker --> EventsBus["publisher.events.bus"]
    AppPy["publisher.web.app"] --> LiveHub["publisher.web.live_stream.LiveStreamHub"]
    LiveHub --> EventsBus
    LiveHub --> WSCli["websockets.sync.client"]
    LiveHub --> UrlList["http://127.0.0.1:{port}/json/list"]
    Frontend["static/index.html"] --> ApiMjpg["GET /api/live/mjpg/{task_id}"]
    ApiMjpg --> LiveHub
```

**Diagram sources**
- [publisher/worker.py:1-18](file://publisher/worker.py#L1-L18)
- [publisher/web/live_stream.py:1-11](file://publisher/web/live_stream.py#L1-L11)
- [publisher/web/app.py:31-33](file://publisher/web/app.py#L31-L33)

依赖方向非常清晰：**Worker 只向上游发事件，不感知 Hub 的存在；Hub 只依赖标准库 + websockets，不反向依赖 Worker；Web 层是唯一把它们串起来的地方。** 这种单向依赖使得单独测试 Hub 时无需拉起真实浏览器，只需伪造总线事件即可。

## 性能与延迟对比：为何不用截图轮询而用 CDP 流

| 维度 | 周期截图轮询 | CDP `Page.startScreencast` 流 |
|---|---|---|
| 触发方式 | 定时调 `page.screenshot()`，串行阻塞 | 浏览器主动 push，异步回调 |
| 单帧开销 | 完整 PNG 编码 + 磁盘 IO + Base64 | 编码器增量压缩，无磁盘落盘 |
| 延迟 | 通常 ≥ 半个轮询周期，抖动大 | 帧级别，理论上一个 RTT |
| 丢帧表现 | 天然丢帧，卡顿明显 | 队列满则丢旧帧，保持“最新即最新” |
| 多路并发 | N 个任务 × 截图频率，CPU 线性上升 | 仅在有人订阅时才抓帧，闲置自动回收 |
| 分辨率控制 | 需自行决定 viewport 尺寸 | 由 `maxWidth/maxHeight` 声明式指定，可保原生 |
| 前端适配 | 需要 JS 拼接 Blob URL 替换 img | 单个 `<img>` 原生支持 MJPEG |

结合本项目场景（后台守护队列、窗口可能最小化、多人同时观察不同任务），CDP 流的优势尤其明显：Worker 本身已经拥有 Chromium 会话，复用它的调试通道几乎没有额外成本；而截图方案会与自动化操作争抢同一页面的渲染与编码资源，容易造成“正在操作”与“正在截图”互相拖慢。

## 常见问题排查

### 1. CDP 连接失败（拿不到 ws_url）

**现象**：日志里反复出现重连，前端一直显示“暂无实时画面”。  
**排查路径**：
- 确认 Worker 是否真的发布了 `live_stream started` 且带了 `cdp_port`（见 [publisher/worker.py:201-206](file://publisher/worker.py#L201-L206)）；
- 检查 `_resolve_ws_url()` 内的 `http://127.0.0.1:{port}/json/list` 是否可达、超时是否为 2.5 秒（见 [publisher/web/live_stream.py:139-160](file://publisher/web/live_stream.py#L139-L160)）；
- 注意 `target_id` 可能为空串，此时会退化成按平台域名匹配，若页面尚未导航到目标站点也会找不到；
- 查看 `_TaskStream._run()` 的 except 分支，异常会被吞掉并 0.8 秒后重试，所以“看似静默的重连”其实是正常行为。

### 2. 画面模糊

**最常见原因**：调用方覆盖了 `maxWidth/maxHeight`。只要传入的值小于浏览器实际视口（例如某些工具默认 1280×720），CDP 就会先降采样再编码，无论之后怎么放大都不会恢复细节。请确认使用的是 `QUALITY_PRESETS` 中定义的 3840×2160 上限，且 `format` 为 png 或高质量 jpeg（见 [publisher/web/live_stream.py:13-17](file://publisher/web/live_stream.py#L13-L17)）。  
其次检查画质档位：`sd` 档固定为 1920×1200 JPEG quality=75，在高分屏上天然偏糊，属预期行为。

### 3. 流中断 / 卡在最后一帧

- 先排除前端反复重置 src 的问题：确认 `img.src` 没有被定时器反复覆盖（见 [publisher/web/static/index.html:825-830](file://publisher/web/static/index.html#L825-L830)）；
- 再检查 WS 是否被意外关闭：`set_quality()` 会主动关闭 WS 以触发重连，若外部逻辑频繁调用则会表现为“一直闪断”；
- 若是浏览器崩溃或页面导航导致的 `recv` 抛错，属于正常重连路径，观察是否能在几秒内恢复。

### 4. 内存持续增长

**首要嫌疑是漏 ack**。CDP 要求对每一帧 `Page.screencastFrame` 回复同 sessionId 的 `Page.screencastFrameAck`，否则浏览器会认为缓冲区已满而暂停推流，服务端则表现为长时间收不到帧、`latest` 不更新、上层队列无法推进。检查点见 [publisher/web/live_stream.py:181-190](file://publisher/web/live_stream.py#L181-L190)，重点确认：
- `sessionId` 是否原样回填（不能置空）；
- ACK 是否在节流判断之前发送（当前实现满足，先发 ACK 再判断是否要对外推帧）；
- 异常分支是否会跳过某次 ACK。

次要因素包括 `_frame_times` 滚动窗口（maxlen=120，有界，安全）以及 `latest` 只保留最后一帧（有界，安全），因此排查时应优先聚焦 ACK 链路而非容器结构。

**Section sources**
- [publisher/web/live_stream.py:139-238](file://publisher/web/live_stream.py#L139-L238)
- [publisher/web/app.py:443-472](file://publisher/web/app.py#L443-L472)
- [publisher/web/static/index.html:873-884](file://publisher/web/static/index.html#L873-L884)

## 结论

这套 CDP 投屏机制通过“端口按任务分配 + 事件总线解耦 + 独立守护线程直连 WS + MJPEG 惰性分发”的组合，实现了在极低改动成本下获得准实时、低延迟、可控分辨率的浏览器画面。理解三条主线就能掌握全貌：**Worker 负责暴露调试入口并通过总线告知世界；Hub 按任务建流、按订阅者数量决定开闭；路由层把内部队列翻译成浏览器天然支持的 MJPEG**。运维层面的三个高频问题（连接失败、画面模糊、内存增长）都能回溯到具体的一行代码：端口与 target_id 解析、`QUALITY_PRESETS` 的尺寸声明、以及逐帧 ACK 的完整性。