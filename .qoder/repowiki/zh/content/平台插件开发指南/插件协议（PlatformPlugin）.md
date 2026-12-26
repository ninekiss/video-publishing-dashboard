# 插件协议（PlatformPlugin）

<cite>
**本文引用的文件**   
- [plugins.py](file://publisher/plugins.py)
- [models.py](file://publisher/models.py)
- [worker.py](file://publisher/worker.py)
- [config.py](file://publisher/config.py)
- [_template.py](file://custom_plugins/_template.py)
- [plugin.py](file://plugins/bilibili/plugin.py)
- [plugin.py](file://plugins/douyin/plugin.py)
- [_common.py](file://plugins/_common.py)
- [config.yaml](file://config.yaml)
</cite>

## 目录

1. [引言](#引言)
2. [平台插件的定位与职责边界](#平台插件的定位与职责边界)
3. [`PlatformPlugin` 属性字段详解](#platformplugin-属性字段详解)
4. [抽象方法与默认实现](#抽象方法与默认实现)
5. [发布模板方法 `publish`](#发布模板方法-publish)
6. [最小可运行示例](#最小可运行示例)
7. [结果值如何被 worker 消费](#结果值如何被-worker-消费)
8. [依赖关系与加载流程](#依赖关系与加载流程)
9. [常见问题排查](#常见问题排查)
10. [结论](#结论)

## 引言

`PlatformPlugin` 是本平台插件体系的抽象基类。它把「如何上传」这一具体平台的逻辑，从任务调度、浏览器上下文管理、登录态判定、截图回调和错误重试等横切关注点中抽离出来：上传调度层只需要知道 `validate`、`is_logged_in`、`login` 与 `publish` 四个契约，而不需要了解 B 站与抖音的按钮选择器差异。这样新增一个平台时，只需提供一个遵循协议的子类，并注册到发现机制中即可。

**章节来源**
- [plugins.py:20-66](file://publisher/plugins.py#L20-L66)
- [_template.py:1-50](file://custom_plugins/_template.py#L1-L50)

## 平台插件的定位与职责边界

平台插件负责以下职责：

- 声明自身元信息：`name`、`display_name`、`home_url`、`login_url`、`upload_url`、`required_login_cookies`。
- 校验任务数据：在真正驱动浏览器前，通过 `validate` 返回问题列表，避免无效请求进入浏览器线程。
- 描述登录要求：通过 `required_login_cookies` 声明该平台 Cookie 判定条件，默认由 `is_logged_in` 依据这些名称检查当前会话是否有效。
- 提供登录等待入口：默认的 `login` 方法打开登录页面、检测窗口关闭状态并循环轮询登录成功。
- 执行真正发布：`publish` 是唯一需要按平台实现的最终业务方法。

上传调度的非平台职责包括：读取 `config.yaml` 中的账号配置、分配账户级锁、创建 Playwright 浏览器上下文、构造 `PublishOptions`、调用 `validate`、解析账户、启动持久化 Context、注入进度回调以及捕获异常并写入重试队列。这些均由 `Worker._execute` 完成，插件无需处理。

```mermaid
flowchart LR
    Worker["worker.py<br/>Worker 与任务执行"] --> Validator["validate<br/>参数校验"]
    Worker --> LoginCheck["is_logged_in / login<br/>登录态与扫码等待"]
    Worker --> Publisher["publish<br/>平台发布实现"]
    Publisher --> Result["PublishResult<br/>success / message / url / data"]
    Result --> Worker
    Validator -->|"返回问题则抛出 NonRetryableError"| Worker
```

**图表来源**
- [worker.py:120-200](file://publisher/worker.py#L120-L200)
- [plugins.py:20-66](file://publisher/plugins.py#L20-L66)

**章节来源**
- [worker.py:120-200](file://publisher/worker.py#L120-L200)
- [plugins.py:20-66](file://publisher/plugins.py#L20-L66)

## `PlatformPlugin` 属性字段详解

| 属性 | 类型 | 含义 | 典型取值或用途 |
| --- | --- | --- | --- |
| `name` | `str` | 插件唯一键，决定它在插件表中的身份；也是入队任务的 `platform` 字段值 | `"bilibili"`、`"douyin"` |
| `display_name` | `str` | 控制台与用户界面显示的友好名称 | `"哔哩哔哩（创作中心）"` |
| `home_url` | `str` | 平台主页地址，常用于定位、初始化调试页面或打印提示信息 | `"https://member.bilibili.com/"` |
| `login_url` | `str` | 默认登录页地址；未实现自定义 `login` 时会被 `login` 使用 | `"https://passport.bilibili.com/login"` |
| `upload_url` | `str` | 默认上传/投稿入口；可作为登录兜底目标页面 | `"https://member.bilibili.com/platform/upload/video/frame"` |
| `required_login_cookies` | `tuple[str, ...]` | Cookie 名称元组；默认 `is_logged_in` 会检查这些名称在当前会话中是否存在且非空 | `("SESSDATA",)` |

所有属性都有默认值，其中 `name`、`display_name`、`home_url`、`login_url`、`upload_url` 为空字符串，`required_login_cookies` 为空元组。子类应至少覆盖 `name`，否则 `_plugin_from_module` 的候选筛选无法稳定命中该子类实例，也可能导致后续插件被意外跳过或同名冲突。

`name` 与 `config.yaml` 中 `accounts` 分组的关系如下：`config.yaml` 的每个账号条目必须通过 `platform` 指向某个插件 `name`；Worker 根据该行记录的 `platform` 查找对应插件。若两者不一致，`resolve_account_for_platform` 会在运行期抛出账号归属错误。

```mermaid
flowchart TD
    YAML["config.yaml 中的 accounts 分组"] --> Resolve["resolve_account_for_platform<br/>platform 字段映射"]
    Resolve --> TaskRow["任务行中的 platform"]
    TaskRow --> Lookup["按 name 查询插件字典"]
    Lookup --> Plugin["PlatformPlugin 实例"]
```

**图表来源**
- [plugins.py:20-66](file://publisher/plugins.py#L20-L66)
- [config.py:18-47](file://publisher/config.py#L18-L47)
- [worker.py:155-176](file://publisher/worker.py#L155-L176)

**章节来源**
- [plugins.py:20-66](file://publisher/plugins.py#L20-L66)
- [config.py:18-47](file://publisher/config.py#L18-L47)
- [plugin.py:70-80](file://plugins/bilibili/plugin.py#L70-L80)
- [plugin.py:110-118](file://plugins/douyin/plugin.py#L110-L118)

## 抽象方法与默认实现

### `validate(task) -> list[str]`

这是抽象方法，必须由子类实现。它接收 `PublishTask`，返回字符串列表：

- 空列表表示任务已通过校验。
- 非空列表会在 `worker._execute` 中被组合成单个错误消息，并以不可重试方式失败。

B 站的实现会检查标题是否为空、是否超过平台上限，以及封面后缀是否属于允许的图片格式；抖音的实现会检查标题是否为空。模板插件则演示了只判空的最小写法。

```mermaid
flowchart TD
    Start(["validate(task)"]) --> Empty{"task.title 为空？"}
    Empty -->|是| AddError["加入校验问题"]
    Empty -->|否| PlatformCheck["按平台规则继续检查"]
    PlatformCheck --> CoverCheck["检查封面后缀、长度或其他平台限制"]
    CoverCheck --> ReturnList["返回字符串列表"]
    AddError --> ReturnList
    ReturnList --> End(["结束"])
```

**图表来源**
- [plugins.py:26-30](file://publisher/plugins.py#L26-L30)
- [plugin.py:73-84](file://plugins/bilibili/plugin.py#L73-L84)
- [plugin.py:140-143](file://plugins/douyin/plugin.py#L140-L143)
- [_template.py:30-36](file://custom_plugins/_template.py#L30-L36)

**章节来源**
- [plugins.py:26-30](file://publisher/plugins.py#L26-L30)
- [plugin.py:73-84](file://plugins/bilibili/plugin.py#L73-L84)
- [plugin.py:140-143](file://plugins/douyin/plugin.py#L140-L143)
- [_template.py:30-36](file://custom_plugins/_template.py#L30-L36)

### `is_logged_in(context, page)`

这是带默认实现的实例方法，用于基于 Cookie 判定当前登录态：

- 默认实现从 `BrowserContext` 取出全部 Cookie。
- 先收集所有带 `value` 的 Cookie 名称。
- 再判断 `required_login_cookies` 中的每一个名称是否都在集合内。
- 任一必需 Cookie 缺失，即判定为未登录。

B 站覆写了该方法，直接指定 Cookie 来源域名列表后检查 `SESSDATA`，从而更精确地匹配自己的会话 Cookie。

```mermaid
flowchart TD
    Call(["is_logged_in(context, page)"]) --> Cookies["读取 context.cookies()"]
    Cookies --> Names["提取有 value 的 Cookie 名称"]
    Names --> Compare{"required_login_cookies<br/>全部存在？"}
    Compare -->|是| True["返回 True"]
    Compare -->|否| False["返回 False"]
```

**图表来源**
- [plugins.py:32-37](file://publisher/plugins.py#L32-L37)
- [plugin.py:86-89](file://plugins/bilibili/plugin.py#L86-L89)

**章节来源**
- [plugins.py:32-37](file://publisher/plugins.py#L32-L37)
- [plugin.py:86-89](file://plugins/bilibili/plugin.py#L86-L89)

### `login(context, page, timeout_seconds)`

这是默认登录等待循环实现，适用于扫码、短信、图形验证码等需人工交互的场景：

1. 确定目标页面：优先取 `login_url`，否则回退到 `upload_url`，最后回退到 `home_url`。
2. 导航到目标页面，并在日志中提示用户扫码或登录的最长等待时间。
3. 进入超时轮询循环：
   - 每次尝试前先检查 `page.is_closed()`；若用户手动关闭窗口，立即打印提示并返回 `False`。
   - 接着调用 `is_logged_in(context, page)`，登录后返回 `True`。
   - 捕获异常以避免单次检测失败中断整个登录循环。
   - 休眠固定秒数后继续下一轮。
4. 超过 `timeout_seconds` 后打印超时提示并返回 `False`。

注意：`login` 默认不修改 `context` 中的 Cookie，也不自行填充表单。平台可以按需覆写该方法以实现自动填写用户名密码、模拟扫码响应或直接注入所需 Cookie。

```mermaid
flowchart TD
    Entry(["login(context, page, timeout_seconds)"]) --> Navigate["打开 login_url / upload_url / home_url"]
    Navigate --> Loop["进入超时轮询"]
    Loop --> Closed{"page.is_closed()？"}
    Closed -->|是| UserClose["提示窗口已关闭，返回 False"]
    Closed -->|否| Logged{"is_logged_in()？"}
    Logged -->|是| Success["提示登录成功，返回 True"]
    Logged -->|否| Sleep["睡眠后继续等待"]
    Sleep --> Loop
    Loop --> Timeout{"超出 timeout_seconds？"}
    Timeout -->|是| TimeoutMsg["打印超时提示，返回 False"]
    Timeout -->|否| Loop
```

**图表来源**
- [plugins.py:39-62](file://publisher/plugins.py#L39-L62)

**章节来源**
- [plugins.py:39-62](file://publisher/plugins.py#L39-L62)

### 方法契约总览

| 方法 | 抽象与否 | 返回值 | 默认行为 |
| --- | --- | --- | --- |
| `validate(task)` | 抽象 | `list[str]` | 强制子类实现；空列表代表校验通过 |
| `is_logged_in(context, page)` | 默认 | `bool` | 依据 `required_login_cookies` 检查当前 Cookie |
| `login(context, page, timeout_seconds)` | 默认 | `bool` | 打开登录页，检测窗口关闭并轮询登录态 |
| `publish(context, page, task, account_cfg, options)` | 抽象 | `PublishResult` | 强制子类实现 |

```mermaid
classDiagram
    class PlatformPlugin {
        +string name
        +string display_name
        +string home_url
        +string login_url
        +string upload_url
        +tuple required_login_cookies
        +validate(task) list
        +is_logged_in(context, page) bool
        +login(context, page, timeout_seconds) bool
        +publish(context, page, task, account_cfg, options) PublishResult
    }

    class BilibiliPlugin {
        +validate(task) list
        +is_logged_in(context, page) bool
        +publish(context, page, task, account_cfg, options) PublishResult
    }

    class DouyinPlugin {
        +validate(task) list
        +publish(context, page, task, account_cfg, options) PublishResult
    }

    class TemplatePlugin {
        +validate(task) list
        +publish(context, page, task, account_cfg, options) PublishResult
    }

    BilibiliPlugin ..|> PlatformPlugin
    DouyinPlugin ..|> PlatformPlugin
    TemplatePlugin ..|> PlatformPlugin
```

**图表来源**
- [plugins.py:20-66](file://publisher/plugins.py#L20-L66)
- [plugin.py:70-89](file://plugins/bilibili/plugin.py#L70-L89)
- [plugin.py:110-143](file://plugins/douyin/plugin.py#L110-L143)
- [_template.py:20-48](file://custom_plugins/_template.py#L20-L48)

**章节来源**
- [plugins.py:20-66](file://publisher/plugins.py#L20-L66)

## 发布模板方法 `publish`

`publish` 的核心职责是：使用传入的浏览器上下文与页面，将任务发布到具体平台，并返回统一的 `PublishResult`。

#### 参数含义

| 参数 | 类型 | 说明 |
| --- | --- | --- |
| `context` | `BrowserContext` | 由 worker 创建的持久化浏览器档案上下文，包含登录 Cookie 与 Profile |
| `page` | `Page` | 当前要操作的页面；若已有页面则复用，否则需要由插件自行导航 |
| `task` | `PublishTask` | 来自队列任务的数据，如视频路径、封面、标题、标签等 |
| `account_cfg` | `dict[str, Any]` | `config.yaml` 中 `accounts` 分组里对应账号的配置；通常用于读取平台级额外设置 |
| `options` | `PublishOptions` | 运行选项，含 `dry_run`、`headless`、`screenshot_dir`、`progress_cb`、超时与暂停控制 |

`account_cfg` 并非仅包含 `platform`。当账号通过 `defaults.platforms.<平台名>` 或更高优先级配置合并时，插件可直接访问该平台的平台级默认值。例如 B 站可读取原创/转载标记，抖音可读取自主声明，而 `extra` 则由上层任务扩展数据承载。

#### `dry_run` 语义

`options.dry_run` 为 `True` 时，插件不得点击最终发布按钮，而应在点击前返回干跑结果：

- `success=True`
- `message` 表明未实际发布，例如提示本次为 dry-run
- `url=page.url`
- `data={"dry_run": True}`

这是 worker 区分“真正成功”和“模拟成功”的关键分支。

#### `PublishResult` 返回值字段

| 字段 | 类型 | 默认值 | 用途 |
| --- | --- | --- | --- |
| `success` | `bool` | 无，必须显式赋值 | 向外部暴露这次发布意图的结果 |
| `message` | `str` | `""` | 展示给用户的摘要信息，例如成功文案或失败原因 |
| `url` | `str` | `""` | 发布完成后作品页链接 |
| `screenshot` | `str` | `""` | 可选结果截图路径 |
| `data` | `dict[str, Any]` | `{}` | 供上游区分的业务标志；`dry_run` 就放在这里 |

**章节来源**
- [plugins.py:46-65](file://publisher/plugins.py#L46-L65)
- [models.py:26-36](file://publisher/models.py#L26-L36)
- [_template.py:38-47](file://custom_plugins/_template.py#L38-L47)

## 最小可运行示例

外部平台插件的标准结构位于 `custom_plugins/_template.py`：

1. 继承 `publisher.plugins.PlatformPlugin`。
2. 设置唯一的 `name`，使其与 `config.yaml` 中的 `accounts` 分组 `platform` 一致。
3. 设置 `display_name`、`home_url`、`login_url`、`upload_url`。
4. 设置 `required_login_cookies`，使 `is_logged_in` 能正确判定登录态。
5. 实现 `validate(task)`；任务不满足时返回列表，满足时返回空列表。
6. 实现 `publish(...)`：
   - 在 `options.dry_run` 为 `True` 时返回带 `data={"dry_run": True}` 的成功结果，且不点击最终发布按钮；
   - 正常发布完成后，返回 `success=True` 的 `PublishResult`。
7. 在模块末尾以 `PLUGIN = MyPlatformPlugin()` 暴露实例，或在类名上保持可发现约定。
8. 在 `config.yaml` 的 `plugin_dirs` 中加入 `custom_plugins`，并把 `accounts` 中添加对应 `platform` 的账号。
9. 先执行登录，再通过命令行或 Web 触发上传任务。

模板中的 `validate` 演示了最小校验形式；`publish` 演示了导航到 `upload_url`、注入视频、处理 `dry_run` 分支和返回 `PublishResult` 的基本流程。完整路径参考：

- [自定义插件模板](file://custom_plugins/_template.py)
- [B 站插件基础字段与 validate](file://plugins/bilibili/plugin.py#L70-L84)
- [抖音插件基础字段](file://plugins/douyin/plugin.py#L110-L118)

**章节来源**
- [_template.py:1-50](file://custom_plugins/_template.py#L1-L50)
- [plugin.py:70-89](file://plugins/bilibili/plugin.py#L70-L89)
- [plugin.py:110-118](file://plugins/douyin/plugin.py#L110-L118)

## 结果值如何被 worker 消费

`PublishResult` 由 `worker._safe_execute` 统一消费，关键逻辑如下：

- 成功分支调用 `queue.mark_success`，传入 `result.message`、`result.url` 与 `result.screenshot`。
- 如果 `result.data.get("dry_run")` 为真，则把最终日志标签改为 `DRY-RUN 完成`，否则输出 `发布成功`。
- 失败分支捕获 `NonRetryableError` 时标记为不可重试；其他异常则记录堆栈、写出本地日志文件并按 `retry_delay_seconds` 决定是否重新入队。
- 无论成功失败，最终都会发布 `task_finished` 事件通知调度侧。

因此，插件只要返回正确的 `PublishResult`，就能同时影响：

- 队列的状态标记；
- 控制台与事件的最终状态文案；
- Dry-run 的业务分支；
- Web 实时预览中的截图与进度。

```mermaid
sequenceDiagram
    participant Worker as "Worker._execute"
    participant Plugin as "PlatformPlugin.publish"
    participant Queue as "TaskQueue"
    participant Bus as "事件总线"

    Worker->>Worker: "读取 config.yaml 中的账号配置"
    Worker->>Plugin: "validate(task)"
    Plugin-->>Worker: "校验问题列表"
    Worker->>Worker: "构造 PublishOptions 与 BrowserContext"
    Worker->>Plugin: "publish(context, page, task, account_cfg, options)"
    Plugin-->>Worker: "PublishResult"
    Worker->>Queue: "mark_success(message, url, screenshot)"
    Worker->>Bus: "发布 task_finished"
```

**图表来源**
- [worker.py:120-200](file://publisher/worker.py#L120-L200)
- [models.py:26-36](file://publisher/models.py#L26-L36)

**章节来源**
- [worker.py:120-200](file://publisher/worker.py#L120-L200)
- [models.py:26-36](file://publisher/models.py#L26-L36)

## 依赖关系与加载流程

插件加载分为三种来源：内置 `plugins` 包下的子包、`custom_plugins` 等外部目录下的 Python 文件，以及 pip entry point。`discover_plugins` 会把所有发现的插件放入 `name -> instance` 字典，因此 `name` 唯一性是保证多插件共存的前提。

```mermaid
flowchart TD
    Discover["discover_plugins"] --> Builtin["扫描内置 plugins 子包"]
    Discover --> External["扫描 external plugin_dirs"]
    Discover --> EntryPoint["扫描 pip entry_point"]
    Builtin --> BuildMap["构建 name -> PlatformPlugin 字典"]
    External --> BuildMap
    EntryPoint --> BuildMap
    BuildMap --> WorkerUse["worker 按 platform 查找插件"]
```

**图表来源**
- [plugins.py:68-154](file://publisher/plugins.py#L68-L154)
- [worker.py:155-176](file://publisher/worker.py#L155-L176)

**章节来源**
- [plugins.py:68-154](file://publisher/plugins.py#L68-L154)

## 常见问题排查

| 问题 | 现象 | 可能原因 | 处理方法 |
| --- | --- | --- | --- |
| 未覆盖抽象方法 | 导入或发现插件时报 `NotImplementedError` | 子类未实现 `validate` 或 `publish` | 在插件中补充两个抽象方法的实现，即使暂时只返回空列表和成功结果 |
| `name` 重复 | 后续同名插件被跳过或被上一个实例覆盖 | 两个插件使用了相同 `name` | 修改为与 `config.yaml` 中账号 `platform` 对应的唯一键 |
| `required_login_cookies` 写错 | `is_logged_in` 始终返回 `False`，登录循环一直等待直到超时 | Cookie 名称与平台实际会话 Cookie 不一致 | 对照平台真实 Cookie，修正为精确的名称元组；必要时覆写 `is_logged_in` |
| `login` 窗口被关闭 | 登录后立即返回 `False` | 用户在扫码窗口关闭了浏览器标签页 | 检查 `page.is_closed()` 分支；重新执行一次扫码登录 |
| `login` 超时 | 长时间提示等待登录但仍失败 | 二维码失效、网络波动、窗口被最小化但未被识别 | 增大 `timeout_seconds`，确认平台页面仍可渲染，或使用 `home_url`、`login_url` 辅助定位 |
| `dry_run` 未提前返回 | 实际完成了提交或发布操作 | 插件没有在 `options.dry_run` 时立即返回 `PublishResult` | 在点击最终发布按钮前判断并返回 `data={"dry_run": True}` |
| `publish` 抛异常 | 任务失败并写入日志文件，按 `retry_delay_seconds` 重试 | 网络、选择器失效或页面结构变化 | 查看 `data/logs` 中的任务日志；优先修复选择器，并在 `validate` 中尽早拦截无效输入 |
| `config.yaml` 的账号找不到 | 运行时报账号不存在或平台归属错误 | `accounts` 缺少对应分组，或 `platform` 与插件 `name` 不一致 | 确保账号分组中的 `platform` 等于插件 `name` |
| 未通过 `validate` | 直接报 `参数校验未通过` | 标题、封面或标签不符合平台要求 | 让 `validate` 返回准确的中文提示，再调整任务或上传源 |

**章节来源**
- [plugins.py:26-62](file://publisher/plugins.py#L26-L62)
- [plugins.py:68-154](file://publisher/plugins.py#L68-L154)
- [worker.py:120-200](file://publisher/worker.py#L120-L200)
- [config.py:18-107](file://publisher/config.py#L18-L107)
- [_template.py:20-48](file://custom_plugins/_template.py#L20-L48)

## 结论

`PlatformPlugin` 用一组明确的属性与四个方法，把平台上传所需的差异收敛到最低范围：

- 元数据由 `name`、`display_name`、`home_url`、`login_url`、`upload_url`、`required_login_cookies` 集中声明。
- `validate` 让无效任务在浏览器之外就被拒绝。
- `is_logged_in` 和 `login` 提供基于 Cookie 的默认登录态判定与扫码等待流程，平台可按需覆写。
- `publish` 作为唯一的发布模板方法，接受 `context`、`page`、`task`、`account_cfg` 与 `options`，并通过 `PublishResult` 把成功、消息、URL 与 dry-run 标志交给 worker 统一收尾。

这样，新增平台时只需编写一个遵循该协议的插件文件，并确保 `name`、`required_login_cookies` 和账号配置保持一致，即可接入现有的任务调度、日志、截图与重试体系。

[本节未直接分析具体源码文件]