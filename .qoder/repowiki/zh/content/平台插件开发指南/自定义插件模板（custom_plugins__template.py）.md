# 自定义插件模板（custom_plugins/_template.py）

<cite>
**本文档引用的文件**
- [custom_plugins/_template.py](file://custom_plugins/_template.py)
- [publisher/plugins.py](file://publisher/plugins.py)
- [plugins/douyin/plugin.py](file://plugins/douyin/plugin.py)
- [plugins/bilibili/plugin.py](file://plugins/bilibili/plugin.py)
- [plugins/_common.py](file://plugins/_common.py)
- [publisher/models.py](file://publisher/models.py)
- [config.yaml](file://config.yaml)
- [pyproject.toml](file://pyproject.toml)
- [inbox/公共配置示例.yaml](file://inbox/公共配置示例.yaml)
</cite>

## 目录
1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能注意事项](#性能注意事项)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)
10. [附录：端到端清单](#附录：端到端清单)

## 引言

本文档面向希望从零实现一个“外部平台插件”的开发者。你会以仓库提供的 `custom_plugins/_template.py` 为起点，学习五个关键要点：继承 `PlatformPlugin`、设置唯一 `name`、实现 `validate` 与 `publish`、在模块末尾导出 `PLUGIN = MyPlatformPlugin()`，以及如何在配置中声明账号并执行 dry-run 验证。

文档会逐项解读模板源码的行为语义，包括校验返回值、视频上传方式、dry-run 分支规则，以及如何通过 `report_progress` 上报进度。最后给出完整的端到端检查清单，帮助你从命名到真实发布完成闭环。

[本节不直接分析具体文件，故无章节来源]

## 项目结构

与自定义插件直接相关的结构和角色如下：

| 路径 | 角色 |
| --- | --- |
| `custom_plugins/_template.py` | 外部插件模板；文件名前带下划线表示不被发现 |
| `custom_plugins/myplatform.py` | 实际自定义插件（由你创建） |
| `plugins/*/plugin.py` | 内置平台插件，例如抖音和哔哩哔哩 |
| `plugins/_common.py` | 可复用 UI 操作工具与 `report_progress` |
| `publisher/plugins.py` | 基类、插件发现逻辑、entry-point 加载器 |
| `publisher/models.py` | `PublishTask`、`PublishResult`、`PublishOptions` |
| `config.yaml` | 全局配置，含 `plugin_dirs` 与 `accounts` |
| `pyproject.toml` | pip 安装时注册的 entry point |
| `inbox/公共配置示例.yaml` | 示例配置，供新建项目参考 |

```mermaid
graph TB
    A["your_plugin<br/>custom_plugins/myplatform.py"] --> D["插件发现器<br/>discover_plugins()"]
    B["内置插件<br/>plugins/douyin/plugin.py"] --> D
    C["内置插件<br/>plugins/bilibili/plugin.py"] --> D
    D --> E["运行时任务调度<br/>worker / queue"]
    F["配置 config.yaml"] --> G["解析 plugin_dirs 与 accounts"]
    H["打包元数据 pyproject.toml"] --> E
    G --> D
    E --> I["浏览器自动化<br/>Playwright Page 与 BrowserContext"]
```

**图示来源**
- [publisher/plugins.py:74-154](file://publisher/plugins.py#L74-L154)
- [custom_plugins/_template.py:1-50](file://custom_plugins/_template.py#L1-L50)
- [plugins/douyin/plugin.py:1-200](file://plugins/douyin/plugin.py#L1-L200)
- [plugins/bilibili/plugin.py:1-200](file://plugins/bilibili/plugin.py#L1-L200)
- [config.yaml:1-26](file://config.yaml#L1-L26)
- [pyproject.toml:12-19](file://pyproject.toml#L12-L19)

**章节来源**
- [custom_plugins/_template.py:1-50](file://custom_plugins/_template.py#L1-L50)
- [publisher/plugins.py:1-154](file://publisher/plugins.py#L1-L154)
- [config.yaml:1-26](file://config.yaml#L1-L26)

## 核心组件

### 插件基类与工作协议

`PlatformPlugin` 是一个抽象基类，定义了插件的统一契约：

| 成员或方法 | 类型或语义 | 说明 |
| --- | --- | --- |
| `name` | 字符串属性 | 唯一平台标识，对应 `PublishTask.platform` 与 `config.yaml.accounts` 中的 `platform` |
| `display_name` | 字符串属性 | 面向用户的显示名称，便于日志和控制台输出识别 |
| `home_url`、`login_url`、`upload_url` | 字符串属性 | 首页、登录页、上传页地址；用于定位页面和调试 URL |
| `required_login_cookies` | 元组字符串 | 登录态判定依赖的 Cookie 名列表 |
| `validate(task)` | 返回 `list[str]` | 空列表表示校验通过，非空列表表示错误消息集合 |
| `is_logged_in(context, page)` | 默认实现基于 Cookie 判断 | 可被覆盖为平台特定策略 |
| `login(context, page, timeout_seconds)` | 默认轮询等待用户扫码 | 自动检测 `is_logged_in`，失败则超时返回 |
| `publish(context, page, task, account_cfg, options)` | 返回 `PublishResult` | 最终提交发布的抽象接口 |

**章节来源**
- [publisher/plugins.py:20-72](file://publisher/plugins.py#L20-L72)
- [publisher/models.py:20-48](file://publisher/models.py#L20-L48)

### 任务、结果与选项模型

| 数据类 | 关键字段 | 用途 |
| --- | --- | --- |
| `PublishTask` | `platform`、`video_path`、`title`、`account`、`cover_path`、`description`、`tags`、`extra`、`dry_run` | 入队任务的数据载体 |
| `PublishResult` | `success`、`message`、`url`、`screenshot`、`data` | 发布调用返回结果，支持附加任意 `data` |
| `PublishOptions` | `headless`、`dry_run`、`hold_seconds`、`timeout_ms`、`upload_timeout_ms`、`screenshot_dir`、`progress_cb` | 发布运行期配置与进度回调 |

**章节来源**
- [publisher/models.py:1-48](file://publisher/models.py#L1-L48)

### 通用 UI 辅助函数

`plugins/_common.py` 提供了模板可以复用的浏览器交互能力：

| 函数 | 行为 |
| --- | --- |
| `visible_first` | 按候选选择器序列尝试匹配可见元素 |
| `click_first` | 按选择器点击第一个可见元素 |
| `fill_first` | 填充文本输入框 |
| `set_file_first` | 向首个匹配的文件上传控件注入文件路径 |
| `wait_and_set_file` | 轮询等待异步挂载的 `<input type="file">`，并搜索子 frame |
| `save_shot` | 保存截图到 `options.screenshot_dir` |
| `report_progress` | 记录步骤并调用 `options.progress_cb` 将状态推送给队列或 Web 界面 |

**章节来源**
- [plugins/_common.py:1-113](file://plugins/_common.py#L1-113)

## 架构总览

插件在运行时的典型调用链如下：配置加载后，`discover_plugins` 扫描内置插件、外部目录和 pip entry point；每个插件通过 `validate` 做前置校验；通过后由 `publish` 驱动 Playwright 页面完成上传；dry-run 模式下返回特殊 `data`，真实模式才真正提交。

```mermaid
sequenceDiagram
    participant User as "用户"
    participant CLI as "CLI 入口"
    participant Plugin as "MyPlatformPlugin"
    participant Browser as "Playwright Page"
    participant Queue as "Worker 与队列"

    User->>CLI: "执行 python -m publisher run --dry-run"
    CLI->>Queue: "根据 accounts 生成 PublishTask"
    Queue->>Plugin: "validate(task)"
    Plugin-->>Queue: "[] 或 [] 条错误消息"
    alt "校验通过"
        Queue->>Browser: "打开 upload_url 并进行填写"
        Browser-->>Queue: "Page 上下文与 URL"
        Queue->>Plugin: "publish(context, page, task, account_cfg, options)"
        opt "options.dry_run 为真"
            Plugin-->>Queue: "PublishResult(data={'dry_run': True})"
        else "真实发布"
            Plugin-->>Queue: "PublishResult(success=True, url=...)"
        end
        Queue->>User: "展示结果及可选截图"
    else "存在校验错误"
        Plugin-->>Queue: "错误消息列表"
        Queue-->>User: "拒绝执行并发布校验结果"
    end
```

**图示来源**
- [publisher/plugins.py:94-154](file://publisher/plugins.py#L94-L154)
- [custom_plugins/_template.py:30-50](file://custom_plugins/_template.py#L30-L50)
- [publisher/models.py:20-48](file://publisher/models.py#L20-L48)

## 详细组件分析

### 模板源码逐项解读

`custom_plugins/_template.py` 是一份最小可用插件样板。它同时是理解其他内置插件的基础。

#### 导入与基类

模板从 `publisher.models` 导入 `PublishOptions`、`PublishResult`、`PublishTask`，并从 `publisher.plugins` 导入 `PlatformPlugin`。这保证了你的插件与框架内的任务模型、结果模型和插件发现机制保持一致。

**章节来源**
- [custom_plugins/_template.py:10-18](file://custom_plugins/_template.py#L10-L18)

#### 平台元数据

类上设置了四类关键元信息：

- `name = "myplatform"`：必须与其他插件不重复，且最终要出现在 `config.yaml.accounts.<你的账号名>.platform` 中。
- `display_name`：人类可读名称。
- `home_url`、`login_url`、`upload_url`：指向目标平台的创作者后台，`login` 流程会先跳转到这些地址之一。
- `required_login_cookies`：模板使用 `"session_cookie_name"` 作为占位符；你需要改为目标平台实际的 Cookie 名称。

**章节来源**
- [custom_plugins/_template.py:20-26](file://custom_plugins/_template.py#L20-L26)

#### validate：错误消息字符串的语义

`validate` 的签名接受 `task`，返回 `list[str]`。语义非常明确：

- 返回空列表 `[]` 表示“通过”。
- 返回列表中表示“问题”，每条字符串是一条用户可读的错误提示。
- 常见校验项包括标题是否为空、标题长度是否超限、封面文件格式是否受支持、视频是否存在等。
- 若任何条目非空，上游不应进入 `publish`，而应把错误消息反馈给调用方。

模板演示了基础用法：当 `task.title` 为空时返回一条中文错误消息。你可以仿照 `douyin` 或 `bilibili` 插件，进一步校验标签数量、封面后缀和描述字段。

**章节来源**
- [custom_plugins/_template.py:28-31](file://custom_plugins/_template.py#L28-L31)
- [plugins/douyin/plugin.py:180-201](file://plugins/douyin/plugin.py#L180-L201)
- [plugins/bilibili/plugin.py:85-106](file://plugins/bilibili/plugin.py#L85-L106)

#### publish：通过 set_input_files 上传视频

`publish` 的参数包括浏览器上下文、页面、任务、账号配置和运行选项。模板的默认流程如下：

1. 使用 `page.goto(self.upload_url, wait_until="domcontentloaded")` 打开上传页。
2. 用 `page.locator('input[type="file"][accept*="video"]').first.set_input_files(task.video_path)` 将本地视频写入上传控件。这是 Playwright 的推荐做法，无需模拟操作系统对话框。
3. 如果 `options.dry_run` 为真，立即返回 `PublishResult(success=True, message="...", url=page.url, data={"dry_run": True})`。
4. 否则，取消注释并提交按钮逻辑，返回成功结果与最终页面 URL。

注意两点：

- `data` 字段允许你附加任意额外信息，dry-run 模式用 `{"dry_run": True}` 向上游表明“未触发真实发布”。
- `url` 应该尽量携带最终投稿详情页链接，方便人工复核。

**章节来源**
- [custom_plugins/_template.py:33-48](file://custom_plugins/_template.py#L33-L48)
- [plugins/_common.py:71-90](file://plugins/_common.py#L71-L90)

#### dry-run 分支规则

dry-run 分支的规则可以总结为：

| 条件 | 预期行为 |
| --- | --- |
| `options.dry_run` 为真 | 仍打开上传页并可填充内容，但返回 `data={"dry_run": True}`，不真正提交 |
| `options.dry_run` 为假 | 执行最终提交逻辑，返回不含 `dry_run` 字段的真实发布结果 |

这条规则的价值在于：你可以在正式提交前先走一遍完整页面流程，确认视频已填入、标题已填写、封面已处理，同时不会产生不可逆业务副作用。

```mermaid
flowchart TD
    Start(["进入 publish"]) --> Open["打开 upload_url"]
    Open --> Upload["通过 file input 注入 video_path"]
    Upload --> FillMeta["填写标题、标签、封面等元数据"]
    FillMeta --> DryRun{"options.dry_run 为真？"}
    DryRun -->|是| ReturnDry["返回 PublishResult<br/>data 包含 dry_run: True"]
    DryRun -->|否| Submit["点击提交并发布"]
    Submit --> ReturnReal["返回 PublishResult<br/>包含 success 与最终 URL"]
    ReturnDry --> End(["调用方接收结果"])
    ReturnReal --> End
```

**图示来源**
- [custom_plugins/_template.py:40-48](file://custom_plugins/_template.py#L40-L48)

#### report_progress：进度回调用法

`report_progress` 接收页面、`PublishOptions`、当前步骤文本、可选百分比、标签以及是否自动截图参数。它的两个职责是：

1. **截图**：如果传入了有效页面，它会调用 `save_shot`，将截图写入 `options.screenshot_dir`。
2. **回调**：如果 `options.progress_cb` 是可调用的，它就将其视为回调，依次传入 `step`、`progress`、`shot or None`；回调内部的异常不会打断主流程。

在长耗时上传场景中，建议每隔固定间隔调用一次，让 worker 和 Web 预览能看到“正在上传”的状态与截图证据。B站插件内部就是按照最多每四秒汇报一次的方式做的。

**章节来源**
- [plugins/_common.py:92-113](file://plugins/_common.py#L92-L113)
- [plugins/bilibili/plugin.py:130-170](file://plugins/bilibili/plugin.py#L130-L170)

#### 模块末尾的 PLUGIN 导出

模板最后一行写成 `PLUGIN = MyPlatformPlugin()`。这个约定很重要，因为 `_plugin_from_module` 会按以下顺序查找对象：

| 查找顺序 | 目标 | 说明 |
| --- | --- | --- |
| 模块级 `PLUGIN` | 实例 | 模板采用此约定 |
| 模块级 `plugin` | 实例 | 兼容另一种命名 |
| 模块级 `Plugin` | 类型 | 若是 `PlatformPlugin` 子类则自动实例化 |
| 其余值 | 类型 | 若无冲突且存在 `name` 则实例化 |

因此，只要导出名为 `PLUGIN` 的实例，外部插件目录发现逻辑就能找到你。

**章节来源**
- [custom_plugins/_template.py:50](file://custom_plugins/_template.py#L50)
- [publisher/plugins.py:74-92](file://publisher/plugins.py#L74-L92)

### 与内置插件的对照

对比抖音和哔哩哔哩插件，可以看出模板省略了大量业务细节。两者共同体现的模式有：

- 类属性集中声明平台名、主页、登录页、上传页以及 Cookie 名。
- `validate` 返回字符串列表，而不抛出异常。
- `publish` 中优先读取 selector 表，再交给 `click_first`、`fill_first`、`set_file_first`、`wait_and_set_file` 处理复杂 UI。
- 上传期间通过 `report_progress` 反复推送步骤与截图。
- 遇到弹窗、多 frame、动态 DOM 的情况时，使用候选选择器和重试窗口。

如果你需要更健壮的上传体验，可以从这两个文件复制 selector 管理方式和通用工具函数。

**章节来源**
- [plugins/douyin/plugin.py:1-200](file://plugins/douyin/plugin.py#L1-L200)
- [plugins/bilibili/plugin.py:1-200](file://plugins/bilibili/plugin.py#L1-L200)
- [plugins/_common.py:1-113](file://plugins/_common.py#L1-113)

## 依赖关系分析

```mermaid
classDiagram
    class PlatformPlugin {
        +string name
        +string display_name
        +string home_url
        +string login_url
        +string upload_url
        +tuple required_login_cookies
        +validate(task) list~string~
        +is_logged_in(context, page) bool
        +login(context, page, timeout) bool
        +publish(context, page, task, account_cfg, options) PublishResult
    }

    class MyPlatformPlugin {
        +string name
        +validate(task) list~string~
        +publish(context, page, task, account_cfg, options) PublishResult
    }

    class DouyinPlugin {
        +string name
        +validate(task) list~string~
        +publish(context, page, task, account_cfg, options) PublishResult
    }

    class BilibiliPlugin {
        +string name
        +validate(task) list~string~
        +publish(context, page, task, account_cfg, options) PublishResult
    }

    class PublishTask {
        +string platform
        +string video_path
        +string title
        +string description
        +list tags
        +dict extra
        +bool dry_run
    }

    class PublishResult {
        +bool success
        +string message
        +string url
        +string screenshot
        +dict data
    }

    class PublishOptions {
        +bool headless
        +bool dry_run
        +float hold_seconds
        +int timeout_ms
        +Path screenshot_dir
        +progress_cb
    }

    PlatformPlugin <|-- MyPlatformPlugin
    PlatformPlugin <|-- DouyinPlugin
    PlatformPlugin <|-- BilibiliPlugin
    MyPlatformPlugin ..> PublishTask : "读入参数"
    MyPlatformPlugin ..> PublishResult : "返回结果"
    MyPlatformPlugin ..> PublishOptions : "读取 dry_run"
```

**图示来源**
- [publisher/plugins.py:20-72](file://publisher/plugins.py#L20-L72)
- [custom_plugins/_template.py:20-50](file://custom_plugins/_template.py#L20-L50)
- [plugins/douyin/plugin.py:1-200](file://plugins/douyin/plugin.py#L1-L200)
- [plugins/bilibili/plugin.py:1-200](file://plugins/bilibili/plugin.py#L1-L200)
- [publisher/models.py:1-48](file://publisher/models.py#L1-48)

### 插件发现与纳入流程

插件发现遵循三个层次，最终统一合并为 `{name: PlatformPlugin}` 字典：

| 层级 | 来源 | 规则 |
| --- | --- | --- |
| 1 | 内置 `plugins/<平台>/plugin.py` | 自动导入并按 `_plugin_from_module` 解析 |
| 2 | 外部目录 | 遍历 `plugin_dirs` 下的 `.py` 文件；文件名以 `_` 开头会被忽略；同名模块赋予随机唯一模块名后动态执行 |
| 3 | pip entry point | 从 `ENTRY_POINT_GROUP` 中加载，值为实例或可构造实例的类 |

因此，要让自定义插件被加载，需要满足：

1. 文件位于 `plugin_dirs` 所指向的目录中。
2. 文件名不以 `_` 开头。
3. 模块导出 `PLUGIN` 或其他被识别的对象。
4. 该对象的 `name` 不与其他插件冲突。

**章节来源**
- [publisher/plugins.py:94-154](file://publisher/plugins.py#L94-L154)
- [custom_plugins/_template.py:1-10](file://custom_plugins/_template.py#L1-L10)
- [pyproject.toml:12-19](file://pyproject.toml#L12-L19)

### 配置项对照

| 配置键 | 位置 | 作用 |
| --- | --- | --- |
| `plugin_dirs` | `config.yaml` 顶层 | 声明外部插件目录；相对路径会相对于 `_base_dir` 解析 |
| `accounts.<账户名>.platform` | `config.yaml` | 指定账号使用的插件 `name` |
| `defaults.platforms.<platform>` | `config.yaml` | 为该平台提供默认发布参数 |
| `[project.entry-points."video_publisher.platforms"]` | `pyproject.toml` | pip 安装后注册插件入口点 |

`resolve_extra_plugin_dirs` 会从配置和命令行目录合并出最终扫描目录，并把非绝对路径展开为基于 `cfg["_base_dir"]` 的绝对路径。

**章节来源**
- [config.yaml:1-26](file://config.yaml#L1-L26)
- [pyproject.toml:12-19](file://pyproject.toml#L12-L19)
- [publisher/plugins.py:150-154](file://publisher/plugins.py#L150-L154)

## 性能注意事项

- **避免阻塞等待**：不要使用 `time.sleep` 硬等页面；优先使用 `wait_for_selector`、`wait_for_load_state` 或选择器可见性判断。
- **控制重试次数**：对动态 DOM 或弹窗，限定最大重试数和总超时时间，防止长时间卡住 worker。
- **节流进度回调**：像 B站插件那样，按固定间隔汇报一次，而不是逐帧汇报，避免高频 I/O 和跨线程回调压力。
- **合理设置超时**：长视频上传应增大 `upload_timeout_ms`，同时在 dry-run 下跳过耗时无意义的真实提交动作。
- **截图成本**：频繁截图会占用磁盘 I/O；dry-run 或纯脚本场景可按需关闭截图。
- **选择器稳定性**：将常用选择器放入模块级常量或共享 `SELECTORS` 表，减少重复构建查询表达式。

[本节提供一般性指导，未直接分析具体文件，故无章节来源]

## 故障排查指南

| 现象 | 可能原因 | 排查方向 |
| --- | --- | --- |
| 插件未被发现 | 文件名仍以 `_` 开头 | 删除文件名开头的下划线 |
| 插件未被发现 | `plugin_dirs` 未写入配置 | 在 `config.yaml` 中添加 `plugin_dirs: [custom_plugins]` |
| 插件未发现 | 导出的对象不是 `PlatformPlugin` 实例 | 确保模块末尾导出 `PLUGIN = MyPlatformPlugin()` |
| 账号无法匹配 | `platform` 与类 `name` 不一致 | 检查 `config.yaml.accounts.*.platform` 与 `MyPlatformPlugin.name` |
| 登录后仍报未登录 | Cookie 名称错误或域不同 | 修改 `required_login_cookies`，必要时覆盖 `is_logged_in` |
| 校验一直失败 | `validate` 返回错误消息 | 查看返回的字符串列表，补全 `task.title` 等必填字段 |
| 上传没有反应 | 选择器不匹配目标 `<input type="file">` | 改用 `set_file_first` 或 `wait_and_set_file` 并在多个 frame 中查找 |
| dry-run 仍然真实发布 | dry-run 分支未执行 | 确认调用时使用 `--dry-run`，且 `publish` 首判 `options.dry_run` |
| Web 看不到进度 | `progress_cb` 未生效 | 检查 `options.progress_cb` 是否可调用，并确保在循环内调用 `report_progress` |
| 上传成功但页面没跳详情页 | 未更新 `PublishResult.url` | 在提交成功后把详情页 URL 写入 `url` 字段 |

**章节来源**
- [publisher/plugins.py:74-154](file://publisher/plugins.py#L74-L154)
- [plugins/_common.py:1-113](file://plugins/_common.py#L1-113)
- [custom_plugins/_template.py:1-50](file://custom_plugins/_template.py#L1-L50)

## 结论

自定义平台插件的实现可以浓缩为五条核心约定：

1. 继承 `PlatformPlugin`。
2. 设置唯一的 `name`。
3. 实现 `validate` 与 `publish`。
4. 在模块末尾导出 `PLUGIN = MyPlatformPlugin()`。
5. 在 `config.yaml.accounts` 中声明 `platform` 并执行 dry-run 验证。

在此基础上，你可以继续补充选择器表、封面上传、标签处理、分区选择和报告页面跳转等增强逻辑。模板已经给出了最小可行骨架，`douyin` 与 `bilibili` 插件提供了生产级实现参考，`plugins/_common.py` 提供了可直接复用的 UI 操作与进度上报能力。

[本节为总结性内容，未直接分析具体文件，故无章节来源]

## 附录：端到端清单

请按以下步骤逐项推进，直到完成真实发布。

| 阶段 | 检查项 | 验证方式 |
| --- | --- | --- |
| 一、命名 | 文件名去掉下划线，例如 `custom_plugins/myplatform.py`；类中 `name` 唯一 | 运行发现逻辑后，控制台不再打印“加载外部插件失败” |
| 二、导出 | 模块末尾写入 `PLUGIN = MyPlatformPlugin()` | `_plugin_from_module` 能命中 `PLUGIN` |
| 三、校验 | `validate` 对缺失标题等行为返回非空 `list[str]` | 不传标题时应返回错误消息而非抛异常 |
| 四、登录 | `required_login_cookies` 与实际 Cookie 一致 | 登录后 `is_logged_in` 返回真 |
| 五、上传 | `publish` 能通过 `set_input_files` 写入 `task.video_path` | 页面中的文件输入框显示正确文件名 |
| 六、封面 | 使用选择器定位封面输入框并完成上传 | 上传页出现封面缩略图 |
| 七、状态上报 | 在长耗时操作中调用 `report_progress` | 进程输出或 Web 界面显示步骤和截图 |
| 八、dry-run | 首次执行 `python -m publisher run --dry-run` | 返回 `data={"dry_run": True}`，不真正发布 |
| 九、真实发布 | 确认后再次执行不带 dry-run 的命令 | `PublishResult.success` 为真且 `url` 指向详情页 |
| 十、排错 | 若失败，保留截图并检查选择器 | 查看 `data/screenshots` 与报错日志中的平台标签 |

**章节来源**
- [custom_plugins/_template.py:1-50](file://custom_plugins/_template.py#L1-L50)
- [publisher/plugins.py:74-154](file://publisher/plugins.py#L74-L154)
- [plugins/_common.py:92-113](file://plugins/_common.py#L92-L113)
- [publisher/models.py:20-48](file://publisher/models.py#L20-L48)
- [config.yaml:1-26](file://config.yaml#L1-L26)

### 快速上手流程

```mermaid
flowchart TD
    Copy["复制 custom_plugins/_template.py<br/>重命名为 myplatform.py"] --> ClassDef["定义 MyPlatformPlugin<br/>设置 name 与元数据"]
    ClassDef --> Validate["实现 validate"]
    Validate --> Publish["实现 publish<br/>上传视频与 metadata"]
    Publish --> Export["导出 PLUGIN 实例"]
    Export --> Config["配置 plugin_dirs 与 accounts"]
    Config --> Login["登录后执行 dry-run"]
    Login --> Result{"dry-run 成功？"}
    Result -->|否| Fix["修复选择器或 Cookie"]
    Fix --> Config
    Result -->|是| RealRun["执行真实发布"]
    RealRun --> Done["核验 PublishResult 与 URL"]
```

**图示来源**
- [custom_plugins/_template.py:1-50](file://custom_plugins/_template.py#L1-L50)
- [publisher/plugins.py:74-154](file://publisher/plugins.py#L74-L154)
- [config.yaml:1-26](file://config.yaml#L1-L26)