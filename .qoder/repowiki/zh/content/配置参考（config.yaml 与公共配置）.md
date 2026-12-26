# 配置参考（config.yaml 与公共配置）

<cite>
**本文档引用的文件**
- [config.yaml](file://config.yaml)
- [publisher/config.py](file://publisher/config.py)
- [publisher/scanner.py](file://publisher/scanner.py)
- [inbox/公共配置示例.yaml](file://inbox/公共配置示例.yaml)
- [inbox/2026-12-25/sample_5s.yaml](file://inbox/2026-12-25/sample_5s.yaml)
</cite>

## 目录
1. [简介](#简介)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖分析](#依赖分析)
7. [性能注意事项](#性能注意事项)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 简介

本章节为「配置参考」，系统梳理项目的四级继承配置体系与全部配置键。内容覆盖：

- `config.yaml` 顶层字段的逐个说明：类型、默认值、作用与示例；
- `defaults.platforms.douyin.declaration` 与 `platforms.bilibili.copyright/source/declaration/category/tags` 的可选取值语义；
- 账号分组与 profile 档案路径解析规则；
- `load_config()` 的深合并算法（普通字段就近覆盖、`tags` 追加去重、封面置空清除上级值）；
- 公共配置文件名白名单 `COMMON_FILENAMES` 及其别名兼容说明（`.yml` / `.json`）；
- 完整示例片段与常见错误排查。

本项目的设计目标是：**用 YAML/JSON 侧车文件（sidecar）+ 层级公共配置，实现按目录逐级继承的精细化元数据描述**，从而支持多平台（抖音、B站）差异化发布。

[本节不直接分析具体源码文件，故无“Section sources”]

## 项目结构

与配置相关的源文件集中在以下位置：

- `config.yaml` —— 全局根配置（邮箱收件箱目录、扫描方式、浏览器设置、队列参数、账号分组、默认平台参数）。
- `inbox/公共配置示例.yaml` —— 可复用的公共配置模板。
- `publisher/config.py` —— 全局配置加载、深合并、账号定位与 `_base_dir` 路径解析。
- `publisher/scanner.py` —— 视频素材扫描、四级公共配置链式合并、`tags` 去重合并、封面别名识别与占位符填充。
- `inbox/2026-12-25/sample_5s.yaml` —— 单个视频的专属配置示例。

```mermaid
graph TB
    subgraph "配置来源"
        ROOT["config.yaml<br/>全局根配置"]
        COMMON["公共配置<br/>common.yaml / 公共配置.yaml"]
        VIDEO["视频专属配置<br/>video.yaml / video_name.yaml"]
    end

    subgraph "处理模块"
        CFG["publisher/config.py<br/>load_config() / _deep_merge()"]
        SCAN["publisher/scanner.py<br/>scan_directory() / _merge_layer()"]
    end

    subgraph "产物"
        META["ScannedAsset.meta<br/>最终元数据"]
        TASK["build_task_for_platform()<br/>平台任务字典"]
    end

    ROOT --> CFG
    COMMON --> SCAN
    VIDEO --> SCAN
    CFG --> SCAN
    SCAN --> META
    META --> TASK
```

**图表来源**
- [config.yaml:1-26](file://config.yaml#L1-L26)
- [publisher/config.py:1-107](file://publisher/config.py#L1-L107)
- [publisher/scanner.py:1-336](file://publisher/scanner.py#L1-L336)

**章节来源**
- [config.yaml:1-26](file://config.yaml#L1-L26)
- [publisher/config.py:1-107](file://publisher/config.py#L1-L107)
- [publisher/scanner.py:1-336](file://publisher/scanner.py#L1-L336)

## 核心组件

### 1. 全局配置对象 DEFAULT_CONFIG

程序启动时会先构建一个内置默认配置对象（类型为 `dict[str, Any]`），其中包含所有顶层键的默认值。该对象的定义位于 [DEFAULT_CONFIG](file://publisher/config.py)。它包括：

| 顶层键 | 默认值 | 类型 | 作用 |
|---|---|---|---|
| `inbox_dir` | `"inbox"` | 字符串 | 扫描器主目录（素材输入根目录） |
| `scan_recursive` | `True` | 布尔 | 是否递归扫描子目录 |
| `plugin_dirs` | `[]` | 列表 | 自定义插件目录 |
| `browser.channel` | `"chrome"` | 字符串 | 浏览器渠道（优先本机 Chrome，失败回退 Playwright Chromium） |
| `browser.headless` | `False` | 布尔 | 是否无头运行（风控严格，默认有头） |
| `browser.mode` | `"dev"` | 字符串 | 运行模式（`dev` 最大化窗口便于观察；`online` 最小化不打扰桌面） |
| `queue.max_attempts` | `2` | 整数 | 单个任务最大重试次数 |
| `queue.retry_delay_seconds` | `60` | 整数 | 任务重试延迟（秒） |
| `queue.workers` | `1` | 整数 | 工作进程数 |
| `queue.login_check_interval` | `30` | 整数 | 登录状态检测间隔（秒） |
| `accounts` | 内置 `douyin_main`、`bilibili_main` | 字典 | 账号分组（见下文账号分组部分） |
| `defaults.platforms.douyin` | `{}` | 字典 | 抖音平台默认参数 |
| `defaults.platforms.bilibili.copyright` | `1` | 整型 | B站版权标识（`1` 原创，`2` 转载） |

**章节来源**
- [publisher/config.py:1-107](file://publisher/config.py#L1-L107)

### 2. 顶层字段逐项说明（含 config.yaml 示例）

`config.yaml` 中的内容与默认对象一一对应，用户只需覆盖需要调整的字段即可。下表逐项说明各顶层字段：

| 字段 | 类型 | 默认值 | 作用 | 在 config.yaml 中的示例 |
|---|---|---|---|---|
| `inbox_dir` | 字符串 | `inbox` | 指定素材根目录 | `inbox_dir: inbox` |
| `scan_recursive` | 布尔 | `true` | 是否递归扫描子目录 | `scan_recursive: true` |
| `plugin_dirs` | 列表 | `[]` | 插件扩展目录列表 | `plugin_dirs: []` |
| `browser.channel` | 字符串 | `chrome` | 浏览器渠道 | `channel: chrome` |
| `browser.headless` | 布尔 | `false` | 无头模式开关 | `headless: false` |
| `browser.mode` | 字符串 | `dev` | 浏览器窗口行为 | `mode: dev` |
| `queue.max_attempts` | 整数 | `2` | 单任务最大尝试次数 | `max_attempts: 2` |
| `queue.retry_delay_seconds` | 整数 | `60` | 重试延迟秒数 | `retry_delay_seconds: 60` |
| `queue.workers` | 整数 | `1` | 并发工作线程数 | `workers: 1` |
| `queue.login_check_interval` | 整数 | `30` | 登录检查间隔（秒） | `login_check_interval: 30` |
| `accounts.<name>` | 字典 | — | 以名称为键的账号分组，每项至少含 `platform` | `douyin_main` / `bilibili_main` |
| `defaults.platforms.<platform>.*` | 字典 | — | 平台级默认参数（如 `copyright`、`declaration`、`category`、`tags`） | `douyin: {}`、`bilibili.copyright: 1` |

> **注意**：当用户在 `config.yaml` 中显式声明了 `accounts` 时，程序**不会**混入默认示例账号 `douyin_main` / `bilibili_main`（见 `load_config()` 中对 `accounts` 的特判逻辑）。因此新增用户时必须自行添加至少一个账号。

**章节来源**
- [config.yaml:1-26](file://config.yaml#L1-L26)
- [publisher/config.py:1-107](file://publisher/config.py#L1-L107)

### 3. defaults 下 platforms 各键的可选取值语义

`defaults.platforms` 用于给不同平台设定一组默认值，这些值会在 `build_task_for_platform()` 中被应用到每个视频的任务上。

#### douyin.declaration

| 取值 | 含义 |
|---|---|
| （不写） | 保持页面默认，不做改动 |
| `内容由AI生成` | 标注内容由 AI 生成 |
| `内容为个人观点或见解` | 标注观点性内容 |
| `内容为转载稿息` | 标注为转载信息 |
| `内容含营销推广信息` | 标注含营销推广 |
| `虚构演绎，仅供娱乐` | 标注为虚构演绎 |
| `无需添加自主声明` | 不添加任何声明 |

#### bilibili 相关键

| 键 | 类型 | 可选取值 | 含义 |
|---|---|---|---|
| `copyright` | 整型 | `1`、`2` | `1` 表示原创；`2` 表示转载（转载时需另行配 `source` 为转载来源 URL） |
| `declaration` | 字符串 | `内容无需标注`、`含AI生成内容`、`含虚构演绎内容`、`内容含营销信息`、`个人观点，仅供参考`、`内容为转载` | 平台内声明文案 |
| `source` | 字符串 | 任意 URL | 转载时的来源链接（配合 `copyright: 2`） |
| `category` | 字符串 | — | B站分区标签（示例中可见） |
| `tags` | 列表 | 任意字符串列表 | 随 `tags` 合并规则去重追加 |

**章节来源**
- [config.yaml:17-26](file://config.yaml#L17-L26)
- [publisher/scanner.py:280-336](file://publisher/scanner.py#L280-L336)

### 4. 账号分组与 profile 档案路径解析规则

账号通过 `accounts.<name>.platform` 进行分组：

- 形如 `accounts.douyin_main.platform: douyin` 与 `accounts.bilibili_main.platform: bilibili`，即**键名是账号名**，值需指定所属平台。
- 调用方可通过 `get_accounts(cfg, platform)` 筛选特定平台账号；若未指定平台则返回全部。
- `resolve_account_for_platform(cfg, platform, account)` 会校验账号名是否存在且平台匹配，不匹配抛出 `KeyError` / `ValueError`。

**profile 档案路径解析规则**：

- 若账号配置中显式给出 `user_data_dir`，则以该值（相对于 `_base_dir`）作为档案目录；
- 否则，路径固定为 `<_base_dir>/data/profiles/<platform>/<account>`。

`_base_dir` 由 `_config_path.resolve().parent` 决定，即 `config.yaml` 所在目录的父目录。这一设计使得相对路径（包括封面、`user_data_dir`）始终基于配置文件的物理位置解析，支持跨层继承。

```mermaid
flowchart TD
    Start(["resolve_account_for_platform()"]) --> GetAccounts["获取平台对应账号列表"]
    GetAccounts --> HasAccount{"指定了 account 吗？"}
    HasAccount -->|否| PickFirst["取列表第一个账号"]
    PickFirst --> ReturnDefault["返回 (name, acc_cfg)"]
    HasAccount -->|是| Exists{"账号存在？"}
    Exists -->|否| RaiseKey["抛出 KeyError：不存在该账号"]
    Exists -->|是| MatchPlatform{"platform 匹配？"}
    MatchPlatform -->|否| RaiseVal["抛出 ValueError：账号不属于该平台"]
    MatchPlatform -->|是| Matched["返回匹配的 (account, acc_cfg)"]
    ReturnDefault --> End(["结束"])
    RaiseKey --> End
    RaiseVal --> End
    Matched --> End
```

**图表来源**
- [publisher/config.py:86-107](file://publisher/config.py#L86-L107)

**章节来源**
- [publisher/config.py:52-107](file://publisher/config.py#L52-L107)

## 架构总览

配置系统的整体数据流如下：

1. `load_config()` 读取用户 `config.yaml`，与内置 `DEFAULT_CONFIG` 做深合并，并注入 `_config_path`、`_base_dir` 两个内部键。
2. `scanner.scan_directory()` 对视频目录逐层向上收集公共配置，执行 `_merge_layer()` 完成四层合并。
3. `build_task_for_platform()` 汇总全局 defaults → 公共配置 → 目录自动封面 → 视频专属配置 → 平台专属配置的叠加结果，输出平台任务字典。

```mermaid
sequenceDiagram
    participant Boot as "程序启动"
    participant CFG as "load_config()"
    participant Scanner as "scan_directory()"
    participant Merge as "_merge_layer()"
    participant Task as "build_task_for_platform()"

    Boot->>CFG: load_config(config.yaml)
    CFG->>CFG: _deep_merge(DEFAULT_CONFIG, user_cfg)
    CFG-->>Boot: 已注入 _base_dir 的配置
    Boot->>Scanner: scan_directory(inbox_dir)
    Scanner->>Merge: 全局 defaults → 各级公共配置 → 自动封面 → 视频配置
    Merge-->>Scanner: ScannedAsset.meta
    Scanner->>Task: build_task_for_platform(asset, platform, account, cfg)
    Task-->>Scanner: {platform, account, video_path, cover_path, title, description, tags, extra}
```

**图表来源**
- [publisher/config.py:29-107](file://publisher/config.py#L29-L107)
- [publisher/scanner.py:201-336](file://publisher/scanner.py#L201-L336)

**章节来源**
- [publisher/config.py:1-107](file://publisher/config.py#L1-L107)
- [publisher/scanner.py:201-336](file://publisher/scanner.py#L201-L336)

## 详细组件分析

### 1. 四级配置继承体系

配置按下列优先级**自顶向下**叠加（后者覆盖前者）：

1. 全局 `config.yaml` 的 `defaults`
2. 上级目录公共配置（如 `inbox/common.yaml`）
3. 下级/所在目录公共配置（如 `inbox/系列A/公共配置.yaml`）
4. 视频专属配置（`video.yaml` 或 `<视频同名>.yaml`；单视频目录也兼容 `meta.yaml` / `metadata.yaml`）

所有封面相对路径均相对于**声明它的那个 yaml 所在目录**解析，支持跨层继承。

```mermaid
flowchart TD
    L1["第1层：全局 defaults（config.yaml）"] --> L2["第2层：上级目录公共配置"]
    L2 --> L3["第3层：当前/下级目录公共配置"]
    L3 --> L4["第4层：视频专属配置"]
    L4 --> AutoCover["自动发现通用封面"]
    AutoCover --> TitleFill["标题/简介占位符替换"]
    TitleFill --> FinalMeta["最终 meta"]
```

**图表来源**
- [publisher/scanner.py:201-310](file://publisher/scanner.py#L201-L310)

### 2. 深合并算法（_deep_merge 与 _merge_layer）

程序存在两套合并逻辑，分工不同：

- **配置级深合并** `_deep_merge(base, override)`：遍历覆盖字典的键值对，若两者都是字典则递归合并；否则用 `override` 的值**就地覆盖**。此外，当用户显式提供 `accounts` 时，`load_config()` 会用用户的 `accounts` 完全替换默认示例账号集合。
- **元数据级浅层合并** `_merge_layer(base, over)`：这是公共配置与视频配置之间的实际合并函数，遵循四条规则：

  1. **`tags` 追加去重**：若目标键是 `tags` 且两边都是列表，则将新标签逐一追加到末尾，跳过已存在的元素，实现有序去重。
  2. **子字典递归合并**：若值为字典且 base 对应项也是字典，则递归进入 `_merge_layer(base[k], v)`。
  3. **封面键置空清除**：若键属于 `COVER_KEYS`（`cover`、`cover_43`、`cover_169`、`cover_34`）且值为 `null` 或空串 `""`，则从 base 中**删除**该项——这相当于“清空上级覆盖”。
  4. **其余字段就近覆盖**：使用 `copy.deepcopy(v)` 写入，避免引用共享。

```mermaid
flowchart TD
    Start(["_merge_layer(base, over)"]) --> IterKeys["遍历 over 的每一项 (k, v)"]
    IterKeys --> IsTags{"k == tags 且均为列表？"}
    IsTags -->|是| AppendDup["合并后去重追加"]
    IsTags -->|否| IsDict{"v 与 base[k] 均为 dict？"}
    IsDict -->|是| Recurse["_merge_layer(base[k], v) 递归"]
    IsDict -->|否| IsCover{"k 属于 COVER_KEYS 且 v 为空？"}
    IsCover -->|是| PopKey["base.pop(k) 清除该键"]
    IsCover -->|否| SetValue["base[k] = copy.deepcopy(v)"]
    AppendDup --> End(["返回 base"])
    Recurse --> End
    PopKey --> End
    SetValue --> End
```

**图表来源**
- [publisher/scanner.py:100-116](file://publisher/scanner.py#L100-L116)
- [publisher/config.py:52-63](file://publisher/config.py#L52-L63)

**章节来源**
- [publisher/scanner.py:100-116](file://publisher/scanner.py#L100-L116)
- [publisher/config.py:52-63](file://publisher/config.py#L52-L63)

### 3. 公共配置文件名白名单 COMMON_FILENAMES

扫描器在每个目录查找公共配置时，按以下顺序匹配（首个命中即采用，缓存于 `common_cache`）：

| 序号 | 文件名 |
|---|---|
| 1 | `common.yaml` |
| 2 | `common.yml` |
| 3 | `common.json` |
| 4 | `公共配置.yaml` |
| 5 | `公共配置.yml` |
| 6 | `公共配置.json` |
| 7 | `_common.yaml` |
| 8 | `_common.yml` |
| 9 | `default.yaml` |
| 10 | `defaults.yaml` |

**重要约定**：像 `文案配置示例.yaml`、`public-config.yaml` 这类名字**不会**被自动识别为公共配置，必须手动改名为上述白名单之一。新增命名需在常量 `COMMON_FILENAMES` 中显式加入。

### 4. .yml / .json 别名兼容说明

- 侧车文件后缀允许 `.yaml`、`.yml`、`.json`（见 `SIDECAR_EXTS`），扫描器会以该后缀分派解析器：`.json` 走 `json.loads()`，其余走 `yaml.safe_load()`。
- 封面通用文件名存在多重别名：

  | 标准键 | 支持的通用文件名前缀 |
  |---|---|
  | `cover` | `cover`、`thumb`、`thumbnail` |
  | `cover_43` | `cover_43`、`cover_4x3`、`cover_4_3` |
  | `cover_34` | `cover_34`、`cover_3x4`、`cover_3_4` |
  | `cover_169` | `cover_169`、`cover_16x9`、`cover_16_9` |

  扩展名支持 `.jpg`、`.jpeg`、`.png`、`.webp`。例如目录内放 `cover.png`、`cover_4x3.jpg`、`cover_16x9.webp` 即可触发自动识别。

**章节来源**
- [publisher/scanner.py:1-30](file://publisher/scanner.py#L1-L30)
- [publisher/scanner.py:60-100](file://publisher/scanner.py#L60-L100)

### 5. 封面路径解析与警告机制

封面值可以是绝对路径或相对路径。`_resolve_cover_refs()` 会将相对路径补全为 `<base_folder>/<val>` 的绝对路径；若文件不存在，则在 warnings 中记录一条告警并丢弃该项，回退沿用上级或自动封面。警告文本形如：

> `公共配置 <name> 指定的封面不存在: <val>（该项已忽略，沿用上级或自动封面）`

若扫描过程中既没有匹配的 `cover`，也没有任何平台专属 `cover`，则会追加告警：

> `未找到匹配封面（将依赖平台自动截帧）`

**章节来源**
- [publisher/scanner.py:118-148](file://publisher/scanner.py#L118-L148)
- [publisher/scanner.py:298-310](file://publisher/scanner.py#L298-L310)

### 6. 完整示例片段

#### 全局根配置（config.yaml）

请参考 [config.yaml](file://config.yaml)，其结构示例为：`inbox_dir`、`scan_recursive`、`plugin_dirs`、`browser.channel/headless/mode`、`queue.max_attempts/retry_delay_seconds/workers/login_check_interval`、`accounts.<name>.platform`、`defaults.platforms.<platform>.*`。

#### 公共配置模板

请参考 [inbox/公共配置示例.yaml](file://inbox/公共配置示例.yaml)，其中展示了 `title` 占位符（`{dir}`、`{parent}`、`{stem}`、`{n}`、`{nn}`）、`description`、`tags`、`cover`、`cover_43`、`cover_34`、`platforms.douyin` / `platforms.bilibili`（含 `copyright`、`declaration`、`category`）等字段，以及纯图片自动识别约定。

#### 视频专属配置

请参考 [inbox/2026-12-25/sample_5s.yaml](file://inbox/2026-12-25/sample_5s.yaml)，演示了 `title`、`description`、`tags`、`cover` 以及 `platforms.douyin.cover_43` / `cover_34` 和 `platforms.bilibili.copyright`、`cover_43` 的写法。

### 7. 占位符替换与标题兜底

标题与简介支持占位符替换：

| 占位符 | 含义 |
|---|---|
| `{dir}` | 所在目录名 |
| `{parent}` | 上级目录名 |
| `{stem}` | 视频文件名（不含扩展名） |
| `{n}` | 目录内第几个视频 |
| `{nn}` | 两位序号 |

若最终 `meta.title` 仍为空，则程序使用视频 stem 作为标题（当 stem 属于 `video`/`default`/`untitled` 等通用词时改用所在目录名）。

**章节来源**
- [publisher/scanner.py:150-166](file://publisher/scanner.py#L150-L166)
- [publisher/scanner.py:312-320](file://publisher/scanner.py#L312-L320)

## 依赖分析

配置模块之间依赖关系清晰，不存在循环依赖：

```mermaid
graph LR
    A["config.yaml"] --> C["publisher/config.py"]
    B["公共配置 *.yaml/*.yml/*.json"] --> D["publisher/scanner.py"]
    E["视频专属 *.yaml/*.yml/*.json"] --> D
    C --> D
    D --> F["ScannedAsset.meta"]
    F --> G["build_task_for_platform()"]
```

**图表来源**
- [publisher/config.py:1-107](file://publisher/config.py#L1-L107)
- [publisher/scanner.py:1-336](file://publisher/scanner.py#L1-L336)

**章节来源**
- [publisher/config.py:1-107](file://publisher/config.py#L1-L107)
- [publisher/scanner.py:1-336](file://publisher/scanner.py#L1-L336)

## 性能注意事项

- **公共配置缓存**：`_common_for()` 使用 `common_cache` 缓存每个目录的公共配置解析结果，避免重复读取与解析同层公共配置。
- **单次扫描聚合**：`scan_directory()` 一次性 rglob/iterdir 收集视频并按父目录统计数量，以减少 I/O。
- **封面快速短路**：`_find_cover()` 先从同名封面快速命中，再回退通用别名匹配，一旦命中即退出。
- **deepcopy 成本**：元数据层使用 `copy.deepcopy(v)` 保证隔离，但仅在非 `tags`/封面置空分支中发生。

[本节提供一般性指导，不直接分析具体源码文件，故无“Section sources”]

## 故障排查指南

### 常见问题与定位方法

| 现象 | 可能原因 | 处理方式 |
|---|---|---|
| 未加载任何公共配置 | 文件名不在 `COMMON_FILENAMES` 白名单内（例如 `文案配置示例.yaml`、`public-config.yaml`） | 重命名为 `common.yaml` / `公共配置.yaml` 等白名单之一 |
| 公共配置被静默忽略 | 文件内容不是合法的 YAML/JSON 对象（顶部注释不被解析成 dict） | 确保文件顶层是字典结构 |
| 出现“指定的封面不存在”告警 | 封面相对路径拼错或文件缺失 | 修正相对路径，或移除该键让系统沿用上级/自动封面 |
| 账号未被识别 | 未在 `accounts` 中声明，或指定了不存在的账号名 | 在 `accounts` 中添加对应账号；若通过 `resolve_account_for_platform()` 指定，请确保账号名存在且平台匹配 |
| 提示“账号属于平台 X，不能用于 Y” | 账号的 `platform` 与目标平台不一致 | 调整账号分组或使用正确平台的账号 |
| 标题未按预期生成 | 占位符书写错误或目录结构与占位符不符 | 检查 `{dir}`/`{parent}`/`{stem}`/`{n}`/`{nn}` 的实际取值 |
| 双端都报“未找到匹配封面” | 未提供任何 cover 且平台也未启用自动截帧 | 补充封面文件或开启平台截帧 |

### 关键异常路径

- `resolve_account_for_platform()` 在账号不存在时抛出 `KeyError("配置中不存在账号 '...'，已有账号: [...]")`；平台不匹配时抛出 `ValueError("账号 '...' 属于平台 X，不能用于 Y")`。
- 配置解析异常（`_read_sidecar` / `_merge_layer` 外部）会被捕获并转为 warnings 记录在 `ScannedAsset.warnings` 中，不会中断扫描。
- `_resolve_cover_refs()` 会对每个封面键做存在性校验，不存在时记录告警并丢弃。

**章节来源**
- [publisher/config.py:96-107](file://publisher/config.py#L96-L107)
- [publisher/scanner.py:100-148](file://publisher/scanner.py#L100-L148)
- [publisher/scanner.py:201-310](file://publisher/scanner.py#L201-L310)

## 结论

本配置参考覆盖了从全局 `config.yaml` 到每视频级侧车文件的完整四级继承体系。核心要点回顾：

1. **顶层键**均有明确默认值，用户仅需覆盖差异部分；
2. **platforms.defaults** 中 `douyin.declaration` 与 `bilibili.copyright/source/declaration/category/tags` 的取值语义已逐项列出；
3. **账号分组**通过 `accounts.<name>.platform` 表达，profile 路径固定为 `<_base_dir>/data/profiles/<platform>/<account>`，并由 `user_data_dir` 覆盖；
4. **合并算法**上：普通字段就近覆盖、`tags` 追加去重、封面键置空即清除上级值；
5. **公共配置名白名单**仅限 `COMMON_FILENAMES` 所列十项，新命名需显式加入；
6. **`.yml` / `.json` 与多种通用封面文件名别名**均已支持，方便灵活组织素材。

遵循以上约定，即可稳定地实现跨平台、细粒度的发布配置管理。

[本节为总结性内容，不直接分析具体源码文件，故无“Section sources”]