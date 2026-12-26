# 数据模型（ScannedAsset / PublishTask 等）

<cite>
**本文档引用的文件**   
- [models.py](file://publisher/models.py)
- [scanner.py](file://publisher/scanner.py)
- [queue.py](file://publisher/queue.py)
- [worker.py](file://publisher/worker.py)
- [plugins.py](file://publisher/plugins.py)
- [cli.py](file://publisher/cli.py)
- [events.py](file://publisher/events.py)
- [config.py](file://publisher/config.py)
</cite>

## 目录
1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心数据类](#核心数据类)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能考量](#性能考量)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 引言

本文聚焦于发布工作流中承载"素材 → 任务 → 执行结果"三类关键数据的四个 `@dataclass`：`ScannedAsset`、`PublishTask`、`PublishResult` 与 `PublishOptions`。它们构成了从素材扫描、任务构建、队列持久化、浏览器执行到结果落库的完整数据契约。本文逐字段说明其在扫描阶段由谁填充、在 `build_task_for_platform()` 中如何被消费，以及最终如何通过事件总线与 SQLite 进行流转。

## 项目结构

与数据模型直接相关的代码分布在以下模块：

- 模型定义：[models.py](file://publisher/models.py)
- 素材扫描与任务构建：[scanner.py](file://publisher/scanner.py)
- 任务队列与 SQL 序列化：[queue.py](file://publisher/queue.py)
- Worker 执行与选项透传：[worker.py](file://publisher/worker.py)
- 插件接口与返回值契约：[plugins.py](file://publisher/plugins.py)
- CLI 入口与参数透传：[cli.py](file://publisher/cli.py)
- 进程内事件总线：[events.py](file://publisher/events.py)
- 配置加载（影响默认值）：[config.py](file://publisher/config.py)

```mermaid
graph TB
    subgraph "定义层"
        M["models.py<br/>PublishTask / PublishResult / PublishOptions"]
    end
    subgraph "扫描层"
        S["scanner.py<br/>ScannedAsset / build_task_for_platform"]
    end
    subgraph "队列层"
        Q["queue.py<br/>TaskQueue + row_to_task"]
    end
    subgraph "执行层"
        W["worker.py<br/>Worker + PublishOptions"]
        P["plugins.py<br/>PlatformPlugin.publish()"]
    end
    subgraph "接入层"
        C["cli.py<br/>命令行参数"]
        E["events.py<br/>EventBus"]
    end
    C --> S
    S --> Q
    Q --> W
    W --> P
    W --> E
    P --> E
    P --> Q
```

**图示来源**
- [models.py:9-48](file://publisher/models.py#L9-L48)
- [scanner.py:40-47](file://publisher/scanner.py#L40-L47)
- [queue.py:241-247](file://publisher/queue.py#L241-L247)
- [worker.py:158-174](file://publisher/worker.py#L158-L174)
- [plugins.py:89-98](file://publisher/plugins.py#L89-L98)

**章节来源**
- [models.py:1-48](file://publisher/models.py#L1-L48)
- [scanner.py:1-336](file://publisher/scanner.py#L1-L336)

## 核心数据类

本节集中给出四个 dataclass 的字段清单、默认值与职责边界。

### ScannedAsset

| 字段 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `video_path` | `Path` | 必填 | 视频文件的绝对路径 |
| `stem` | `str` | 必填 | 去掉后缀的文件名（如 `my_video.mp4` → `my_video`） |
| `cover_path` | `Path \| None` | `None` | 匹配到的封面文件路径 |
| `meta` | `dict[str, Any]` | `{}` | 合并后的元数据层（title/description/tags/platforms/额外字段） |
| `warnings` | `list[str]` | `[]` | 扫描过程中的警告（如未找到封面） |
| `meta_sources` | `list[str]` | `[]` | 生效的配置来源（相对目录名链） |
| `rel_dir` | `str` | `"."` | 相对于扫描根目录的相对目录串 |

填充时机：由 `scan_directory()` 在遍历每个视频文件时逐个实例化；其中 `meta` 通过 `_merge_layer()` 自底向上合并全局 `defaults`、每层 `common.yaml`/`公共配置.yaml`、通用封面候选、同名片段级 `.yaml/.yml/.json` 旁注文件，最后再由 stem 同名封面兜底。`rel_dir` 依据 `folder == directory` 决定为 `"."` 或 `relative_to(directory)`。

**章节来源**
- [scanner.py:40-47](file://publisher/scanner.py#L40-L47)
- [scanner.py:201-336](file://publisher/scanner.py#L201-L336)

### PublishTask

| 字段 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `platform` | `str` | 必填 | 平台标识（如 `douyin`、`bilibili`） |
| `video_path` | `str` | 必填 | 视频路径（字符串） |
| `title` | `str` | 必填 | 标题 |
| `account` | `str` | `""` | 账号名 |
| `cover_path` | `str \| None` | `None` | 封面路径 |
| `description` | `str` | `""` | 描述 |
| `tags` | `list[str]` | `default_factory=list` | 标签列表 |
| `extra` | `dict[str, Any]` | `default_factory=dict` | 平台覆盖项/额外参数 |
| `dry_run` | `bool` | `False` | 是否演练模式 |
| `id` | `int \| None` | `None` | 插入后由 DB 回填 |

清洗逻辑 `normalized_tags()`：逐条对标签执行 `str(t).strip().lstrip('#').strip()`，跳过空串且去重后返回。该设计用于兼容"首字符带 `#`"的手写标签写法（例如 `#旅行`），并在对接各平台 API 前统一规范。

**章节来源**
- [models.py:9-28](file://publisher/models.py#L9-L28)

### PublishResult

| 字段 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `success` | `bool` | 必填 | 发布是否成功 |
| `message` | `str` | `""` | 结果消息 |
| `url` | `str` | `""` | 发布结果链接 |
| `screenshot` | `str` | `""` | 截图路径 |
| `data` | `dict[str, Any]` | `default_factory=dict` | 插件附加数据 |

它既是插件 `publish(context, page, task, account_cfg, options) -> PublishResult` 的返回值契约，也是 worker 写入 SQLite 时的中间对象：`queue.mark_success(task_id, result.message, result.url, result.screenshot)` 负责将其序列化入库，而失败分支则通过 `queue.mark_failure(...)` 记录错误。

**章节来源**
- [models.py:30-36](file://publisher/models.py#L30-L36)
- [plugins.py:89-98](file://publisher/plugins.py#L89-L98)
- [worker.py:106-109](file://publisher/worker.py#L106-L109)

### PublishOptions

| 字段 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `headless` | `bool` | `False` | 无头浏览器模式 |
| `dry_run` | `bool` | `False` | 演练模式 |
| `hold_seconds` | `float` | `0.0` | dry-run 完成后保留窗口等待秒数（对应任务队列的 `next_run_at` / hold 语义） |
| `timeout_ms` | `int` | `180_000` | 页面超时毫秒 |
| `upload_timeout_ms` | `int` | `600_000` | 上传超时毫秒 |
| `screenshot_dir` | `Path` | `Path("data/screenshots")` | 截图目录 |
| `progress_cb` | `Any` | `None` | 回调签名 `(step: str, progress: int | None, screenshot_path: str | None) -> None` |

注意：`hold_seconds` 字段本身位于 `PublishOptions` 中，但当前 `Worker._execute` 构造 `PublishOptions` 时会传入 `self.hold_seconds`（来自 `Worker.__init__`，由 CLI 的 `--hold` 透传），因此它贯穿 CLI → `Worker` → `PublishOptions` → `plugin.publish`。事件总线通过 `bus.log` 与 `bus.publish("task_progress", ...)` 将进度推送给 Web 前端。

**章节来源**
- [models.py:38-48](file://publisher/models.py#L38-L48)
- [worker.py:42-55](file://publisher/worker.py#L42-L55)
- [worker.py:160-174](file://publisher/worker.py#L160-L174)
- [cli.py:244-247](file://publisher/cli.py#L244-L247)

## 架构总览

下图展示三类对象之间的完整流转关系：`ScannedAsset` → 经 `build_task_for_platform()` 转为 dict → 序列化为 SQLite 行 → `PublishTask` → 插件执行 → `PublishResult`。

```mermaid
sequenceDiagram
    participant CLI as "CLI (cli.py)"
    participant Scan as "Scanner (scanner.py)"
    participant Build as "build_task_for_platform()"
    participant Queue as "TaskQueue (queue.py)"
    participant Worker as "Worker (worker.py)"
    participant Plugin as "PlatformPlugin.publish()"
    participant DB as "SQLite"

    CLI->>Scan: scan_directory(inbox, cfg)
    Scan-->>CLI: list[ScannedAsset]
    CLI->>Build: build_task_for_platform(asset, platform, account, cfg)
    Build-->>CLI: dict{platform, video_path, cover_path, title, description, tags, extra}
    CLI->>Queue: enqueue(PublishTask(**dict))
    Queue->>DB: INSERT tasks(...)
    Note over Queue,DB: tags/extra 经 json.dumps 序列化
    CLI->>Worker: run_forever(hold_seconds=args.hold)
    Worker->>Queue: claim_next()
    Queue->>DB: SELECT * FROM tasks WHERE status='pending'
    DB-->>Worker: dict row
    Worker->>Worker: row_to_task(row) -> PublishTask
    Worker->>Plugin: publish(context, page, task, account_cfg, options)
    Plugin-->>Worker: PublishResult
    Worker->>Queue: mark_success(message, url, screenshot)
    Queue->>DB: UPDATE tasks SET status='success', ...
```

**图示来源**
- [scanner.py:300-336](file://publisher/scanner.py#L300-L336)
- [queue.py:86-118](file://publisher/queue.py#L86-L118)
- [queue.py:241-247](file://publisher/queue.py#L241-L247)
- [worker.py:158-174](file://publisher/worker.py#L158-L174)

## 详细组件分析

### 组件一：ScannedAsset 在扫描阶段的字段填充

`scan_directory()` 是唯一的产出者。其填充顺序如下：

```mermaid
flowchart TD
    Start(["扫描入口 scan_directory"]) --> FindVideos["收集视频文件<br/>VIDEO_EXTS 白名单排序"]
    FindVideos --> InitMeta["初始化 meta={} / warnings=[] / sources=[]"]
    InitMeta --> MergeGlobal["合并全局 defaults 并解析封面引用"]
    MergeGlobal --> DirChain["_dir_chain 自底向上遍历目录链"]
    DirChain --> AutoCover["_find_generic_covers 合并通用封面别名"]
    AutoCover --> CommonCfg["_common_for 读取 common 配置文件"]
    CommonCfg --> StemCover{"存在 stem 同名封面?"}
    StemCover -->|是| MergeStem["_merge_layer(meta, {cover: str})"]
    StemCover -->|否| Sidecar
    MergeStem --> Sidecar{"存在 .yaml/.yml/.json 旁注?"}
    Sidecar -->|是| MergeSidecar["_read_sidecar + _resolve_cover_refs + _merge_layer"]
    Sidecar -->|否| TitleTpl
    MergeSidecar --> TitleTpl["_apply_title_templates 展开 {dir}/{parent}/{stem}/{nn}/{n}"]
    TitleTpl --> PickCover{"按 cover > cover_169 > cover_43 > cover_34 挑选"}
    PickCover --> WarnNoCover{"未找到封面且平台也无专属封面?"}
    WarnNoCover -->|是| AddWarn["追加警告：未找到匹配封面"]
    WarnNoCover -->|否| FillTitle
    AddWarn --> FillTitle{"meta.title 是否为空?"}
    FillTitle -->|是| SetTitle["folder.name 或 video.stem 兜底"]
    FillTitle -->|否| RelDir
    SetTitle --> RelDir["rel_dir = '.' 或 relative_to(directory)"]
    RelDir --> Append(["append(ScannedAsset(...))"])
    Append --> End(["返回 assets"])
```

**图示来源**
- [scanner.py:201-336](file://publisher/scanner.py#L201-L336)

关键字段映射要点：
- `video_path`、`stem` 直接取自视频对象，不做二次处理。
- `cover_path` 仅当对应路径是真实文件时才设为 `Path`，否则回退到 `None`（并在 `warnings` 中提示）。
- `meta` 是所有层级配置的深拷贝合并结果（`_merge_layer` 对 `tags` 做去重追加、对嵌套 `dict` 递归合并、对封面键的空值执行移除）。
- `meta_sources` 仅在命中 `common.yaml` 或片段级旁注文件时追加相对路径。
- `rel_dir` 用字符串而非 `Path`，避免跨平台分隔符问题，便于后续输出与日志拼接。

**章节来源**
- [scanner.py:201-336](file://publisher/scanner.py#L201-L336)

### 组件二：ScannedAsset 到 PublishTask 的转换（build_task_for_platform）

`build_task_for_platform(asset, platform, account, cfg, dry_run=False, title_override=None)` 输出一个 `dict[str, Any]`，随后在 CLI 中被 `PublishTask(**built)` 反解为对象。转换规则如下表：

| 目标字段 | 取值来源 | 类型变换点 |
| --- | --- | --- |
| `platform` | 传入参数 `platform` | 直接透传 |
| `account` | 传入参数 `account` | 直接透传 |
| `video_path` | `str(asset.video_path)` | `Path → str` |
| `cover_path` | `asset.cover_path` 或 `plat_meta["cover"]` 或 `extra["cover_169/cover_43"]` 兜底 | `Path → str`，相对路径按 `video_path.parent` 解析为绝对路径 |
| `title` | `title_override → plat_meta["title"] → meta["title"] → asset.stem` | 依次短路取首个非空值 |
| `description` | `plat_meta.get("description", meta.get("description", ""))` | 缺省为空串 |
| `tags` | `defaults.tags` 为基础，再依次追加 `meta.tags` 与 `plat_meta.tags`（去重） | `list` 合并 |
| `extra` | `defaults` 除 `(title,description,tags)` 外的键 + `meta` 除 `known_top=("cover","platforms","enabled")` 及 `(title,description,tags)` 外的键 + `plat_meta` 除 `("enabled","title","description","tags","cover")` 外的键 | `dict` 三源合并 |
| `dry_run` | 传入参数 | 直接透传 |

其中 `extra` 还会对 `cover_43`、`cover_169`、`cover_34` 三个键执行绝对路径规范化：若值为绝对路径则 `resolve()`，否则以 `asset.video_path.parent` 为基准拼接后再 `resolve()`。这是本函数中最重要的"路径相对性消歧"环节。

提前短路：若 `plat_meta.get("enabled") is False`，返回 `{"skip": True}`，CLI 侧据此跳过该平台。

**章节来源**
- [scanner.py:318-336](file://publisher/scanner.py#L318-L336)
- [cli.py:197-220](file://publisher/cli.py#L197-L220)

### 组件三：PublishTask.normalized_tags() 清洗逻辑

`normalized_tags()` 的执行流程如下：

```mermaid
flowchart TD
    Start(["normalized_tags()"]) --> Loop{"遍历 self.tags"}
    Loop --> Clean["t = str(t).strip().lstrip('#').strip()"]
    Clean --> CheckEmpty{"t 是否为非空?"}
    CheckEmpty -->|否| Skip["跳过，不加入 cleaned"]
    CheckEmpty -->|是| CheckDup{"cleaned 中是否已存在?"}
    CheckDup -->|是| Skip
    CheckDup -->|否| Append["cleaned.append(t)"]
    Append --> Loop
    Skip --> Loop
    Loop -->|结束| Return(["return cleaned"])
```

**图示来源**
- [models.py:15-23](file://publisher/models.py#L15-L23)

典型输入输出对照：

| 输入 `tags` | 输出 `normalized_tags()` |
| --- | --- |
| `["旅行", "#摄影", "#旅行"]` | `["旅行", "摄影"]` |
| `["  # 日常  ", "vlog"]` | `["日常", "vlog"]` |
| `["#1","#2","#1"]` | `["1", "2"]` |
| `[]` | `[]` |

可见该函数同时完成"字符串转义 → 两端空白裁剪 → 移除首字符 `#` → 再次裁剪 → 稳定去重"五个动作，是平台标签格式的统一入口。

**章节来源**
- [models.py:15-23](file://publisher/models.py#L15-L23)

### 组件四：PublishTask ↔ SQLite 的序列化

`PublishTask` 被序列化为 SQLite 行时，由 `TaskQueue.enqueue()` 执行 `INSERT`，其中：

- `tags` 经 `json.dumps(tags, ensure_ascii=False)` 存入 `tags TEXT` 列；
- `extra` 经 `json.dumps(extra, ensure_ascii=False)` 存入 `extra TEXT` 列；
- `dry_run` 以 `1 if task.dry_run else 0` 存入 `dry_run INTEGER`；
- `cover_path` 若存在则 `str(Path(task.cover_path).resolve())`，否则 `None`；
- `video_path` 同样先 `resolve()`。

`id` 通过 `cur.lastrowid` 回填进 `task.id`（赋值发生在调用侧的 `tid = queue.enqueue(task, ...)` 之后，实际 `PublishTask.id` 需要重新赋回或由调用侧保存）。注意 `row_to_task(row)` 是读路径的反向映射，将 JSON 字符串通过 `json.loads` 还原为 `list[str]` 与 `dict[str, Any]`。

**章节来源**
- [queue.py:78-118](file://publisher/queue.py#L78-L118)
- [queue.py:241-247](file://publisher/queue.py#L241-L247)

### 组件五：PublishOptions 与 PublishResult 在 Worker 中的使用

`Worker` 构造时接收 `headless`、`dry_run_override`、`hold_seconds`、`workers` 等参数，并将其保存到实例属性。`_execute()` 中用这些属性组装 `PublishOptions`，并通过 `on_progress(step, progress, shot)` 闭包把回调注册到 `Progress` 上报通道：

- `on_progress` 首先调用 `queue.update_progress(task_id, step, progress)` 落库；
- 若携带截图路径，缓存到 `last_shot_holder["path"]`；
- 再通过 `bus.publish("task_progress", {...})` 推送到事件总线，供 Web 端实时订阅。

最终 `plugin.publish(context, page, task, account_cfg, options)` 的返回值 `PublishResult` 由 worker 消费：`message`、`url`、`screenshot` 被送入 `queue.mark_success(...)`，`result.data.get("dry_run")` 用于决定打印文案（`"DRY-RUN 完成"` 或 `"发布成功"`）。若插件未提供截图，worker 会尝试用最后一次进度截图，或自行调用 `page.screenshot()` 补拍。

**章节来源**
- [worker.py:42-55](file://publisher/worker.py#L42-L55)
- [worker.py:158-174](file://publisher/worker.py#L158-L174)
- [worker.py:186-196](file://publisher/worker.py#L186-L196)
- [worker.py:201-231](file://publisher/worker.py#L201-L231)

### 组件六：最小可用实例

以下为构造这些 dataclass 的最小示例（代码形式示意，字段命名完全遵循源码）：

- **ScannedAsset**：需提供 `video_path: Path` 与 `stem: str`，其余可选。
- **PublishTask**：需提供 `platform`、`video_path`、`title`；`account` 默认空串，`cover_path` 默认 `None`，`description` 默认空串，`tags` 默认空列表，`extra` 默认空字典，`dry_run` 默认 `False`，`id` 默认 `None`。
- **PublishResult**：仅 `success` 为必填，其余默认空值。
- **PublishOptions**：全部字段均有默认值；`progress_cb` 需满足 `(step: str, progress: int | None, screenshot_path: str | None) -> None`。

此外，`PublishTask.normalized_tags()` 的典型输入输出已在上一小节表格中列出。

**章节来源**
- [models.py:9-48](file://publisher/models.py#L9-L48)

## 依赖关系分析

四个 dataclass 之间的依赖关系及外部耦合如下：

```mermaid
graph LR
    SA["ScannedAsset<br/>(scanner.py)"]
    PT["PublishTask<br/>(models.py)"]
    PR["PublishResult<br/>(models.py)"]
    PO["PublishOptions<br/>(models.py)"]
    SQ["TaskQueue.row_to_task<br/>(queue.py)"]
    PP["PlatformPlugin.publish<br/>(plugins.py)"]
    WK["Worker._execute<br/>(worker.py)"]

    SA -->|"build_task_for_platform()"| PT
    SQ -->|"construct"| PT
    PT -->|"used by"| WK
    PP -->|"returns"| PR
    PO -->|"passed to"| PP
    WK -->|"consumes"| PR
    WK -->|"creates"| PO
```

**图示来源**
- [scanner.py:318-336](file://publisher/scanner.py#L318-L336)
- [queue.py:241-247](file://publisher/queue.py#L241-L247)
- [plugins.py:89-98](file://publisher/plugins.py#L89-L98)
- [worker.py:158-174](file://publisher/worker.py#L158-L174)

类型变换点汇总：

| 环节 | 变换 | 位置 |
| --- | --- | --- |
| ScannedAsset → dict | `str(asset.video_path)`，`str(cover)` | `build_task_for_platform()` |
| dict → PublishTask | `PublishTask(**built)`（kwargs 反解） | `cli.py` 的 `_enqueue_built` |
| PublishTask → SQLite | `json.dumps(tags/extra)`、`1 if dry_run else 0` | `TaskQueue.enqueue()` |
| SQLite → PublishTask | `json.loads(row["tags"/"extra"])`、`bool(row["dry_run"])` | `row_to_task()` |
| PublishTask × PublishOptions → 插件 | 原样透传 | `plugin.publish()` 签名 |
| PublishResult → SQLite | `mark_success(message, url, screenshot)` 字段映射 | `Worker._safe_execute()` |

**章节来源**
- [queue.py:78-118](file://publisher/queue.py#L78-L118)
- [queue.py:241-247](file://publisher/queue.py#L241-L247)
- [cli.py:197-220](file://publisher/cli.py#L197-L220)

## 性能考量

- **`normalized_tags()`** 时间复杂度为 O(n·k)，其中 n 为标签条数、k 为当前清洗后的去重集合长度；由于标签数量通常很小（个位数至几十条），开销可忽略。
- **`_merge_layer()`** 采用就地修改 `base` 的方式，并对 `tags` 单独做 O(m) 的去重追加；对嵌套 `dict` 递归合并。整体为线性于元数据大小。
- **队列序列化**：`tags` 与 `extra` 每次 `enqueue` 都做 `json.dumps`，属于 IO-bound 操作，但每条记录只一次，且入库后不再重复序列化。
- **`hold_seconds`** 是 UI 友好型设计：dry-run 后保持浏览器窗口停留，便于人工核对结果，不影响正式发布的吞吐。

## 故障排查指南

| 现象 | 可能原因 | 定位要点 |
| --- | --- | --- |
| 扫描后出现"未找到匹配封面（将依赖平台自动截帧）" | `meta["cover"]` 及各 `cover_*` 均不是有效文件，且 `platforms.*.cover` 也无效 | 检查 `warnings` 列表与 `meta_sources` |
| 某平台被静默跳过 | `plat_meta["enabled"]` 被置为 `False` | `build_task_for_platform()` 返回 `{"skip": True}` |
| 标签前缀 `#` 未被去除 | 未在 `normalized_tags()` 上消费标签 | 确认下游使用了 `task.normalized_tags()` |
| 队列中 `dry_run` 与预期不符 | `--real` 覆盖了 `--dry-run`，或 `dry_run_override` 被设置 | `Worker` 在 `_execute` 中覆写 `task.dry_run` |
| 进度/截图未回显 | `progress_cb` 未触发或截图为空 | `Worker.on_progress` 负责写库与发事件 |
| 插件抛异常导致任务重试 | 非 `NonRetryableError` 走 `mark_failure(retryable=True)` | 日志落入 `data/logs/task_<id>_*.log` |

**章节来源**
- [worker.py:100-126](file://publisher/worker.py#L100-L126)
- [scanner.py:300-316](file://publisher/scanner.py#L300-L316)
- [queue.py:141-170](file://publisher/queue.py#L141-L170)

## 结论

`ScannedAsset`、`PublishTask`、`PublishResult` 与 `PublishOptions` 分别承担了素材扫描、任务描述、执行结果与运行期配置四类职责。它们通过 `build_task_for_platform()` 的字段映射、`TaskQueue.enqueue()/row_to_task()` 的 JSON 序列化桥接、以及 `Worker` 的 `PublishOptions` 透传串联成一条清晰的数据管线。理解这三个环节的字段契约与类型变换点（尤其是 `Path → str`、`dict → JSON text`、`JSON text → dict/list`），即可准确追踪任意一份素材从目录扫描到发布落库的完整生命周期。