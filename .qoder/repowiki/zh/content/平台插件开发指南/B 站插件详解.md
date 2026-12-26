# B 站插件详解

<cite>
**本文档引用的文件**
- [plugins/bilibili/plugin.py](file://plugins/bilibili/plugin.py)
- [plugins/_common.py](file://plugins/_common.py)
- [publisher/models.py](file://publisher/models.py)
- [publisher/plugins.py](file://publisher/plugins.py)
- [config.yaml](file://config.yaml)
- [inbox/2026-12-25/sample_5s.yaml](file://inbox/2026-12-25/sample_5s.yaml)
- [inbox/公共配置示例.yaml](file://inbox/公共配置示例.yaml)
</cite>

## 目录
1. [简介](#简介)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖分析](#依赖分析)
7. [性能考量](#性能考量)
8. [常见问题排查](#常见问题排查)
9. [结论](#结论)
10. [附录：配置速查](#附录：配置速查)

## 简介

本文档针对 `plugins/bilibili/plugin.py` 中的 `BilibiliPlugin` 进行深入拆解，说明 B 站在标题、版权（`copyright`）、分区（`category`）、标签（`tags`）以及封面上传方面的差异化处理逻辑。重点解释同时上传 16:9 横版与 4:3 竖版两张封面的流程：如何根据 `cover_path`、`cover_43`、`cover_169` 的组合自动生成双封面尺寸判断，`visible_first` / `fill_first` 等选择器策略如何适配 DOM 结构变化，以及 `report_progress` 在关键阶段的调用时机。文档最后给出 `config.yaml` 中 `platform: bilibili` 的配置示例与常见问题排查方法。

## 项目结构

B 站插件以“单文件插件”的方式组织，位于 `plugins/bilibili/plugin.py`，并通过 `publisher/plugins.py` 的插件发现机制自动加载。它继承自抽象基类 `PlatformPlugin`，实现 `validate`、`is_logged_in`、`publish` 等方法；所有跨平台共享的 DOM 操作工具集中在 `plugins/_common.py`；任务数据结构定义在 `publisher/models.py`。

```mermaid
graph TB
    subgraph "插件层"
        PB["plugins/bilibili/plugin.py<br/>BilibiliPlugin"]
        PC["plugins/_common.py<br/>可见选择器/上报进度工具"]
    end
    subgraph "框架层"
        PP["publisher/plugins.py<br/>PlatformPlugin 基类 + 插件发现"]
        PM["publisher/models.py<br/>PublishTask / PublishOptions / PublishResult"]
    end
    subgraph "配置层"
        CFG["config.yaml<br/>accounts.platform=bilibili"]
        SAMPLE["sample_5s.yaml<br/>bilibili.cover / copyright / cover_43"]
        COMMON_YAML["公共配置示例.yaml<br/>defaults.bilibili.copyright"]
    end

    PB --> PP
    PB --> PC
    PB --> PM
    PB -. 读取 .-> CFG
    PB -. 读取 .-> SAMPLE
    PB -. 读取 .-> COMMON_YAML
```

**图示来源**
- [plugins/bilibili/plugin.py:1-30](file://plugins/bilibili/plugin.py#L1-L30)
- [publisher/plugins.py:1-30](file://publisher/plugins.py#L1-L30)
- [publisher/models.py:1-48](file://publisher/models.py#L1-L48)
- [plugins/_common.py:1-25](file://plugins/_common.py#L1-L25)

**Section sources**
- [plugins/bilibili/plugin.py:1-30](file://plugins/bilibili/plugin.py#L1-L30)
- [publisher/plugins.py:60-115](file://publisher/plugins.py#L60-L115)

## 核心组件

### BilibiliPlugin 职责总览

`BilibiliPlugin` 是 B 站自动化投稿的核心实现，包含以下职责：

| 成员 | 作用 |
| --- | --- |
| `name` / `display_name` / `home_url` / `upload_url` | 插件标识与页面地址 |
| `required_login_cookies` | 登录态判定 Cookie 名称（`SESSDATA`） |
| `validate(task)` | 校验标题长度、封面格式 |
| `is_logged_in(context, page)` | 检查是否已登录 |
| `_wait_upload_done(page, timeout_ms, options)` | 轮询上传完成状态并上报进度 |
| `_fill_tags(page, tags)` | 逐个输入标签并按回车确认 |
| `_select_category_if_needed(page, category)` | 按名称点选分区下拉 |
| `_ratio_block(editor, ratio_idx)` / `_upload_to_ratio(page, editor, ...)` | 进入 4:3 / 16:9 双比例编辑区域并注入图片 |
| `_upload_cover(page, cover_path, options, cover_43, cover_169)` | 双封面/单封面上传主流程 |
| `_normalize_declaration(raw)` / `_select_declaration(page, declaration, options)` | 规范化并选中创作声明 |
| `publish(...)` | 完整投稿流程编排 |

**Section sources**
- [plugins/bilibili/plugin.py:85-140](file://plugins/bilibili/plugin.py#L85-L140)
- [plugins/bilibili/plugin.py:201-270](file://plugins/bilibili/plugin.py#L201-L270)
- [plugins/bilibili/plugin.py:272-475](file://plugins/bilibili/plugin.py#L272-L475)

### 选择器表 SELECTORS

`SELECTORS` 定义了所有 DOM 元素的候选选择器列表，B 站改版时会优先检查并调整这些条目。覆盖范围包括：视频输入框、上传完成提示、标题/简介/标签输入框、封面入口、封面文件输入、模态弹窗确认按钮、提交按钮与投稿成功标志。

**Section sources**
- [plugins/bilibili/plugin.py:14-84](file://plugins/bilibili/plugin.py#L14-L84)

## 架构总览

下图展示了从任务配置到最终“立即投稿”的完整调用链，以及插件内部各方法的协作关系。

```mermaid
sequenceDiagram
    participant Q as "队列/Worker"
    participant P as "BilibiliPlugin.publish"
    participant C as "_common.click_first/fill_first"
    participant U as "_wait_upload_done"
    participant CO as "_upload_cover"
    participant R as "_select_declaration"

    Q->>P: publish(context, page, task, account_cfg, options)
    P->>C: fill video_input (video_path)
    P->>U: _wait_upload_done (轮询进度)
    U-->>P: 上传完成(含百分比映射 5~99)
    P->>C: fill title_input / desc_input
    P->>P: _fill_tags(normalized_tags)
    P->>P: _select_category_if_needed(category)
    P->>P: 设置 copyright / source(转载)
    P->>R: _select_declaration(declaration)
    P->>CO: _upload_cover(cover_path, cover_43, cover_169)
    CO-->>P: 封面上传完成
    P->>C: click submit_button(立即投稿)
    P-->>Q: PublishResult(success, url, screenshot)
```

**图示来源**
- [plugins/bilibili/plugin.py:320-475](file://plugins/bilibili/plugin.py#L320-L475)
- [plugins/_common.py:26-60](file://plugins/_common.py#L26-L60)

## 详细组件分析

### 封面映射与双封面上传逻辑

这是 B 站插件最核心的差异化规则。`_upload_cover` 接收三个可选参数：`cover_path`（主封面）、`cover_43`（4:3 封面）、`cover_169`（16:9 封面）。判断逻辑如下：

1. **进入封面弹窗**：先通过 `cover_entry` 选择器点击“添加封面”，再取 `.cover-editor:visible` 最后一个元素作为编辑器。
2. **是否双封面**：当存在 `cover_43`，或 `cover_169` 与 `cover_path` 指向不同文件时，视为双封面模式。此时 `c169 = cover_169 or cover_path`，`c43 = cover_43 or cover_path`，即只传 `cover_169` 而 `cover_43` 为空时，会用同一份文件生成两个尺寸；只有两者都为空才会走单封面分支。
3. **双封面流程**：分别调用 `_upload_to_ratio(editor, index=1, c169, "16:9")` 与 `_upload_to_ratio(editor, index=0, c43, "4:3")`，顺序是先 16:9、再 4:3，对应索引 1 和 0。
4. **单封面流程**：直接走 `wait_and_set_file` 向 `.cover-file-input` 注入文件，走“双比例同步”路径。
5. **关闭弹窗**：循环尝试点击“完成”按钮；双封面模式下若出现“不同步，手动编辑”会主动点击它，以保留两张封面的差异；否则点击“确认同步”。若在多次尝试后弹窗仍未关闭，保存截图并抛出错误。

`_upload_to_ratio` 内部会：解析文件路径并校验存在性 → 定位目标比例块 `div.cover-editor-panel-canvas > div` 的第 `ratio_idx` 个 → 点击画布区域激活该比例 → 等待 `active` class 切换 → 关闭“双比例同步改动”勾选（`label.sync-checkbox`，处于 checked 时取消勾选）→ 使用 `set_input_files` 注入图片。若未找到双比例编辑区域会抛出运行时错误。

```mermaid
flowchart TD
    Start(["_upload_cover 入口"]) --> Entry{"点击封面入口成功?"}
    Entry -->|否| ErrEntry["抛出: 未找到封面上传入口"]
    Entry -->|是| OpenEditor["打开 .cover-editor 弹窗"]
    OpenEditor --> Dual{"cover_43 存在 OR<br/>cover_169 与 cover_path 不同?"}
    Dual -->|是| SetDual["c169=cover_169 else cover_path<br/>c43=cover_43 else cover_path"]
    SetDual --> Upload169["_upload_to_ratio(ratio_idx=1)<br/>16:9(个人空间)"]
    Upload169 --> Upload43["_upload_to_ratio(ratio_idx=0)<br/>4:3(首页推荐)"]
    Dual -->|否| Single["wait_and_set_file 单图<br/>走双比例同步"]
    Upload43 --> CloseModal["循环点击 完成/确认同步"]
    Single --> CloseModal
    CloseModal --> Done(["封面上传完成"])
    ErrEntry --> End(["结束"])
    Done --> End
```

**图示来源**
- [plugins/bilibili/plugin.py:201-270](file://plugins/bilibili/plugin.py#L201-L270)
- [plugins/_common.py:62-71](file://plugins/_common.py#L62-L71)

**Section sources**
- [plugins/bilibili/plugin.py:201-270](file://plugins/bilibili/plugin.py#L201-L270)

### 选择器策略：visible_first / fill_first

B 站前端元素经常随改版变化，因此插件采用“多候选 + 可见性优先”的策略：

- `visible_first(scope, selectors)`：依次尝试每个选择器，取第一个可见的元素并返回其 Locator。失败时静默跳过下一项，适合应对 DOM 变更。
- `click_first(scope, selectors, timeout)`：找到可见元素后点击，超时时间可配。
- `fill_first(scope, selectors, value)`：点击可见元素后清空再填入值，用于标题、简介等文本框。
- `set_file_first` / `wait_and_set_file`：后者会轮询等待异步挂载的 `<input type="file">` 出现，并同时遍历 `page` 与 `page.frames`，确保能命中嵌套 iframe 中的上传控件。

`publish` 中各字段填写均遵循这一策略：标题用 `title_input`，简介用 `desc_input`，标签通过 `tag_input` 输入框逐条键入。

**Section sources**
- [plugins/_common.py:8-60](file://plugins/_common.py#L8-L60)
- [plugins/bilibili/plugin.py:330-360](file://plugins/bilibili/plugin.py#L330-L360)

### 分区、版权与标签的处理

- **分区（category）**：`_select_category_if_needed` 先尝试点击“请选择分区”类型的下拉入口，若无则打印提示并依赖页面当前分区。打开后通过 `get_by_text(category, exact=True)` 匹配精确文本，取前 5 个可见项中的一个点击。
- **版权（copyright）**：优先级为 `task.extra.copyright` → `account_cfg.copyright` → 默认 `1`。值为 `2` 时点击“转载”并回填 `source`；否则点击“原创”。
- **标签（tags）**：`_fill_tags` 逐个把标签填入 `tag_input`，最多处理 10 个，每次回车后尝试点击第一个下拉建议项以保证标签落盘。

**Section sources**
- [plugins/bilibili/plugin.py:140-200](file://plugins/bilibili/plugin.py#L140-L200)
- [plugins/bilibili/plugin.py:340-365](file://plugins/bilibili/plugin.py#L340-L365)

### 创作声明（declaration）归一化

`_normalize_declaration` 支持别名映射：如“无需标注”、“ai”、“虚构”、“营销”、“个人观点”、“转载”等写法最终都会被归一到 `DECLARATION_OPTIONS` 中的标准文案；若有唯一子串匹配则匹配，否则返回原值。`_select_declaration` 通过 `get_by_text(target, exact=True)` 在 `bcc-option` 行上点击，失败则重试并保存截图。

**Section sources**
- [plugins/bilibili/plugin.py:272-320](file://plugins/bilibili/plugin.py#L272-L320)

### 进度上报（report_progress）时机

`report_progress` 在以下关键节点被调用，便于 Web UI 实时预览：

| 阶段 | 进度值 | 说明 |
| --- | --- | --- |
| 选择视频并完成上传 | 5 ~ 99（由页内百分比映射） | `_wait_upload_done` 每 4 秒上报一次，将读取到的百分比线性映射到 5~99 |
| 视频上传完成，开始填元数据 | 68 | 标记进入标题/简介/标签填写阶段 |
| 准备上传自定义封面 | 80 | 封面上传开始前 |
| 上传 16:9 封面 | 80（tag: bili_cover_169） | 双封面先上横版 |
| 上传 4:3 封面 | 84（tag: bili_cover_43） | 再上竖版 |
| 信息填写完毕，准备投稿 | 95 | dry-run 时也使用该值 |
| 已点击立即投稿 | 97 | 点击后立即上报 |
| 等待结果确认中 | 98 | 每 10 秒循环上报一次 |

此外，`save_shot` 会在报错或超时时保存截图，供排查问题。

**Section sources**
- [plugins/bilibili/plugin.py:100-140](file://plugins/bilibili/plugin.py#L100-L140)
- [plugins/bilibili/plugin.py:320-475](file://plugins/bilibili/plugin.py#L320-L475)
- [plugins/_common.py:73-113](file://plugins/_common.py#L73-L113)

### 类图

```mermaid
classDiagram
    class PlatformPlugin {
        +string name
        +string display_name
        +string home_url
        +string login_url
        +string upload_url
        +tuple required_login_cookies
        +validate(task) list~str~
        +is_logged_in(context, page) bool
        +login(context, page, timeout_seconds) bool
        +publish(context, page, task, account_cfg, options) PublishResult
    }

    class BilibiliPlugin {
        +string name
        +string display_name
        +string home_url
        +string login_url
        +string upload_url
        +validate(task) list~str~
        +is_logged_in(context, page) bool
        +_wait_upload_done(page, timeout_ms, options) bool
        +_fill_tags(page, tags) void
        +_select_category_if_needed(page, category) void
        +_ratio_block(editor, ratio_idx) element
        +_upload_to_ratio(page, editor, ratio_idx, image_path, ratio_label) void
        +_upload_cover(page, cover_path, options, cover_43, cover_169) void
        +_normalize_declaration(raw) string
        +_select_declaration(page, declaration, options) void
        +publish(context, page, task, account_cfg, options) PublishResult
    }

    class PublishTask {
        +string platform
        +string video_path
        +string title
        +string account
        +string cover_path
        +string description
        +list~str~ tags
        +dict extra
        +bool dry_run
        +normalized_tags() list~str~
    }

    class PublishOptions {
        +bool headless
        +bool dry_run
        +float hold_seconds
        +int timeout_ms
        +int upload_timeout_ms
        +Path screenshot_dir
    }

    PlatformPlugin <|-- BilibiliPlugin
    BilibiliPlugin --> PublishTask : "读写"
    BilibiliPlugin --> PublishOptions : "读取"
```

**图示来源**
- [publisher/plugins.py:15-60](file://publisher/plugins.py#L15-L60)
- [plugins/bilibili/plugin.py:85-140](file://plugins/bilibili/plugin.py#L85-L140)
- [publisher/models.py:1-48](file://publisher/models.py#L1-L48)

## 依赖分析

插件对外的依赖主要分三层：

- **UI 自动化依赖**：Playwright（`BrowserContext`、`Page`），用于导航、选择器查找、键盘/鼠标模拟与截图。
- **框架接口依赖**：`PlatformPlugin` 抽象基类、`PublishTask` / `PublishOptions` / `PublishResult` 数据模型。
- **工具依赖**：`plugins/_common.py` 提供的选择器/文件注入/进度上报通用能力。

```mermaid
graph LR
    PB["BilibiliPlugin"] --> PLW["playwright.sync_api"]
    PB --> MOD["publisher.models"]
    PB --> BASE["publisher.plugins.PlatformPlugin"]
    PB --> UTIL["plugins._common"]
    UTIL --> PLW
    MOD --> BASE
```

**图示来源**
- [plugins/bilibili/plugin.py:1-12](file://plugins/bilibili/plugin.py#L1-L12)
- [plugins/_common.py:1-6](file://plugins/_common.py#L1-L6)
- [publisher/models.py:1-6](file://publisher/models.py#L1-L6)

**Section sources**
- [publisher/plugins.py:60-115](file://publisher/plugins.py#L60-L115)

## 性能考量

- **上传进度轮询间隔**：`_wait_upload_done` 每 2 秒扫描一次页面文本中的百分比，且仅每隔 4 秒才真正调用 `report_progress`，避免频繁回调造成界面卡顿。
- **超时保护**：`wait_and_set_file`、`fill_first`、`click_first`、`_wait_upload_done` 等均带超时，防止因 B 站网络或页面异常导致的阻塞。
- **截图开销**：`report_progress` 默认开启截图，可在不需要的位置传入 `take_screenshot=False` 以节省磁盘 IO。
- **标签上限**：标签最多写入 10 个，超出部分直接忽略，降低反复交互次数。

## 常见问题排查

### 分区未选中

原因通常是找不到下拉入口（“请选择分区”）或分区文案不精确。插件会先用 `text="请选择分区"` 打开下拉，再通过 `get_by_text(category, exact=True)` 精确匹配可见项并点击；若未找到入口会打印“未找到分区下拉入口，依赖页面当前分区”。排查时可检查 `task.extra.category` 是否与页面显示的分区名完全一致。

**Section sources**
- [plugins/bilibili/plugin.py:160-200](file://plugins/bilibili/plugin.py#L160-L200)

### 版权标注误选

版权取值来自 `task.extra.copyright` → `account_cfg.copyright` → 默认 `1`。写 `2` 时才切为“转载”并允许回填来源；其他情况都会点击“原创”。若在 YAML 中将 `copyright` 写成非数字字符串或拼错 key，会回退到默认 `1`。排查时请确认配置文件的 key 名正确且为数值。

**Section sources**
- [plugins/bilibili/plugin.py:350-365](file://plugins/bilibili/plugin.py#L350-L365)
- [config.yaml:21-26](file://config.yaml#L21-L26)

### 封面尺寸不匹配

- 若只提供一个 `cover`（`cover_path`）而未提供 `cover_43` / `cover_169`，则会走单图双比例同步路径，两张比例共用同一张图，视觉上可能不符合预期。
- 要得到独立的 4:3 与 16:9 两图，需分别提供 `cover_43` 与 `cover_169`；若只提供 `cover_169` 而 `cover_43` 为空，插件会以同一份文件生成两份封面（双封面模式下的兜底逻辑），此时仍需要手动区分两张封面。
- 双封面时若弹出“确认同步”窗口，插件会点击“确认同步”；若希望保留差异，插件会自动先尝试点击“不同步，手动编辑”。

**Section sources**
- [plugins/bilibili/plugin.py:201-270](file://plugins/bilibili/plugin.py#L201-L270)

### “立即投稿”按钮找不到

`publish` 最后会通过 `submit_button` 选择器查找“立即投稿”，若未命中还会额外用 `get_by_text("立即投稿", exact=True)` 再尝试。任一失败都会保存截图并抛出运行时错误。

**Section sources**
- [plugins/bilibili/plugin.py:430-475](file://plugins/bilibili/plugin.py#L430-L475)

## 结论

`BilibiliPlugin` 通过一套“候选选择器 + 可见性优先”的稳健策略，配合清晰的进度上报与截图留痕，实现了 B 站创作中心的全流程自动化投稿。其在版权、分区、标签与封面上的差异化处理，使同一个上传任务可以灵活适配 4:3 与 16:9 双封面需求。在实际使用中，应重点关注 `copyright` / `category` / `source` / `cover_43` / `cover_169` 等配置的准确性，并借助 `report_progress` 与各阶段截图快速定位 DOM 变更导致的问题。

## 附录：配置速查

### config.yaml 下 accounts 配置示例

在根 `config.yaml` 的 `accounts` 段，将某个账户的 `platform` 设为 `bilibili`，并在 `defaults.platforms.bilibili` 中设置 `copyright`、`declaration` 等平台级默认值。具体参考：

- 账户声明：`accounts.bilibili_main.platform: bilibili`
- 平台默认值：`defaults.platforms.bilibili.copyright: 1`、`declaration: 内容无需标注`

**Section sources**
- [config.yaml:15-26](file://config.yaml#L15-L26)

### source 字段保留原链接

当 `copyright` 设置为 `2`（转载）时，插件会从 `task.extra.source` 读取来源 URL 并回填到“转载来源”输入框。可通过视频专属 yaml 的 `platforms.bilibili` 段传递该字段。

**Section sources**
- [plugins/bilibili/plugin.py:355-362](file://plugins/bilibili/plugin.py#L355-L362)

### 封面字段的三种来源与优先级

| 字段 | 含义 | 在 B 站中的角色 |
| --- | --- | --- |
| `cover` / `cover_path` | 主封面，也可作为“双比例同步”的单图源 | 双封面时的兜底值（`cover_169` 或 `cover_43` 为空时使用） |
| `cover_43` | 4:3 横封面（对应首页推荐封面） | 双封面时的独立竖版图 |
| `cover_169` | 16:9 横封面（对应个人空间封面） | 双封面时的独立横版图 |

示例 yaml 中同时声明了 `cover`、`copyright` 与 `cover_43`，可用于验证双封面能力。公共配置模板中也注明了 `cover_169.png` 的识别约定。

**Section sources**
- [inbox/2026-12-25/sample_5s.yaml:1-17](file://inbox/2026-12-25/sample_5s.yaml#L1-L17)
- [inbox/公共配置示例.yaml:18-37](file://inbox/公共配置示例.yaml#L18-L37)