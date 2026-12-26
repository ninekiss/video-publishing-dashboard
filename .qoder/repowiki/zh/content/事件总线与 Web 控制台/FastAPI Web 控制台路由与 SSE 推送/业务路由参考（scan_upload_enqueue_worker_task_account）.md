# 业务路由参考（scan/upload/enqueue/worker/task/account）

<cite>
**本文档引用的文件**
- [publisher/web/app.py](file://publisher/web/app.py)
- [publisher/models.py](file://publisher/models.py)
- [publisher/queue.py](file://publisher/queue.py)
- [publisher/scanner.py](file://publisher/scanner.py)
- [publisher/plugins.py](file://publisher/plugins.py)
- [publisher/worker.py](file://publisher/worker.py)
- [publisher/events.py](file://publisher/events.py)
- [publisher/web/live_stream.py](file://publisher/web/live_stream.py)
</cite>

## 目录

1. [接口总览](#接口总览)
2. [GET /](#get-)
3. [GET /api/state](#get-apistate)
4. [GET /api/scan](#get-apiscan)
5. [POST /api/upload](#post-apiupload)
6. [POST /api/enqueue](#post-apienqueue)
7. [POST /api/worker/start](#post-apiworkerstart)
8. [POST /api/worker/stop](#post-apiworkerstop)
9. [POST /api/tasks/retry 与 POST /api/tasks/cancel](#post-apitasksretry-与-post-apitaskscancel)
10. [POST /api/accounts/{account_name}/login 与 POST /api/accounts/check](#post-apiaccountsaccount_namelogin-与-post-apiaccountscheck)
11. [GET /api/media](#get-apimedia)
12. [错误码汇总](#错误码汇总)
13. [响应字段中文释义](#响应字段中文释义)
14. [前端对接建议](#前端对接建议)

---

## 接口总览

该服务以 FastAPI 应用为核心，由 `WebState` 持有全局状态：配置文件、平台插件、任务队列、截图目录、允许预览的白名单根路径、Worker 后台线程、账号登录状态以及直播流中心。所有业务路由都挂载在同一个 `create_app()` 返回的 FastAPI 实例上，并通过 `lifespan` 启动账号登录态同步循环与直播 hub。

```mermaid
graph TB
    Client["浏览器或调用方"]
    Router["FastAPI 路由层<br/>/ 与 /api/*"]
    State["WebState 全局状态"]
    Queue["TaskQueue 任务队列<br/>SQLite tasks 表"]
    Scanner["scanner.scan_directory<br/>扫描视频与元数据"]
    Plugin["PlatformPlugin<br/>validate/build_task_for_platform"]
    Worker["Worker 后台执行线程"]
    LiveHub["LiveStreamHub 直播中心"]

    Client --> Router
    Router --> State
    State --> Queue
    State --> Scanner
    State --> Plugin
    State --> Worker
    State --> LiveHub
```

**图示来源**
- [publisher/web/app.py:25-190](file://publisher/web/app.py#L25-L190)
- [publisher/web/app.py:330-747](file://publisher/web/app.py#L330-L747)

**本节来源**
- [publisher/web/app.py:25-190](file://publisher/web/app.py#L25-L190)
- [publisher/web/app.py:330-420](file://publisher/web/app.py#L330-L420)

---

## GET /

| 项目 | 说明 |
| --- | --- |
| 请求方法 | `GET` |
| URL | `/` |
| 认证 | 无 |
| 请求体 | 无 |

返回静态前端页面；底层使用 `FileResponse(STATIC_DIR / "index.html")` 输出位于 `publisher/web/static/index.html` 的文件。

**curl 示例**

```bash
curl -sS http://127.0.0.1:8000/ | head -n 20
```

**Section sources**
- [publisher/web/app.py:372-374](file://publisher/web/app.py#L372-L374)

---

## GET /api/state

| 项目 | 说明 |
| --- | --- |
| 请求方法 | `GET` |
| URL | `/api/state?limit=80` |
| 查询参数 | `limit : int = 80`，用于限制 `tasks` 数组长度 |
| 认证 | 无 |
| 成功响应 | 200 JSON |

### 请求参数

| 名称 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `limit` | `int` | `80` | 最多返回最近 `limit` 个任务 |

### 响应体

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `counts` | `dict[str,int]` | 来自 `queue.counts()`，按键为队列状态、值为各状态的任务数量 |
| `tasks` | `list[dict]` | 来自 `queue.list(limit)`，每个条目对应数据库一行任务记录 |
| `worker` | `dict` | 来自 `state.worker_status()`，含 `running` 与 `opts` |
| `accounts` | `list[dict]` | 配置中的每个账号一行，字段见下表 |
| `plugins` | `list[dict]` | 每项含 `name`、`display_name` |
| `inbox_dir` | `str` | 解析后的 inbox 绝对路径 |
| `scan_recursive` | `bool` | 取自 `cfg["scan_recursive"]`，默认为 `True` |
| `default_platforms` | `list[str]` | 从 `cfg["accounts"]` 去重并按字母排序的平台名列表 |
| `live_streams` | `list[dict]` | 来自 `state.live_hub.status()` |

`accounts` 每条记录的字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `name` | `str` | 账号名，即 `cfg["accounts"]` 的键 |
| `platform` | `str\|None` | 账号对应平台的标识 |
| `logged_in` | `bool\|None` | 最近一次检测结果是否为“已登录” |
| `logging_in` | `bool` | 是否正在执行扫码登录 |
| `checking` | `bool` | 是否处于登录态检测流程中 |
| `checked_at` | `float\|None` | 最近一次检测的时间戳 |

**curl 示例**

```bash
curl -sS http://127.0.0.1:8000/api/state?limit=50
```

**Section sources**
- [publisher/web/app.py:376-409](file://publisher/web/app.py#L376-L409)
- [publisher/web/app.py:201-260](file://publisher/web/app.py#L201-L260)
- [publisher/web/app.py:120-127](file://publisher/web/app.py#L120-L127)
- [publisher/queue.py:185-196](file://publisher/queue.py#L185-L196)

---

## GET /api/scan

| 项目 | 说明 |
| --- | --- |
| 请求方法 | `GET` |
| URL | `/api/scan?dir=&recursive=` |
| 查询参数 | `dir : str \| None`、`recursive : bool \| None` |
| 失败响应 | 400，`detail` 为扫描过程抛出的异常信息 |
| 成功响应 | 200 JSON |

### 参数行为

- 若未传 `dir`，返回目录解析后的 `state.default_inbox`。
- 非绝对路径时通过 `resolve_from_base` 拼接基础目录。
- `recursive` 为空时使用 `cfg["scan_recursive"]`，否则直接使用传入布尔值。
- 扫描成功后，把 `folder.resolve()` 加入 `state.allowed_roots`，使扫描结果可直接作为媒体预览地址。

### 响应体结构

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `dir` | `str` | 当前实际扫描目录的绝对路径 |
| `items` | `list[dict]` | 每个扫描到的视频资源一项 |

`items[]` 字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `video_path` | `str` | 视频文件的绝对路径 |
| `video_name` | `str` | 视频文件名 |
| `display_name` | `str` | 相对路径加视频名的可读名称 |
| `rel_dir` | `str` | 相对于扫描根目录的子目录名 |
| `meta_sources` | `list[str]` | 生效的侧车配置来源 |
| `stem` | `str` | 不含后缀的基础名 |
| `cover_path` | `str\|None` | 自动选中的封面绝对路径 |
| `cover_name` | `str\|None` | 封面文件名 |
| `title` | `str` | 优先取 `meta.title`，回退到 `stem` |
| `description` | `str` | 优先取 `meta.description`，默认空串 |
| `tags` | `list[str]` | 来自 `meta.tags` 或空列表 |
| `meta` | `dict` | 合并后的原始元数据 |
| `warnings` | `list[str]` | 覆盖文件缺失等警告项 |
| `video_url` | `str` | 指向 `/api/media?path=<URL编码路径>` |
| `cover_url` | `str` | 封面 URL；封面不存在时为空串 |

### cover_previews 构造逻辑

`cover_previews` 是一个数组，每项形如 `{ label, path, name, url }`，用于在前端展示可用的封面缩略图。

1. 内部 `_add_cover(label, p)` 先把 `p` 转换为 `Path(p).resolve()`；目标不是文件则直接忽略。
2. 用 `(label, 绝对路径)` 做 `seen_pairs` 去重，避免重复封面。
3. 每次有效封面被采纳时，都加入 `state.allowed_roots`，并生成以 `/api/media?path=` 开头、经 `_url_quote` 处理的预览地址。
4. 数组初始追加 `"默认封面"`。
5. 对 `sorted(state.plugins.keys())` 中每一个已发现平台，调用 `build_task_for_platform(..., dry_run=True)`：
   - 捕获异常的平台会被跳过；
   - 返回值带 `skip=True` 的也会跳过。
6. 读取 `extra.cover_43`、`extra.cover_169`、`extra.cover_34` 和 `cover_path`：
   - 抖音特判：如果存在 4:3 或 3:4 覆盖，先追加 `douyin · 4:3`，再追加 `douyin · 3:4`，两者均以 `c43 or c_main`、`c34 or c_main` 计算；否则只有主封面时追加 `douyin 封面`。
   - 其他平台：若有 `cover_43`，追加 `{plat} · 16:9`（以 `c169 or c_main` 为准）和 `{plat} · 4:3`；否则只有主封面时追加 `{plat} 封面`，并且当 16:9 路径解析后不同于主封面时再追加一个 `{plat} · 16:9`。
7. 最终封装成 `{ video_path, video_name, display_name, rel_dir, meta_sources, stem, cover_path, cover_name, cover_previews, title, description, tags, meta, warnings, video_url, cover_url }` 返回。

```mermaid
flowchart TD
    Start(["进入 scan_dir"])
    Scan["scan_directory(folder, recursive)"]
    ScanOK{"扫描成功?"}
    AddRoot["allowed_roots 加入 folder.resolve()"]
    ForItem["遍历 ScannedAsset"]
    InitCover["初始化 cover_previews 与 seen_pairs"]
    Default["添加 '默认封面'"]
    LoopPlugins["按字母序遍历已发现平台"]
    TryBuild["调用 build_task_for_platform(dry_run=True)"]
    SkipCheck{"return.get('skip')?"}
    CoverType{"平台是 douyin 吗?"}
    Douyin["追加 'douyin · 4:3'<br/>追加 'douyin · 3:4'<br/>或 'douyin 封面'"]
    Other["追加 '{plat} · 16:9'<br/>追加 '{plat} · 4:3'<br/>或 '{plat} 封面'"]
    Encode["用 _url_quote 编码媒体 URL"]
    BuildItem["组装 items[]"]
    Return({{"dir", items}})

    Start --> Scan
    Scan -->|异常| Error["raise HTTPException(400)"]
    Scan -->|成功| AddRoot
    AddRoot --> ForItem
    ForItem --> InitCover
    InitCover --> Default
    Default --> LoopPlugins
    LoopPlugins --> TryBuild
    TryBuild -->|异常| SkipCheck
    TryBuild -->|正常| SkipCheck
    SkipCheck -->|"是"| NextPlugin["处理下一个平台"]
    SkipCheck -->|"否"| CoverType
    CoverType -->|"是"| Douyin
    CoverType -->|"否"| Other
    Douyin --> Encode
    Other --> Encode
    Encode --> BuildItem
    BuildItem --> Return
```

**图示来源**
- [publisher/web/app.py:520-605](file://publisher/web/app.py#L520-L605)
- [publisher/web/app.py:740-747](file://publisher/web/app.py#L740-L747)
- [publisher/scanner.py:30-42](file://publisher/scanner.py#L30-L42)

**curl 示例**

```bash
curl -sS "http://127.0.0.1:8000/api/scan?recursive=true"
```

**Section sources**
- [publisher/web/app.py:520-605](file://publisher/web/app.py#L520-L605)
- [publisher/web/app.py:740-747](file://publisher/web/app.py#L740-L747)
- [publisher/scanner.py:30-42](file://publisher/scanner.py#L30-L42)

---

## POST /api/upload

| 项目 | 说明 |
| --- | --- |
| 请求方法 | `POST` |
| URL | `/api/upload` |
| Content-Type | `multipart/form-data` |
| 表单字段 | `filename`：上传文件名称（同时作为保存文件名） |
| 请求体 | 二进制正文 |
| 成功响应 | 200 JSON `{ saved, name }` |
| 失败响应 | 400 JSON，`detail` 包含不支持的文件类型 |

### 处理规则

- 仅校验 `safe_name = Path(filename).name` 的后缀。
- 支持的扩展名正则：`.\.(mp4\|mov\|m4v\|mkv\|avi\|flv\|webm\|ts\|jpg\|jpeg\|png\|webp\|yaml\|yml\|json)$`。
- 保存到 `state.default_inbox.resolve()`。
- 同名文件自动改为 `{原文件名}_{序号}{后缀}`，从序号 `1` 开始递增，直到不冲突。
- 使用 `async for chunk in request.stream()` 逐块写入磁盘。
- 上传完成后通过 `bus.log` 记录 `素材已上传到 inbox: <文件名>`。
- 返回 `saved`（绝对路径字符串）与 `name`（仅文件名）。

**curl 示例**

```bash
curl -i \
  --form filename="sample_5s.mp4" \
  --data-binary @inbox/sample_5s.mp4 \
  http://127.0.0.1:8000/api/upload
```

**Section sources**
- [publisher/web/app.py:607-624](file://publisher/web/app.py#L607-L624)

---

## POST /api/enqueue

| 项目 | 说明 |
| --- | --- |
| 请求方法 | `POST` |
| URL | `/api/enqueue` |
| Content-Type | `application/json` |
| 成功响应 | 200 JSON `{ created, skipped, rejected }` |

### 请求体模型

#### EnqueueRequest

| 字段 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `items` | `list[EnqueueItem]` | 必填 | 待入队资源清单 |
| `force` | `bool` | `False` | 为 `True` 时跳过去重判断 |

#### EnqueueItem

| 字段 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `video_path` | `str` | 必填 | 视频绝对路径 |
| `cover_path` | `str \| None` | `None` | 主封面路径 |
| `title` | `str` | 必填 | 视频标题 |
| `description` | `str` | `""` | 描述 |
| `tags` | `list[str]` | `[]` | 通用标签 |
| `extra` | `dict` | `{}` | 附加元数据 |
| `platforms` | `list[str]` | `[]` | 显式指定平台；为空时回退为 `cfg["accounts"]` 中全部平台名 |
| `dry_run` | `bool` | `False` | 是否为试运行 |
| `platform_overrides` | `dict[str, dict]` | `{}` | 按平台独立覆盖字段 |

### 逐项构建逻辑

1. 读取配置中的 `max_attempts`。
2. 针对 `req.items` 逐项处理。
3. 若 `platforms` 为空，则取 `sorted(cfg["accounts"].values()[].get("platform"))`。
4. 组合 `meta = { title, description, tags, **extra }`。
5. 构造 `ScannedAsset(video_path, stem, cover_path, meta)`。
6. 对每个平台：
   - 从 `platform_overrides[platform]` 取出覆盖；
   - 用 `resolve_account_for_platform(state.cfg, platform, target_acc)` 解析账号，失败加入 `rejected`；
   - 调用 `build_task_for_platform(asset, platform, acc_name, cfg, dry_run, title_override)`；
   - `built["skip"]` 为真则跳过该平台；
   - `plat_ov["tags"]` 存在且非空时，将元素追加到 `built["tags"]` 末尾并去重；
   - 对除 `title`、`tags`、`account` 外的 key，写入 `built["extra"]`；其中 `cover_43`、`cover_169`、`cover_34` 如果是绝对路径则直接 resolve，否则拼接 `video_path.parent` 后再 resolve；
   - 若 `plat_ov["cover"]` 存在，同样进行绝对/相对路径 resolve 后赋给 `built["cover_path"]`；
   - 用 `PublishTask(**built)` 构建对象；
   - 调用 `plugin.validate(task)`，问题列表非空则加入 `rejected`；
   - 未传 `force` 时调用 `queue.has_active(platform, account, video_path)`，命中则加入 `skipped`；
   - 最后 `state.queue.enqueue(task, max_attempts)`，ID 加入 `created`。
7. 写入日志：新增数量、去重跳过数量、校验拒绝数量。

### 响应字段

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `created` | `list[int]` | 本次成功创建的任务 ID |
| `skipped` | `list[str]` | 因已存在于队列或已成功发布而跳过的说明 |
| `rejected` | `list[str]` | 因平台未知或参数校验失败而拒绝的说明 |

**curl 示例**

```bash
curl -i -X POST http://127.0.0.1:8000/api/enqueue \
  -H "Content-Type: application/json" \
  -d '{
    "items": [
      {
        "video_path": "/workspace/inbox/sample_5s.mp4",
        "title": "样例短视频",
        "tags": ["测试"],
        "platforms": ["bilibili"],
        "platform_overrides": {
          "bilibili": {
            "tags": ["前端工作流"]
          }
        }
      }
    ]
  }'
```

**Section sources**
- [publisher/web/app.py:440-453](file://publisher/web/app.py#L440-L453)
- [publisher/web/app.py:626-692](file://publisher/web/app.py#L626-L692)
- [publisher/scanner.py:30-42](file://publisher/scanner.py#L30-L42)
- [publisher/queue.py:87-104](file://publisher/queue.py#L87-L104)

---

## POST /api/worker/start

| 项目 | 说明 |
| --- | --- |
| 请求方法 | `POST` |
| URL | `/api/worker/start` |
| Content-Type | `application/json` |
| 成功响应 | 200 JSON `{ ok: true, worker: ... }` |
| 非法 mode | 400 JSON，`detail` 为 `"mode 必须是 daemon 或 once"` |
| 已在运行 | 409 JSON，`detail` 为 `"Worker 已在运行中"` |

### 请求体模型

#### WorkerStartRequest

| 字段 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `mode` | `str` | `"daemon"` | 必须为 `daemon` 或 `once` |
| `workers` | `int \| None` | `None` | 并发任务数，为空不覆盖 |
| `headless` | `bool \| None` | `None` | 为空时保留原值 |
| `browser_mode` | `str \| None` | `None` | 经过 `normalize_browser_mode` 归一化 |
| `dry_run_override` | `bool \| None` | `None` | 显式为 `None` 时也参与覆盖 |
| `hold_seconds` | `float \| None` | `None` | 结束后保持窗口时长 |

启动流程会合并 `state.worker_opts` 与请求中的非空字段，再把合并后的选项传给 `state.start_worker(opts)`：

- 守护模式下 Worker 线程持续运行，周期轮询队列；
- `once` 模式只处理一轮；
- 线程名前固定为 `web-worker`，`daemon=True`。

**curl 示例**

```bash
curl -i -X POST http://127.0.0.1:8000/api/worker/start \
  -H "Content-Type: application/json" \
  -d '{"mode":"once","workers":1,"headless":true}'
```

**Section sources**
- [publisher/web/app.py:432-440](file://publisher/web/app.py#L432-L440)
- [publisher/web/app.py:694-703](file://publisher/web/app.py#L694-L703)
- [publisher/web/app.py:129-189](file://publisher/web/app.py#L129-L189)

---

## POST /api/worker/stop

| 项目 | 说明 |
| --- | --- |
| 请求方法 | `POST` |
| URL | `/api/worker/stop` |
| 成功响应 | 200 JSON `{ ok: bool, worker: ... }` |

停止操作会尝试调用 `state.stop_worker()`；若没有存活 Worker，`ok` 为 `false`。随后总是返回最新 `state.worker_status()`。

**curl 示例**

```bash
curl -i -X POST http://127.0.0.1:8000/api/worker/stop
```

**Section sources**
- [publisher/web/app.py:705-707](file://publisher/web/app.py#L705-L707)
- [publisher/web/app.py:180-188](file://publisher/web/app.py#L180-L188)

---

## POST /api/tasks/retry 与 POST /api/tasks/cancel

### POST /api/tasks/retry

| 项目 | 说明 |
| --- | --- |
| 请求方法 | `POST` |
| URL | `/api/tasks/retry` |
| Content-Type | `application/json` |
| 响应 | 200 JSON `{ ok: true, count: int }` |

#### IdsRequest

| 字段 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `ids` | `list[int]` | `[]` | 指定重试的任务 ID |
| `all_failed` | `bool` | `False` | 为 `True` 时对所有失败任务重试 |

请求进入 `state.queue.retry(ids=req.ids or None, all_failed=req.all_failed)`，并通过 `bus.log` 输出重新入队数量。

### POST /api/tasks/cancel

| 项目 | 说明 |
| --- | --- |
| 请求方法 | `POST` |
| URL | `/api/tasks/cancel` |
| Content-Type | `application/json` |
| 响应 | 200 JSON `{ ok: true, count: int }` |

请求进入 `state.queue.cancel(req.ids)`，仅取消 `pending` 任务。

**curl 示例**

```bash
curl -i -X POST http://127.0.0.1:8000/api/tasks/retry \
  -H "Content-Type: application/json" \
  -d '{"all_failed":true}'

curl -i -X POST http://127.0.0.1:8000/api/tasks/cancel \
  -H "Content-Type: application/json" \
  -d '{"ids":[101,102]}'
```

**Section sources**
- [publisher/web/app.py:442-449](file://publisher/web/app.py#L442-L449)
- [publisher/web/app.py:709-718](file://publisher/web/app.py#L709-L718)

---

## POST /api/accounts/{account_name}/login 与 POST /api/accounts/check

### POST /api/accounts/{account_name}/login

| 项目 | 说明 |
| --- | --- |
| 请求方法 | `POST` |
| URL | `/api/accounts/{account_name}/login?timeout=` |
| 路径参数 | `account_name` |
| 查询参数 | `timeout : int = 300`，扫码窗口最长等待秒数 |
| 成功响应 | 200 JSON `{ ok: true, message: "登录窗口已启动..." }` |
| 失败响应 | 400 JSON，`detail` 给出原因 |

失败 detail 可能包括：

| 场景 | detail 含义 |
| --- | --- |
| 账号不在配置中 | 配置中不存在该账号 |
| 账号被 Worker 占用 | 已有运行中任务在使用该账号的浏览器档案 |
| 已存在登录流程 | 账号已在登录流程中 |
| 正在进行检测 | 账号正在检测登录态 |
| 缺少平台插件 | 账号配置的 platform 找不到对应插件 |

登录后会异步在独立线程中打开浏览器档案、调用 `plugin.login(context, page, timeout)`，并通过事件总线广播账号状态。

### POST /api/accounts/check

| 项目 | 说明 |
| --- | --- |
| 请求方法 | `POST` |
| URL | `/api/accounts/check` |
| 成功响应 | 200 JSON `{ ok: bool, message: str }` |

调用 `state.check_accounts_async(manual=True)`：

- 收集尚未处于登录或检测流程、且未被 Worker 占用的账号；
- 依次使用无头上下文调用 `plugin.is_logged_in(context, page)`；
- 成功时更新 `account_logged_in[name]` 与 `account_login_checked_at[name]`；
- 状态变化时发布 `account_login` 事件。

**curl 示例**

```bash
curl -i -X POST "http://127.0.0.1:8000/api/accounts/%E5%AF%B9%E8%B4%A6%E6%98%AF%E8%B0%8B/login?timeout=300"

curl -i -X POST http://127.0.0.1:8000/api/accounts/check
```

**Section sources**
- [publisher/web/app.py:201-260](file://publisher/web/app.py#L201-L260)
- [publisher/web/app.py:262-329](file://publisher/web/app.py#L262-L329)
- [publisher/web/app.py:720-729](file://publisher/web/app.py#L720-L729)
- [publisher/plugins.py:44-92](file://publisher/plugins.py#L44-L92)

---

## GET /api/media

| 项目 | 说明 |
| --- | --- |
| 请求方法 | `GET` |
| URL | `/api/media?path=&Range=` |
| 查询参数 | `path : str` |
| 请求头 | `Range: bytes=start-end` |
| 成功响应 | 200 或 206 |
| 范围不合法 | 416 |
| 文件不在白名单 | 403 |

### 安全校验

先调用 `state.is_media_allowed(target)`；它要求：

1. `target.resolve()` 可解析且为文件；
2. 属于 `state.allowed_roots` 中任意一个根的相对路径；
3. 或者出现在最近 500 条任务记录的 `video_path`、`cover_path`、`screenshot`，或 `extra.cover_169`、`extra.cover_43`、`extra.cover_34` 中。

### Range 分片逻辑

| 情况 | 行为 |
| --- | --- |
| 缺少 `Range` | 返回 `200`，`Content-Length` 为完整大小 |
| `bytes=` 后为空或无法解析 | 回退到完整文件 |
| 格式为 `,end` | `start` 取末尾 N 字节 |
| `start >= size` 或 `start > end` | 返回 `416`，`Content-Range: bytes */size` |
| 合法范围 | 返回 `206`，带 `Content-Range` 与 `Content-Length` |

MIME 选择顺序：

1. 先用内置 `MIME_OVERRIDES` 按小写后缀查找；
2. 再交给 `mimetypes.guess_type(str(path))`；
3. 仍为空时使用 `application/octet-stream`。

文件读取采用 64KB 分块迭代，返回 `StreamingResponse` 以支持大文件按需推送。

**curl 示例**

```bash
curl -i http://127.0.0.1:8000/api/media?path=/workspace/data/screenshots/task_1.png

curl -i \
  -H "Range: bytes=0-4095" \
  http://127.0.0.1:8000/api/media?path=/workspace/inbox/sample_5s.mp4

curl -i \
  -H "Range: bytes=-2097152" \
  http://127.0.0.1:8000/api/media?path=/workspace/inbox/sample_5s.mp4
```

**Section sources**
- [publisher/web/app.py:472-519](file://publisher/web/app.py#L472-L519)
- [publisher/web/app.py:35-63](file://publisher/web/app.py#L35-L63)
- [publisher/web/app.py:84-118](file://publisher/web/app.py#L84-L118)

---

## 错误码汇总

| 状态码 | 触发位置 | 语义 |
| --- | --- | --- |
| 200 | `/api/state`、`/api/enqueue`、`/api/worker/start`、`/api/worker/stop`、`/api/tasks/retry`、`/api/tasks/cancel`、`/api/accounts/{account_name}/login`、`/api/accounts/check` | 请求成功 |
| 200 | `/api/media` | 未使用 `Range` 时返回完整文件 |
| 206 | `/api/media` | 使用了合法的 `Range` 并返回指定字节区间 |
| 400 | `/api/upload` | 文件名后缀不在允许列表中 |
| 400 | `/api/worker/start` | `mode` 不为 `daemon` 或 `once` |
| 400 | `/api/scan` | `scan_directory` 抛出异常 |
| 400 | `/api/accounts/{account_name}/login` | 账号不存在、被 Worker 占用、正在登录/检测或缺少插件 |
| 403 | `/api/media` | 文件不在允许预览的目录范围内 |
| 409 | `/api/worker/start` | Worker 线程已处于存活状态 |
| 416 | `/api/media` | `Range` 起始超出文件大小，或 `start > end` |

**Section sources**
- [publisher/web/app.py:520-605](file://publisher/web/app.py#L520-L605)
- [publisher/web/app.py:607-692](file://publisher/web/app.py#L607-L692)
- [publisher/web/app.py:694-729](file://publisher/web/app.py#L694-L729)

---

## 响应字段中文释义

| 英文字段 | 中文含义 |
| --- | --- |
| `video_path` | 视频所在绝对路径 |
| `video_name` | 视频文件自身名字 |
| `display_name` | 便于人类阅读的视频显示名 |
| `rel_dir` | 相对于扫描根目录的子目录路径 |
| `meta_sources` | 本轮生效的侧车配置来源路径 |
| `stem` | 不含扩展名的视频基础名 |
| `cover_path` | 主封面绝对路径 |
| `cover_name` | 封面文件名 |
| `cover_previews` | 可用于预览的多张封面列表 |
| `label` | 封面显示标签 |
| `path` | 封面绝对路径 |
| `name` | 封面文件名 |
| `url` | 媒体接口预览地址 |
| `title` | 标题 |
| `description` | 描述文本 |
| `tags` | 标签列表 |
| `meta` | 合并后的原始元数据字典 |
| `warnings` | 扫描阶段发现的异常情况 |
| `video_url` | 视频媒体预览地址 |
| `cover_url` | 封面媒体预览地址 |
| `counts` | 各任务状态的数量映射 |
| `tasks` | 最近一批任务记录 |
| `worker` | Worker 运行状态与生效选项 |
| `running` | Worker 线程是否存活 |
| `opts` | 上次合并后的 Worker 选项 |
| `accounts` | 账号登录态快照 |
| `logged_in` | 最近是否判定为已登录 |
| `logging_in` | 是否正在扫码登录 |
| `checking` | 是否在后台检测登录态 |
| `checked_at` | 最近一次检测时间戳 |
| `plugins` | 当前可用平台插件 |
| `name` | 插件短名 |
| `display_name` | 面向用户的插件展示名 |
| `inbox_dir` | 收件箱目录绝对路径 |
| `scan_recursive` | 是否默认递归扫描 |
| `default_platforms` | 配置中声明的全部平台 |
| `live_streams` | 当前直播流信息 |
| `saved` | 上传文件保存后的绝对路径 |
| `name` | 上传文件保存后的文件名 |
| `created` | 新创建的任务 ID 列表 |
| `skipped` | 因重复被跳过的说明列表 |
| `rejected` | 因校验拒绝的说明列表 |
| `ok` | 接口是否成功 |
| `message` | 人类可读消息 |
| `count` | 受影响的批量操作数量 |

**Section sources**
- [publisher/web/app.py:376-409](file://publisher/web/app.py#L376-L409)
- [publisher/web/app.py:520-692](file://publisher/web/app.py#L520-L692)

---

## 前端对接建议

1. **首页与静态资源**：`/` 返回 `index.html`，同目录下 `/static` 已挂载静态文件服务，前端应直接使用这两个入口。

2. **轮询状态**：建议使用 `GET /api/state` 定期刷新；如需增量订阅，可使用 SSE 接口 `/api/events`，首次收到 `hello`，后续得到队列变更、Worker 状态、账号登录与任务进度事件。

3. **扫描封面预览**：
   - 扫描接口返回 `cover_previews[].url`，前端应直接渲染该 URL；
   - 图片 URL 通过 `_url_quote` 处理，不应再次手工编码；
   - 由于扫描成功会自动把目录加入 `allowed_roots`，预览接口通常无需额外授权。

4. **分片播放**：播放器应在需要时发送 `Range: bytes=`，服务端返回 206。若播放器支持尾部分片，可将 Range 写成 `-N` 形式请求末尾 N 字节。

5. **上传防覆盖**：`/api/upload` 会自行处理同名文件编号，后端返回 `saved`，前端不需要自行维护命名策略。

6. **入队去重**：如果不希望重复发布相同视频，请勿传 `force=true`；否则会在队列、运行中和已成功状态下跳过该项。

7. **多平台批量**：可以在单个 `items[]` 里列举不同视频，同时为每个平台设置 `platform_overrides`；平台级 `cover_43/cover_169/cover_34` 会自动相对于视频父目录解析。

8. **Worker 控制**：
   - 启动前先读取 `/api/state` 的 `worker.running`；
   - `daemon` 表示长期运行，`once` 表示跑完自动停；
   - 停止后会返回最新的 `worker_status`，前端据此切换按钮状态。

9. **账号登录状态同步**：扫码登录只返回“窗口已启动”，真正的成功、失败与状态变化通过账号登录状态同步循环与事件总线刷新到 UI，不要认为 200 就代表扫码完成。

10. **错误弹窗**：统一处理 400、403、409、416 等状态码，并以 JSON 的 `detail` 字段展示给用户；206 不应被当作错误。

**Section sources**
- [publisher/web/app.py:372-410](file://publisher/web/app.py#L372-L410)
- [publisher/web/app.py:731-739](file://publisher/web/app.py#L731-L739)
- [publisher/web/app.py:520-624](file://publisher/web/app.py#L520-L624)