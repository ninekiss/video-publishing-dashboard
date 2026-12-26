# Web 前端（static/index.html）

<cite>
**本文档引用的文件**
- [index.html](file://publisher/web/static/index.html)
- [app.py](file://publisher/web/app.py)
- [live_stream.py](file://publisher/web/live_stream.py)
- [events.py](file://publisher/events.py)
- [worker.py](file://publisher/worker.py)
- [scanner.py](file://publisher/scanner.py)
</cite>

## 目录

1. [简介](#简介)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能注意事项](#性能注意事项)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 简介

`publisher/web/static/index.html` 是一个完全基于原生 HTML、CSS 与浏览器 `fetch`、`EventSource` 的**单页应用**。它没有使用 React、Vue、Vite、Webpack 或任何打包工具，也没有构建步骤。修改样式、布局或交互逻辑后，刷新浏览器即可看到效果；若页面未响应，可在开发者工具中检查请求路径是否被反向代理或部署服务器正确转发到 `http://localhost:<端口>/api/*`。

该单页应用是「视频发布工作台」的前端层，主要职责是：

- 展示本地素材库（视频、封面、YAML 文案）。
- 显示队列任务的状态、进度条与错误信息。
- 通过 SSE 实时订阅任务变化、日志、Worker 状态和实时画面状态。
- 调用后端 REST 接口完成扫描、入队、重试、取消、启动/停止 Worker、账号登录态检测等操作。
- 通过 MJPEG `<img>` 标签播放由后端转发的浏览器录屏帧。

**本节来源**
- [index.html:1-20](file://publisher/web/static/index.html#L1-L20)
- [index.html:201-230](file://publisher/web/static/index.html#L201-L230)

## 项目结构

Web 前端位于 `publisher/web/` 下，采用“一个入口页面 + Python FastAPI 服务”的组织方式：

```text
publisher/
├── web/
│   ├── static/
│   │   └── index.html          # 原生单页应用
│   ├── app.py                  # FastAPI 路由、事件总线 SSE、资源安全校验
│   ├── live_stream.py          # LiveStreamHub、每个任务的录制线程与 MJPEG 转发
│   └── __main__.py             # 服务启动入口
├── events.py                   # EventBus：任务事件、日志、Worker 状态
├── worker.py                   # Worker：执行平台插件、发 task_progress / task_finished
├── scanner.py                  # 扫描 inbox 目录、生成 ScannedAsset
└── queue.py                    # 任务队列持久化
```

前端文件自身不再拆分为 `.js` 模块；全部脚本放在 `index.html` 的末尾 `<script>` 内。这是为降低部署复杂度而做的刻意选择，代价是脚本体积较大，但换来的是「改完即看」的开发体验。

```mermaid
graph TB
    Browser["浏览器<br/>打开 http://localhost:<端口>/"] --> Root["GET /<br/>返回 index.html"]
    Root --> Index["publisher/web/static/index.html"]
    Index --> State["GET /api/state<br/>获取任务、Worker、账号与实时流"]
    Index --> Events["SSE /api/events<br/>tasks_changed / log / worker_state"]
    Index --> Scan["GET /api/scan?dir=&recursive="]
    Index --> Enqueue["POST /api/tasks/enqueue"]
    Index --> Start["POST /api/worker/start"]
    Index --> Stop["POST /api/worker/stop"]
    Index --> Media["GET /api/media?path="]
    Index --> MJPEG["GET /api/live/mjpg/{task_id}?q="]
    State --> AppPy["FastAPI app.py"]
    Scan --> Scanner["scanner.py scan_directory"]
    Start --> WorkerPy["worker.py / api/worker/start"]
    Stop --> WorkerPy
    Media --> AllowedRoots["is_media_allowed 安全白名单"]
    MJPEG --> LiveHub["live_stream.LiveStreamHub"]
```

**图表来源**
- [index.html:630-700](file://publisher/web/static/index.html#L630-L700)
- [index.html:830-930](file://publisher/web/static/index.html#L830-L930)
- [app.py:401-460](file://publisher/web/app.py#L401-L460)
- [app.py:461-520](file://publisher/web/app.py#L461-L520)

**本节来源**
- [app.py:401-460](file://publisher/web/app.py#L401-L460)
- [index.html:1-20](file://publisher/web/static/index.html#L1-L20)

## 核心组件

前端可划分为五个关键区域，它们共同构成工作台的交互闭环。

| 区域 | 作用 | 关键 DOM 与行为 |
|---|---|---|
| 控制台头部 | 显示端口上下文下的 Worker 状态与启动按钮 | `#workerBadge`、`#workerDot`、`#workerText`、`#btnStopWorker`、`#sseStatus` |
| 任务列表 | 按状态统计卡片、任务卡片、进度条、操作按钮 | `#statChips`、`#taskList` |
| 实时画面 | 支持“连续视频流”和“步骤截图”两种模式 | `#liveScreenWrap`、`#liveImg`、`#livePlaceholder` |
| 控制台日志 | 追加带时间戳与任务号前缀的行，自动滚动 | `#logBox`、`#logAutoScroll` |
| 底部脚本 | 全局 `appState`、SSE 连接、批量入队与 Worker 控制 | `<script>` 结尾段 |

### 控制台头部

头部最左侧是标题，随后是一个徽章，内部圆点颜色反映 Worker 存活状态：

- 无 Worker：灰点 + 文字“Worker 已停止”。
- Worker 运行：绿色发光圆点 + “Worker 运行中”。
- 顶部状态文本由 SSE 的 `hello` 之后进入连接就绪状态时更新。

头部的“启动守护队列”会调用 `startWorker('daemon')`，“跑一轮当前任务”调用 `startWorker('once')`，“停止 Worker”调用 `/api/worker/stop`。三个选择器——演练模式、窗口模式、并发数——在值改变时先尝试写入后端；如果 Worker 未运行，则仅保存在内存中，下次启动生效。

**本节来源**
- [index.html:44-110](file://publisher/web/static/index.html#L44-L110)
- [index.html:630-700](file://publisher/web/static/index.html#L630-L700)
- [app.py:90-160](file://publisher/web/app.py#L90-L160)

### 任务列表

任务区提供四类能力：

1. **状态统计卡片**：由 `/api/state` 返回的 `counts` 渲染，点击后可过滤任务行。
2. **任务卡片**：每项显示标题、进度条、步骤、尝试次数、创建时间和失败错误。
3. **状态胶囊**：`pending`、`running`、`success`、`failed`、`canceled` 分别对应不同背景色。
4. **操作按钮**：查看结果截图、设为实时画面、取消待办任务、失败任务重新入队。

进度更新不依赖全量刷新；当收到 `task_progress` 事件时，前端通过 `[data-task-row="{id}"]` 定位卡片节点并直接修改进度条宽度与步骤文本，从而避免整块表格重绘。

**本节来源**
- [index.html:201-260](file://publisher/web/static/index.html#L201-L260)
- [index.html:751-780](file://publisher/web/static/index.html#L751-L780)
- [index.html:1005-1040](file://publisher/web/static/index.html#L1005-L1040)

### 实时画面区域

实时画面区域是本系统中最容易让用户困惑的部分。它同时承载两条数据通路：

| 模式 | 数据来源 | 说明 |
|---|---|---|
| 实时视频流 | `GET /api/live/mjpg/{task_id}` | 浏览器从 CDP 抓取 Page screencastFrame，经后端转为 multipart MJPEG |
| 步骤截图 | `GET /api/media?path=` | 后端写盘的视频截图路径 |

画面左上角徽章 `#liveStreamBadge` 只在“实时视频流”激活时显示；下方提示栏会拼接“任务号 + 画质描述 + 更新时间”。`#liveQuality` 默认禁用，直到用户切换到“实时视频流”后才启用；`png` 对应无损 PNG，`hd` 对应 JPEG92，`sd` 是省流选项。

`syncLiveStream()` 决定最终使用哪条图片地址：若有活动流任务，则指向 MJPEG；否则回退到最近截图或隐藏图片回到占位提示。`onLiveMainImgError()` 处理加载失败时的回退路径，防止一张失败的网络请求阻塞后续画面。

**本节来源**
- [index.html:230-290](file://publisher/web/static/index.html#L230-L290)
- [index.html:780-920](file://publisher/web/static/index.html#L780-L920)

### 控制台日志区

日志区是一个高度固定的滚动框，每行以 `<span class="log-time">` 开头，再拼接可选的任务号前缀与消息正文。前端对 `appendLog` 做了长度限制：DOM 元素超过 600 行时移除最早的一行，这可以避免长时间运行时页面卡顿。

日志来自 SSE 的 `log` 类型事件，初始连接还会一次性回放历史记录中的 `log` 事件。

**本节来源**
- [index.html:170-195](file://publisher/web/static/index.html#L170-L195)
- [index.html:990-1010](file://publisher/web/static/index.html#L990-L1010)
- [events.py:1-51](file://publisher/events.py#L1-L51)

### 与后端的交互总表

| 前端调用 | 方法 | 路径 | 用途 |
|---|---|---|---|
| 首次加载 | GET | `/api/state` | 任务、Worker、账号、插件、inbox 路径 |
| SSE 长连接 | EventSource | `/api/events` | `tasks_changed`、`task_finished`、`log`、`worker_state`、`task_progress`、`account_login`、`live_stream` |
| 启动 Worker | POST | `/api/worker/start` | `mode`、`workers`、`browser_mode`、`dry_run_override`、`hold_seconds` |
| 停止 Worker | POST | `/api/worker/stop` | 通知后台线程退出 |
| 扫描素材 | GET | `/api/scan?dir=&recursive=` | 生成本地素材库项 |
| 上传文件 | POST | `/api/upload?filename=` | 二进制文件体 |
| 批量入队 | POST | `/api/tasks/enqueue` | 带 `force`、`items[].platforms`、`extra` |
| 重试 | POST | `/api/tasks/retry` | 单个或全部失败任务 |
| 取消 | POST | `/api/tasks/cancel` | 取消待办任务 |
| 媒体预览 | GET | `/api/media?path=` | 支持 `Range` 分片 |
| 实时视频流 | GET | `/api/live/mjpg/{task_id}?q=` | 返回 MJPEG |

**本节来源**
- [index.html:630-700](file://publisher/web/static/index.html#L630-L700)
- [index.html:740-760](file://publisher/web/static/index.html#L740-L760)
- [index.html:990-1050](file://publisher/web/static/index.html#L990-L1050)
- [app.py:401-560](file://publisher/web/app.py#L401-L560)

## 架构总览

下图给出页面生命周期中的数据走向：页面首先拉取静态状态，然后建立 SSE 通道；Worker 执行期间，后端通过 `EventBus` 向所有订阅者推送任务进度与日志；实时画面则走另一条 WebSocket → screencastFrame → MJPEG 的数据通路。

```mermaid
sequenceDiagram
    participant B as "浏览器"
    participant FE as "index.html 脚本"
    participant API as "FastAPI app.py"
    participant BUS as "EventBus"
    participant L as "LiveStreamHub"
    participant W as "Worker"

    B->>FE: 打开 http://localhost:端口
    FE->>API: GET /api/state
    API-->>FE: { tasks, worker, accounts, ... }
    FE->>API: EventSource /api/events
    API->>BUS: publish("hello", logs)
    BUS-->>API: 历史日志
    API-->>FE: hello + 历史 log

    Note over FE,W: 用户启动 Worker 或新任务开始
    FE->>API: POST /api/worker/start
    API->>W: run_once() / run_forever()
    W->>BUS: publish("task_progress", {...})
    BUS-->>API: 分发至 SSE 客户端
    API-->>FE: task_progress
    FE->>FE: 局部更新进度条
    API->>L: subscribe(task_id)
    L-->>API: queue + latest frame
    API-->>FE: GET /api/live/mjpg/{task_id}
    FE->>B: img.src = MJPEG
```

**图表来源**
- [index.html:630-700](file://publisher/web/static/index.html#L630-L700)
- [index.html:990-1050](file://publisher/web/static/index.html#L990-L1050)
- [app.py:461-520](file://publisher/web/app.py#L461-L520)
- [events.py:20-51](file://publisher/events.py#L20-L51)
- [worker.py:105-170](file://publisher/worker.py#L105-L170)

## 详细组件分析

### 前端全局状态与会话管理

前端用一个对象集中保存跨函数共享的状态：

| 变量 | 含义 |
|---|---|
| `appState` | 来自 `/api/state` 的任务、Worker、账号、插件、inbox_dir |
| `assets` | 扫描结果，作为“选择集合”的来源 |
| `selected` | 以 `video_path` 为键的选择集合 |
| `liveTaskId` | 用户手动选中的实时画面任务 |
| `liveCurrentPath` | 当前回退截图的路径 |
| `liveStreams` | 后端发布的 `live_stream` 活动任务 ID |
| `liveSrcMode` | `stream` 或 `shot`，同时写回 `localStorage` |
| `liveQuality` | `png` / `hd` / `sd`，同时写回 `localStorage` |
| `filterStatus` | 当前任务列表筛选状态 |
| `stateTimer` | 防抖定时器，避免短时间内频繁刷新状态 |

`loadState()` 承担初始化职责：拉取状态、渲染 Worker、账号、统计、任务、批量平台选项、扫描目录默认值与递归勾选；若扫描目录尚未初始化，则填充 inbox 目录并立即扫描。

`scheduleLoadState()` 用 `setTimeout` 把连续刷新请求合并为最多一次延迟执行，这是避免 Worker 高频 `publish` 导致大量重复 HTTP 请求的主要手段。

**本节来源**
- [index.html:630-720](file://publisher/web/static/index.html#L630-L720)
- [index.html:718-735](file://publisher/web/static/index.html#L718-L735)

### 真实任务数据流时序

下面以“扫描 → 入队 → 启动 Worker → 任务执行”这一典型流程为主线，展示前后端交互顺序。

```mermaid
sequenceDiagram
    participant User as "用户"
    participant UI as "index.html"
    participant Scan as "GET /api/scan"
    participant Queue as "TaskQueue"
    participant API as "FastAPI"
    participant SSE as "/api/events"
    participant Worker as "Worker"
    participant Bus as "EventBus"

    User->>UI: 点击“扫描预览”
    UI->>Scan: dir + recursive
    Scan->>Queue: 读取配置与插件
    Scan-->>UI: items[]，含 cover_url、warnings
    UI->>UI: renderAssets(), selected = video_paths
    User->>UI: 点击“批量加入队列”
    UI->>API: POST /api/tasks/enqueue
    API->>Queue: enqueue(items)
    Queue->>Bus: publish("tasks_changed")
    Bus-->>SSE: 事件到达
    SSE-->>UI: tasks_changed
    UI->>API: GET /api/state
    API-->>UI: tasks 包含 pending 任务
    User->>UI: 点击“启动守护队列”
    UI->>API: POST /api/worker/start
    API->>Worker: run_forever
    Worker->>Bus: publish("task_progress")
    Bus-->>SSE: 事件
    SSE-->>UI: 更新进度条
    Worker->>Bus: publish("task_finished")
    Bus-->>SSE: 事件
    SSE-->>UI: 再次 scheduleLoadState()
```

**图表来源**
- [index.html:700-760](file://publisher/web/static/index.html#L700-L760)
- [index.html:940-990](file://publisher/web/static/index.html#L940-L990)
- [index.html:1020-1045](file://publisher/web/static/index.html#L1020-L1045)
- [app.py:560-640](file://publisher/web/app.py#L560-L640)
- [events.py:20-51](file://publisher/events.py#L20-L51)
- [worker.py:120-180](file://publisher/worker.py#L120-L180)

### 实时画面链路

实时画面是最复杂的链路与最容易黑屏的地方，其责任边界如下：

```mermaid
flowchart TD
    Front["index.html<br/>liveTaskId / liveSrcMode / liveQuality"] --> Sync["syncLiveStream()"]
    Sync --> HasStream{"是否有活动流任务？"}
    HasStream -->|是|MjpegUrl["/api/live/mjpg/{task_id}"]
    HasStream -->|否|ShotCheck{"存在截图路径？"}
    ShotCheck -->|是|MediaUrl["/api/media?path={截图}&t="]
    ShotCheck -->|否|Placeholder["显示无执行中实时画面"]
    MjpegUrl --> ImgTag["<img data-mode='stream'>"]
    MediaUrl --> ShotMode["<img data-mode='shot'>"]
    ImgTag --> OnError["onLiveMainImgError()<br/>回退为步骤截图或占位"]
    ShotMode --> Done(["渲染完成"])
    Placeholder --> Done
    OnError --> Done
```

**图表来源**
- [index.html:780-920](file://publisher/web/static/index.html#L780-L920)
- [app.py:461-505](file://publisher/web/app.py#L461-L505)
- [live_stream.py:20-110](file://publisher/web/live_stream.py#L20-L110)
- [live_stream.py:110-200](file://publisher/web/live_stream.py#L110-L200)

后端在 `LiveStreamHub` 中维护每个任务对应的 `_TaskStream`。只要至少有一个订阅者且任务仍在活跃窗口阶段，就会创建一个后台线程通过 `websockets.sync.client` 连接目标页面的 CDP，发送 `Page.enable` 与 `Page.startScreencast`，并对每个 `Page.screencastFrame` 回复 `ack`，随后按预设间隔编码为 PNG 或 JPEG，推入该任务专用的 `queue.Queue`。

`screencastFrameAck` 不可遗漏，因为浏览器在无 ack 时会持续累积未确认帧。这也是理解“为什么某个任务画面偶尔卡住”的关键。

**本节来源**
- [index.html:780-920](file://publisher/web/static/index.html#L780-L920)
- [live_stream.py:20-200](file://publisher/web/live_stream.py#L20-L200)
- [app.py:461-505](file://publisher/web/app.py#L461-L505)

### 资源加载路径与安全策略

#### 静态资源路径

虽然页面以 `FileResponse(STATIC_DIR / "index.html")` 返回主页，但脚本内的 `mediaUrl` 直接使用相对路径 `/api/media?...`。这意味着：

- 若站点部署根目录就是服务根路径，`<img src="/api/media...">` 与 JS `fetch('/api/state')` 都能正常解析。
- 若前端被放到二级子路径，需要保证反向代理将 `/api/*` 统一转发给 FastAPI。
- 未来若要引入额外静态文件，可通过 `app.mount("/static", StaticFiles(...))` 提供的同域路径访问。

#### 媒体访问白名单

不是任意磁盘路径都可以被 `/api/media` 访问。`WebState.is_media_allowed` 要求目标必须是文件，并且属于允许的根目录之一：

1. 默认的 `inbox_dir`。
2. 项目 `data` 目录。
3. 被扫描过的目录会被动态追加进 `allowed_roots`。
4. 队列记录中出现过的视频、封面、截图路径也会被放行。

此外，扫描接口会在构造封面预览 URL 时自动将这些覆盖路径注册进允许范围。

**本节来源**
- [index.html:630-660](file://publisher/web/static/index.html#L630-L660)
- [app.py:60-130](file://publisher/web/app.py#L60-L130)
- [app.py:520-600](file://publisher/web/app.py#L520-L600)
- [app.py:580-640](file://publisher/web/app.py#L580-L640)

### 跨域与同域部署建议

| 场景 | 表现 | 建议 |
|---|---|---|
| 本地开发 | 同源打开 `http://localhost:<端口>` | 通常无需配置，CORS 不是瓶颈 |
| Nginx 反向代理 | `/` 返回 HTML，`/api/*` 转发后端 | 注意把 `/api/live/mjpg/{task_id}` 也放入 proxy_pass |
| Docker 容器 | 外部访问 `localhost` 无法直连 | 宿主机通过容器映射端口访问，不要在前端写死 `127.0.0.1` |
| 跨源嵌入 | iframe 或其他域名嵌入 | 需显式开启后端 CORS 头，且注意 SSE 长连接可能被中间缓存切断 |

`/api/live/mjpg/{task_id}` 已在服务端设置：

- `Cache-Control: no-cache, no-store, must-revalidate`
- `Pragma: no-cache`
- `Connection: close`
- `X-Accel-Buffering: no`

这些头用于阻止中间代理或浏览器把 MJPEG 流当成普通响应缓存起来。若你在前置层加了 `proxy_cache` 或 CDN，务必排除该路径。

**本节来源**
- [app.py:480-505](file://publisher/web/app.py#L480-L505)
- [index.html:630-660](file://publisher/web/static/index.html#L630-L660)

### 自定义样式与布局修改建议

所有样式都在 `<style>` 内定义，便于快速调整。推荐按以下顺序修改：

1. **调色板**：修改 `:root` 中的 CSS 变量，如 `--bg`、`--panel`、`--accent`、`--green`、`--red`，可一键切换深色/浅色主题。
2. **三栏布局**：`.layout` 使用 `grid-template-columns: minmax(330px, 380px) minmax(380px, 1fr) minmax(340px, 460px)`。如需更宽任务区，可调大第二列的最小值。
3. **断点**：`@media (max-width: 1350px)` 切换为两栏，`820px` 切换为一栏；移动端适配由此控制。
4. **面板高度**：日志区使用固定 `height: 260px`，可按屏幕尺寸改为视口比例或让 `.col-right` 自适应。
5. **放大模式**：`.panel.live-maximized` 使用 `position: fixed; inset: 14px; z-index: 95;`，不会触发浏览器 F11 全屏，而是铺满可视区域四周留边。
6. **弹窗放大**：`.modal-mask.maximized` 配合 `width: 100%; height: 100%` 实现弹窗全屏预览。
7. **日志行数**：`appendLog` 上限 600 行，如需更长的前端可视记录请相应调大；后端 `EventBus` 历史记录默认为 500 条，也可根据日志量上调。

**本节来源**
- [index.html:4-170](file://publisher/web/static/index.html#L4-L170)
- [index.html:140-210](file://publisher/web/static/index.html#L140-L210)
- [index.html:990-1010](file://publisher/web/static/index.html#L990-L1010)
- [events.py:10-25](file://publisher/events.py#L10-L25)

## 依赖关系分析

Web 前端本身只依赖浏览器 API，真正的外部依赖集中在 FastAPI 及其协作者。

```mermaid
graph LR
    Index["index.html"] --> AppPy["app.py<br/>FastAPI"]
    Index --> LiveStream["live_stream.py"]
    Index --> Events["events.py"]
    AppPy --> Events
    AppPy --> WorkerPy["worker.py"]
    AppPy --> ScannerPy["scanner.py"]
    AppPy --> LiveStream
    LiveStream --> BrowserWS["WebSocket CDP 抓屏"]
    WorkerPy --> EventBus["bus.publish / bus.log"]
```

**图表来源**
- [index.html:630-720](file://publisher/web/static/index.html#L630-L720)
- [app.py:1-25](file://publisher/web/app.py#L1-L25)
- [app.py:401-560](file://publisher/web/app.py#L401-L560)
- [events.py:1-51](file://publisher/events.py#L1-L51)

### 前端对后端的间接依赖

| 依赖 | 前端如何感知 | 失效影响 |
|---|---|---|
| `/api/state` | 页面初始化与轮询 | 页面停留在“暂无任务”“Worker 未运行” |
| `/api/events` | `EventSource` | 进度、日志、状态不再实时更新 |
| `/api/live/mjpg/{task_id}` | `<img>` 的 `src` | 画面黑屏，回退到截图或占位 |
| `/api/media?path=` | 封面图与最后截图 | 封面与步骤截图无法预览 |
| `/api/scan` | 点击“扫描预览” | 素材区为空 |
| `/api/worker/start` | 点击启动按钮 | Worker 不运行，自然也不产生任务事件 |
| `/api/tasks/enqueue` | 批量入队 | 队列空，即使 Worker 在线也无任务执行 |

**本节来源**
- [index.html:630-700](file://publisher/web/static/index.html#L630-L700)
- [index.html:990-1050](file://publisher/web/static/index.html#L990-L1050)

## 性能注意事项

前端在多处做了轻量优化，但实时画面仍是主要的资源消耗点：

| 位置 | 优化点 |
|---|---|
| `scheduleLoadState()` | 350ms 防抖，避免事件风暴导致重复请求 |
| `loadState()` 成功回调后使用 `setInterval(15000)` | 非聚焦标签页也会每 15 秒同步一次，适合无人值守 |
| 任务进度更新使用 DOM 查询局部替换 | 不重建任务列表 |
| 日志区保留最多 600 行 | 抑制 DOM 节点无限增长 |
| 二维码、封面图加 `loading="lazy"` | 减少首屏大图带宽 |
| 实时画面质量选择 | `png` 最高清晰但体积最大，日常调试建议先用 `sd` |
| 画面标签关闭时由 `should_exit` 判断空闲超时 | 无观看者时可终止 CDP 捕获 |

MJPEG 由后端解码为字节再写入 HTTP 流，因此 CPU 开销随清晰度、帧率与同时观看的任务数量线性增长。多任务并发预览时应优先使用低画质，或在无观看者时关闭自动跟随。

[本节不提供源码细查，属于通用优化建议]

## 故障排查指南

### 问题一：刷新页面后任务列表为空

**最常见原因：** 数据库中确实没有任务。

本系统不会自动生成任务。你需要先：

1. 指定素材目录并点击“扫描预览”，确认 `assets` 非空。
2. 勾选目标任务与目标平台，点击“批量加入队列”。
3. 或使用扫描接口的去重参数，避免同名视频多次入队。
4. 也可直接调用 `/api/tasks/enqueue` 提交 JSON body。

若扫码发现仍为空，请在日志区观察是否有扫描或入队错误。日志中会包含后端抛出的异常信息。

**本节来源**
- [index.html:700-760](file://publisher/web/static/index.html#L700-L760)
- [index.html:940-990](file://publisher/web/static/index.html#L940-L990)
- [app.py:560-640](file://publisher/web/app.py#L560-L640)

### 问题二：有任务但始终不执行

**常见原因是 Worker 从未 start。**

检查点：

1. 顶部徽章是否为“Worker 已停止”。
2. 日志区是否有“后台 Worker 已停止”或“Worker 异常退出”。
3. `run_target` 在 finally 中总会发出 `worker_state.running = false`，因此“一直显示已停止”通常是预期退出结果。
4. `startWorker('once')` 处理完当前可用任务后立即结束；只有在 `daemon` 模式下才会持续轮询。
5. 若队列中只有 `pending` 任务但未被消费，检查 Worker 并发数和任务优先级；单次模式遇到无任务时会直接跳出循环。

**本节来源**
- [index.html:630-700](file://publisher/web/static/index.html#L630-L700)
- [app.py:110-160](file://publisher/web/app.py#L110-L160)
- [worker.py:130-180](file://publisher/worker.py#L130-L180)

### 问题三：实时画面黑屏

请按照以下顺序检查：

1. **是否存在运行中的任务**：黑屏可能是因为没有活动流。`syncLiveStream()` 只在找到活动任务时才设置 MJPEG 地址。
2. **是否正确切换了画面模式**：默认 `liveSrcMode` 可能取自 `localStorage`。若之前存过 `shot`，刷新后会回到截图模式。
3. **任务是否已有截图**：若无实时流，会回退到 `liveCurrentPath`；若也没有截图，将显示占位文本。
4. **CDP 抓屏是否成功**：`live_stream._TaskStream` 需要能请求 `http://127.0.0.1:{cdp_port}/json/list`，并在 pages 列表中找出调试地址。
5. **screencastFrameAck 是否正常**：若未回 ack，浏览器会积压帧。
6. **网络级缓存是否误命中**：确保 `/api/live/mjpg/**` 的 `Cache-Control`、`X-Accel-Buffering` 未被上游缓存改写。
7. **失败回退是否正确触发**：`onLiveMainImgError()` 会清除对应 `liveStreams` 条目，切回截图路径。

```mermaid
flowchart TD
    CheckStart(["画面显示黑屏"]) --> Mode{"是否处于实时视频流模式？"}
    Mode -->|否| CheckShot{"是否已设置步骤截图路径？"}
    Mode -->|是| StreamActive{"liveStreams 是否有该任务？"}
    CheckShot -->|否| Placeholder(["显示占位提示"])
    CheckShot -->|是| ShotUrl(["/api/media?path="])
    StreamActive -->|否| AutoFallback(["自动跟随查找 activity"])
    StreamActive -->|是|MjpegReady(["mjpg 地址生效"])
    AutoFallback --> CheckScreenshot{"是否有最近截图？"}
    CheckScreenshot -->|否| Placeholder
    CheckScreenshot -->|是| ShotUrl
    MjpegReady --> LoadTest{"<img> 加载成功？"}
    LoadTest -->|否| FailBack["onLiveMainImgError()<br/>清空任务流并回退"]
    LoadTest -->|是| Watch(["持续刷新画面"])
```

**图表来源**
- [index.html:780-920](file://publisher/web/static/index.html#L780-L920)
- [live_stream.py:60-160](file://publisher/web/live_stream.py#L60-L160)

### 问题四：SSE 连接反复断开

可能的原因包括：

1. 中间代理未透传长连接。
2. 上游设置了较短的请求超时。
3. 后端进程重启或 Worker 崩溃后未正确恢复 SSE。
4. 浏览器标签被最小化后，部分代理仍会保持 TCP 半开，此时 `onerror` 会将状态重置为“实时通道重连中...”。

前端已内置重连语义：`EventSource.onerror` 会把顶栏状态改为黄色提示，浏览器默认会自动指数退避重连。若连续失败，应查看浏览器 Network 面板的实际状态码和响应内容。

**本节来源**
- [index.html:990-1050](file://publisher/web/static/index.html#L990-L1050)

### 问题五：封面或截图报 403

`/api/media` 会对请求路径做白名单校验。失败时返回“该文件不在允许预览的目录范围内”。解决方案是：

1. 确保该文件位于 `inbox`、`data`，或已被扫描接口访问过。
2. 扫描封面预检时会动态把封面绝对路径加入允许列表。
3. 队列中存在的视频、封面及截图会被无条件放行。

**本节来源**
- [app.py:60-130](file://publisher/web/app.py#L60-L130)
- [app.py:520-600](file://publisher/web/app.py#L520-L600)

### 问题六：Worker 状态变更后前端未更新

正常情况下，后端通过 `bus.publish("worker_state", ...)` 推送变更；前端 `connectSSE` 中的 `else if (ev.type === 'worker_state')` 会调用 `scheduleLoadState()`，进而重新读取 Worker 配置与运行标志。

若未更新，优先确认：

- SSE 是否仍处于红色“重连中”。
- 后端线程是否真的发出了该事件。
- 浏览器的 Console 中是否出现 `JSON.parse` 失败；前端对此做了 try-catch 静默忽略，不会中断其他事件处理。

**本节来源**
- [index.html:990-1050](file://publisher/web/static/index.html#L990-L1050)
- [app.py:110-160](file://publisher/web/app.py#L110-L160)
- [events.py:20-51](file://publisher/events.py#L20-L51)

### 问题七：账号登录态长期显示未检测

后端提供了三种机制：

1. 点击“检测全部登录态”触发 `check_accounts_async`。
2. 启动服务后通过 `start_login_sync_loop` 定期异步检测。
3. 登录流程内部直接发布 `account_login`，前端 `renderAccounts` 会即时刷新。

若仍无变化，注意：Worker 正在使用该账号时会跳过本次检测，改为由 Worker 同步。提示语会说明剩余等待账号数量。

**本节来源**
- [index.html:680-740](file://publisher/web/static/index.html#L680-L740)
- [app.py:201-400](file://publisher/web/app.py#L201-L400)

## 结论

`index.html` 是一个轻量的原生单页前端：它以 CSS 变量驱动整体视觉，以三段网格布局组织素材、任务和实时画面，以 `EventSource` 承担实时数据，以 `/api/live/mjpg/{task_id}` 承担连续帧显示，并通过若干防抖与局部 DOM 更新尽量避免全量渲染。

它最重要的三条经验性规则是：

1. **没有任务就永远不会有进度**——必须先扫描并批量入队，或直接提交入队请求。
2. **没有运行的 Worker 就不会有 `task_progress` 与 `log`**——启动时必须选择 `daemon` 还是 `once`，并注意日志中显示的退出原因。
3. **黑屏多数时候是因为没有活动流**——优先确认任务运行状态、画面模式以及 `/api/live/mjpg/{task_id}` 是否能返回完整 multipart 响应。

在此基础上，可以通过修改 `:root` 变量、`grid-template-columns`、日志高度与放大模式类名快速定制界面风格；跨域部署时则重点核对 `/api/*` 与 MJPEG 路径的反向代理规则，并确保不会缓存 MJPEG 流。

[本节为总结性内容，不直接分析具体源码行]