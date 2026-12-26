# CLI 命令参考

<cite>
**本文档引用的文件**   
- [publisher/__main__.py](file://publisher/__main__.py)
- [publisher/cli.py](file://publisher/cli.py)
- [publisher/config.py](file://publisher/config.py)
- [publisher/queue.py](file://publisher/queue.py)
- [publisher/models.py](file://publisher/models.py)
- [publisher/scanner.py](file://publisher/scanner.py)
- [plugins/_common.py](file://plugins/_common.py)
- [plugins/bilibili/plugin.py](file://plugins/bilibili/plugin.py)
- [plugins/douyin/plugin.py](file://plugins/douyin/plugin.py)
- [publisher/web/app.py](file://publisher/web/app.py)
- [config.yaml](file://config.yaml)
- [pyproject.toml](file://pyproject.toml)
</cite>

## 目录

1. [概述](#概述)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [子命令详解](#子命令详解)
6. [依赖关系分析](#依赖关系分析)
7. [性能与并发特性](#性能与并发特性)
8. [故障排查指南](#故障排查指南)
9. [完整工作流示例](#完整工作流示例)
10. [结语](#结语)

## 概述

`video-publisher` 提供基于插件的视频与封面自动发布能力，目前支持抖音与 B 站。其命令行入口通过 `python -m publisher <sub>` 启动：模块主程序 `publisher/__main__.py` 导入 `publisher.cli.main()`，解析参数后加载配置并调用对应子命令函数；所有命令返回的整数状态码会通过 `SystemExit` 传递到外层，因此可直接判断是否执行成功。

CLI 的职责边界是“编排”而非“发布”：它负责识别账号、解析素材、构建任务、入队或消费队列；真正点击上传页面的动作由平台插件在浏览器中完成。这一分层使脚本本身可以安全地预览整个发布流程，而不会误发内容。

## 项目结构

CLI 相关代码集中在 `publisher` 包内，其中命令行与参数定义位于 `cli.py`；配置合并、账号解析与档案目录计算位于 `config.py`；本地任务队列位于 `queue.py`；扫描器与资源模型位于 `scanner.py` 与 `models.py`。平台插件位于 `plugins/`，Web 监控服务位于 `publisher/web/`。

```mermaid
graph TB
    MainModule["publisher/__main__.py<br/>转发入口"] --> CliMain["publisher/cli.py<br/>参数解析与命令调度"]
    CliMain --> Config["publisher/config.py<br/>配置合并与账号解析"]
    CliMain --> Plugins["plugins/<platform>/plugin.py<br/>平台登录与发布"]
    CliMain --> Queue["publisher/queue.py<br/>SQLite 任务队列"]
    CliMain --> Scanner["publisher/scanner.py<br/>素材扫描与文案装配"]
    CliMain --> Models["publisher/models.py<br/>任务数据结构"]
    CliMain --> Web["publisher/web/app.py<br/>Web 控制台"]
```

**图表来源**
- [publisher/__main__.py:1-4](file://publisher/__main__.py#L1-L4)
- [publisher/cli.py:1-447](file://publisher/cli.py#L1-L447)
- [publisher/config.py:1-107](file://publisher/config.py#L1-L107)
- [publisher/queue.py:1-247](file://publisher/queue.py#L1-L247)
- [publisher/scanner.py:1-336](file://publisher/scanner.py#L1-L336)
- [publisher/models.py:1-48](file://publisher/models.py#L1-L48)
- [publisher/web/app.py](file://publisher/web/app.py)

**本节来源**
- [publisher/__main__.py:1-4](file://publisher/__main__.py#L1-L4)
- [publisher/cli.py:1-40](file://publisher/cli.py#L1-L40)
- [pyproject.toml:1-19](file://pyproject.toml#L1-L19)

## 核心组件

| 组件 | 职责 | 关键行为 |
|---|---|---|
| 命令行入口 | 将 `python -m publisher` 转为 CLI 主函数 | 重新配置标准输出编码以改善 Windows 中文显示，解析参数后抛出 `SystemExit` |
| 配置系统 | 读取用户 `config.yaml` 并与内置默认值合并 | 覆盖 `inbox_dir`、`scan_recursive`、`browser`、`queue`、`accounts`、`defaults`；记录配置文件绝对路径与基础目录 |
| 账号选择器 | 按平台、账号名或全部账号筛选目标 | `login`、`check`、`scan`、`add`、`plugins` 共享同一筛选逻辑 |
| 任务队列 | 用 SQLite 持久化任务与状态 | 失败重试、幂等检查、尝试次数限制、运行期锁保护 |
| 扫描器 | 从目录发现视频、同名封面、侧车文案与公共配置 | 支持相对封面引用、占位符替换、标签去重与多层合并 |
| 数据模型 | 描述待发布任务、结果与运行时选项 | `PublishTask` 含平台、账号、视频、封面、标题、标签、额外参数与演练标记 |

**本节来源**
- [publisher/cli.py:1-40](file://publisher/cli.py#L1-L40)
- [publisher/config.py:11-107](file://publisher/config.py#L11-L107)
- [publisher/queue.py:24-247](file://publisher/queue.py#L24-L247)
- [publisher/scanner.py:20-336](file://publisher/scanner.py#L20-L336)
- [publisher/models.py:5-48](file://publisher/models.py#L5-L48)

## 架构总览

CLI 的执行链路可分为四层：入口层负责转发动作；参数与配置层负责合并设置与账号范围；扫描与构建层负责生成发布任务；执行层则把任务写队列或直接交给 Worker 与平台插件。

```mermaid
flowchart TD
    Shell["终端执行 python -m publisher"] --> EntryPoint["__main__.py 转发"]
    EntryPoint --> Parser["cli.build_parser 解析参数"]
    Parser --> Command{"选择子命令"}
    Command --> Init["init：写入默认配置并创建 inbox / data"]
    Command --> PluginsCmd["plugins：枚举已加载平台插件"]
    Command --> Login["login：有头浏览器扫码保存登录态"]
    Command --> Check["check：无头浏览器校验 Cookie"]
    Command --> Scan["scan：扫描素材并可选入队"]
    Command --> Run["run：消费队列，逐条驱动插件"]
    Command --> Status["status：读取队列统计与明细"]
    Command --> Web["web：启动 FastAPI + Uvicorn 控制台"]
    Scan --> Enqueue["queue.enqueue 写入 SQLite"]
    Run --> Claim["queue.claim_next 抢占下一个任务"]
    Claim --> Worker["Worker 分发至 PlatformPlugin"]
    Worker --> Browser["persistent_context 管理浏览器生命周期"]
    Browser --> Plugin["platform plugin.login / publish"]
```

**图表来源**
- [publisher/__main__.py:1-4](file://publisher/__main__.py#L1-L4)
- [publisher/cli.py:167-447](file://publisher/cli.py#L167-L447)
- [publisher/config.py:37-107](file://publisher/config.py#L37-L107)
- [publisher/queue.py:48-247](file://publisher/queue.py#L48-L247)
- [publisher/scanner.py:186-336](file://publisher/scanner.py#L186-L336)

## 子命令详解

以下表格先给出命令清单，再分别展开参数、用法、输出与返回值。

### 命令总览

| 子命令 | 主要用途 | 是否需要账号登录 | 是否读写队列 |
|---|---|---:|---:|
| `init` | 生成 `config.yaml` 并创建 `inbox`、`data` | 否 | 否 |
| `plugins` | 查看已发现插件及其上传页 | 否 | 否 |
| `login` | 打开真实浏览器扫码，保存 Cookie 档案 | 是 | 否 |
| `check` | 检测账号当前登录态是否有效 | 是 | 否 |
| `scan` | 扫描 `inbox`，预览并可选写入队列 | 否 | 可选 |
| `add` | 向队列添加单个视频任务 | 否 | 是 |
| `run` | 持续或单次消费队列执行发布 | 否 | 是 |
| `status` | 查看任务状态、链接与失败原因 | 否 | 只读 |
| `retry` | 重试失败任务 | 否 | 是 |
| `cancel` | 取消尚未执行的 `pending` 任务 | 否 | 是 |
| `web` | 启动本机 Web 工作台 | 否 | 间接读取队列 |

#### 通用参数

`init` 以外的命令均会加载 `config.yaml`，但部分参数由各子命令独立注册：

| 参数 | 位置 | 含义 |
|---|---|---|
| `--config` | 根级 | 指定配置文件路径；未指定时默认 `config.yaml` |
| `--plugin-dir` | 根级 | 追加额外插件目录，可多次使用 |
| `--account` | `login`、`check`、`scan`、`add` | 限定具体账号；必须存在于 `accounts` 且平台匹配 |
| `--platform` | `login`、`check`、`add` | 限定平台，如 `douyin` 或 `bilibili` |
| `--port` | `web` | Web 监听端口，默认 `8765` |
| `--host` | `web` | Web 监听地址，默认 `127.0.0.1` |
| `--open` | `web` | 自动在默认浏览器中打开控制台 |
| `--timeout` | `login` | 扫码超时秒数，默认 `300` |

**本节来源**
- [publisher/cli.py:167-447](file://publisher/cli.py#L167-L447)
- [publisher/config.py:11-36](file://publisher/config.py#L11-L36)

### `init`

初始化配置文件与基础目录。

**典型用法**

```powershell
python -m publisher init
python -m publisher init --force
python -m publisher init --config my_config.yaml
```

**参数**

| 参数 | 类型 | 默认值 | 含义 |
|---|---:|---:|---|
| `--config` | 字符串 | 无 | 若为空，则使用默认的 `config.yaml` 路径 |
| `--force` | 开关 | 关闭 | 覆盖已存在的配置文件 |

**执行逻辑**

```mermaid
flowchart TD
    Start(["进入 cmd_init"]) --> Locate["确定配置文件路径"]
    Locate --> Exists{"文件是否存在？"}
    Exists -->|"是且未强制"| SkipWrite["仅提示已存在，不覆盖"]
    Exists -->|"否或已强制"| WriteDefault["写出 YAML 默认配置"]
    WriteDefault --> BaseDir["定位配置文件所在目录"]
    SkipWrite --> BaseDir
    BaseDir --> CreateInbox["创建 inbox"]
    CreateInbox --> CreateDataScreenshots["创建 data/screenshots"]
    CreateDataScreenshots --> CreateDataLogs["创建 data/logs"]
    CreateDataLogs --> PrintGuide["打印下一步指引"]
    PrintGuide --> ReturnZero(["返回 0"])
```

**图表来源**
- [publisher/cli.py:35-61](file://publisher/cli.py#L35-L61)

**输出说明**

- 配置文件已存在时打印该路径，并跳过写入。
- 新建配置文件后打印生成的绝对路径。
- 始终创建 `inbox`、`data/screenshots` 与 `data/logs` 目录。
- 末尾给出 `login` → 放入 `inbox` → `scan --enqueue` → `run` 的流程指引。

**返回值**

- 成功始终返回 `0`。
- 若父目录创建失败，异常会向上传播并由 Python 报告。

**安全要点**

`init` 不会删除既有文件或修改既有 `config.yaml` 中的现有字段，除非显式传入 `--force`，此时整份默认配置会被覆写。

**本节来源**
- [publisher/cli.py:35-61](file://publisher/cli.py#L35-L61)
- [publisher/config.py:11-36](file://publisher/config.py#L11-L36)

### `plugins`

列出已发现的平台插件。

**典型用法**

```powershell
python -m publisher plugins
python -m publisher plugins --plugin-dir custom_plugins
```

**参数**

| 参数 | 含义 |
|---|---|
| `--plugin-dir` | 从根级继承，追加额外插件查找目录 |

**执行逻辑**

```mermaid
flowchart TD
    Start(["进入 cmd_plugins"]) --> ResolveDirs["合并默认插件目录与 --plugin-dir"]
    ResolveDirs --> Discover["discover_plugins 扫描 pyproject 与扩展目录"]
    Discover --> PrintCount["打印插件数量"]
    PrintCount --> Iterate{"遍历每个插件"}
    Iterate -->|"为每个插件" "打印名称、展示名与上传页 URL"
    Iterate --> End(["返回 0"])
```

**图表来源**
- [publisher/cli.py:64-71](file://publisher/cli.py#L64-L71)

**输出说明**

- 第一行报告发现的插件总数。
- 后续每行包含短名称、人类可读展示名与上传页面地址。
- 平台插件通过入口点声明及自定义插件目录共同发现。

**返回值**

- 成功返回 `0`。
- 即使某个插件目录不可读，其余插件仍应被列出。

**本节来源**
- [publisher/cli.py:64-71](file://publisher/cli.py#L64-L71)
- [plugins/bilibili/plugin.py](file://plugins/bilibili/plugin.py)
- [plugins/douyin/plugin.py](file://plugins/douyin/plugin.py)
- [plugins/_common.py](file://plugins/_common.py)
- [pyproject.toml:15-19](file://pyproject.toml#L15-L19)

### `login`

使用有头浏览器扫码并保存登录态。

**典型用法**

```powershell
python -m publisher login --all
python -m publisher login --platform douyin --account douyin_main
python -m publisher login --timeout 600
```

**参数**

| 参数 | 类型 | 默认值 | 含义 |
|---|---:|---:|---|
| `--platform` | 字符串 | 无 | 只登录指定平台的所有账号 |
| `--account` | 字符串 | 无 | 只登录指定账号 |
| `--all` | 开关 | 关闭 | 忽略账号过滤，登录所有账号 |
| `--timeout` | 整数 | `300` | 扫码等待超时秒数 |

**执行逻辑**

```mermaid
sequenceDiagram
    participant User as "用户终端"
    participant CLI as "cmd_login"
    participant Plugins as "平台插件"
    participant Browser as "persistent_context"
    participant Storage as "profile 存储目录"

    User->>CLI: 解析 --all / --platform / --account
    CLI->>CLI: _iter_target_accounts 筛选账号
    alt 没有匹配账号
        CLI-->>User: 提示 accounts 配置问题并返回 1
    else 找到目标账号
        CLI->>Browser: 以非 headless 模式建立上下文
        Browser-->>CLI: 可用浏览器上下文
        CLI->>Plugins: platform.login(context, page, timeout)
        Plugins-->>CLI: 登录成功或失败
        alt 登录成功
            CLI->>Storage: 导出 storage_state.json
        else 登录失败
            CLI->>CLI: 累计失败码
        end
        Browser-->>CLI: 清理上下文
    end
    CLI-->>User: 返回 0 或 1
```

**图表来源**
- [publisher/cli.py:89-124](file://publisher/cli.py#L89-L124)
- [publisher/config.py:79-87](file://publisher/config.py#L79-L87)

**输出说明**

- 打印将要使用的平台、账号名与浏览器档案目录。
- 每个目标账号打印分隔标题。
- 登录成功时尝试把浏览器的会话状态导出到 `data/profiles/<platform>/<name>/<name>.storage_state.json`。
- 导出失败不会中断流程，而是忽略异常继续处理其他账号。
- 失败时会在循环内将最终状态码置为 `1`。

**返回值**

- `0`：所有目标账号均登录成功。
- `1`：存在未匹配账号、插件缺失或至少一次登录失败。
- 若无账号命中，直接返回 `1`。

**登录档案存放位置**

当账号配置未显式指定 `user_data_dir` 时，默认目录为 `<config.yaml 所在目录>/data/profiles/<platform>/<account>`。显式指定 `user_data_dir` 时，会从基础目录解析该绝对或相对路径。

**安全要点**

默认以 `headless=False` 启动浏览器，便于人工扫码并观察风控弹窗；同时优先使用本机 Chrome，以减少 Playwright Chromium 的差异性。Cookie 以 JSON 形式保存在受控的 profiles 目录下，而非全局浏览器缓存。

**本节来源**
- [publisher/cli.py:89-124](file://publisher/cli.py#L89-L124)
- [publisher/config.py:79-87](file://publisher/config.py#L79-L87)

### `check`

检查账号当前 Cookie 的登录态是否仍然有效。

**典型用法**

```powershell
python -m publisher check
python -m publisher check --platform bilibili
python -m publisher check --account douyin_main
```

**参数**

| 参数 | 含义 |
|---|---|
| `--platform` | 限定平台 |
| `--account` | 限定账号 |

**执行逻辑**

```mermaid
flowchart TD
    Start(["进入 cmd_check"]) --> Targets["根据平台和账号筛选目标"]
    Targets --> Missing{"是否有目标？"}
    Missing -->|"否"| Fail["打印提示并返回 1"]
    Missing -->|"是"| Loop["遍历每个账号"]
    Loop --> Resolve["解析平台与插件"]
    Resolve --> Unknown{"插件存在？"}
    Unknown -->|"否"| MarkFail["标记返回码 1 并继续"]
    Unknown -->|"是"| OpenHeadless["以 headless=True 重建上下文"]
    OpenHeadless --> CallPlugin["调用插件 is_logged_in"]
    CallPlugin --> PrintStatus["打印已登录或未登录提示"]
    PrintStatus --> Next{"还有目标？"}
    Next -->|"是"| Loop
    Next -->|"否"| Exit["按失败次数返回 1 或 0"]
    MarkFail --> Next
```

**图表来源**
- [publisher/cli.py:127-159](file://publisher/cli.py#L127-L159)

**输出说明**

- 若无匹配账号，打印提示并返回 `1`。
- 对每个账号输出括号内的平台信息，以及明确的状态结论。
- 若未登录，提示执行 `login --account <name>` 恢复会话。

**返回值**

- `0`：所有目标账号均处于“已登录”状态。
- `1`：没有目标账号，或缺少插件，或任一账号登录态失效。

**本节来源**
- [publisher/cli.py:127-159](file://publisher/cli.py#L127-L159)

### `scan`

扫描素材目录，装配标题、封面与文案，并可选择写入本地任务队列。

**典型用法**

```powershell
python -m publisher scan
python -m publisher scan --enqueue
python -m publisher scan --no-recursive --enqueue
python -m publisher scan --platforms douyin,bilibili --title '统一标题'
python -m publisher scan --tag 日常 --tag 旅行
```

**参数**

| 参数 | 类型 | 默认值 | 含义 |
|---|---:|---:|---|
| `directory` | 位置参数 | `config` 中的 `inbox_dir` | 素材扫描目录 |
| `--platforms` | 字符串 | 所有账号对应的平台集合 | 逗号分隔目标平台 |
| `--account` | 字符串 | 无 | 指定账号名 |
| `--enqueue` | 开关 | 关闭 | 把扫描结果写入队列 |
| `--dry-run` | 开关 | 关闭 | 构建演练任务，标记为不真正发布 |
| `--recursive` | 开关 | 无 | 覆盖 `scan_recursive`，启用递归 |
| `--no-recursive` | 开关 | 无 | 关闭递归扫描 |
| `--title` | 字符串 | 无 | 统一覆盖标题 |
| `--tag` | 列表 | 空 | 追加多个标签，重复项会去重 |
| `--force` | 开关 | 关闭 | 强制入队相同视频 |

**扫描决策流程**

```mermaid
flowchart TD
    Start(["进入 cmd_scan"]) --> ResolveDir["解析扫描目录"]
    ResolveDir --> Recurse["决定递归策略"]
    Recurse --> FindAssets["scan_directory 收集视频与文案"]
    FindAssets --> Empty{"是否找到任何视频？"}
    Empty -->|"否"| NoAsset["打印无视频并返回 0"]
    Empty -->|"是"| Platforms["确定目标平台列表"]
    Platforms --> QueueOpen{"--enqueue 是否开启？"}
    QueueOpen -->|"否"| Preview["逐个预览装配结果"]
    QueueOpen -->|"是"| BuildQueue["打开 TaskQueue"]
    BuildQueue --> ForEach{"遍历每个资产与平台"}
    ForEach --> ResolveAccount["解析平台账号"]
    ResolveAccount --> BuildTask["build_task_for_platform"]
    BuildTask --> Skipped{"built.skip？"}
    Skipped -->|"是"| Skip["提示已在配置中禁用并跳过"]
    Skipped -->|"否"| Print["打印标题、封面、标签与额外参数"]
    Print --> ShouldEnq{"需要入队？"}
    ShouldEnq -->|"否"| ForEach
    ShouldEnq -->|"是"| Dedup["has_active 幂等检查"]
    Dedup --> Force{"--force？"}
    Force -->|"否且已存在"| SkipQueue["跳过重复视频"]
    Force -->|"否且不重复"| Enq["enqueue 并打印队列编号"]
    Force -->|"是"| Enq
    Enq --> Count["累计新入队计数"]
    Count --> ForEach
    Preview --> FinalMessage("打印预览提示")
    SkipQueue --> ForEach
    ForEach --> CloseQ{"关闭队列"}
    CloseQ --> Done(["返回 0"])
```

**图表来源**
- [publisher/cli.py:162-200](file://publisher/cli.py#L162-L200)
- [publisher/cli.py:167-180](file://publisher/cli.py#L167-L180)

**输出说明**

- 未扫描到视频时打印目录信息并返回 `0`。
- 每个视频打印视频路径、低优先级到高优先级的配置来源顺序。
- 扫描警告以 `!` 前缀单独输出，不视为错误。
- 每个平台的装配结果包含平台、账号、标题、封面、标签与额外参数。
- 启用 `--enqueue` 时，还会打印任务编号、模式与新入队总数。
- 未启用 `--enqueue` 时会明确提示这是预览模式。

**返回值**

- 成功返回 `0`，包括没有视频的场景。
- 实际发布结果不由 `scan` 判定，因此它不用于表达发布成败。

**幂等保护**

`scan --enqueue` 在未使用 `--force` 时，会检查队列中同平台、同账号、同视频的 `pending`、`running` 与 `success` 状态；已有记录则跳过。这避免网络抖动导致重复排队。

**本节来源**
- [publisher/cli.py:162-200](file://publisher/cli.py#L162-L200)
- [publisher/queue.py:119-132](file://publisher/queue.py#L119-L132)
- [publisher/scanner.py:186-336](file://publisher/scanner.py#L186-L336)
- [publisher/models.py:5-27](file://publisher/models.py#L5-L27)

### `run`

消费任务队列并驱动平台插件执行发布。

**典型用法**

```powershell
python -m publisher run
python -m publisher run --once
python -m publisher run --workers 2 --interval 10
python -m publisher run --dry-run --hold 30
```

**参数**

| 参数 | 类型 | 默认值 | 含义 |
|---|---:|---:|---|
| `--once` | 开关 | 关闭 | 执行一轮后立即退出 |
| `--interval` | 浮点 | `5.0` | 守护模式下空闲轮询间隔秒数 |
| `--workers` | 整数 | `0`，退化为配置 | 并发工作线程数 |
| `--headless` | 开关 | 无 | 覆盖浏览器无头行为 |
| `--dry-run` | 开关 | 无 | 强制覆盖任务标记为纯演练 |
| `--real` | 开关 | 无 | 覆盖任务标记为正式释放 |
| `--hold` | 浮点 | `0.0` | dry-run 完成后保留浏览器窗口供核对 |

**执行时序**

```mermaid
sequenceDiagram
    participant User as "用户终端"
    participant CLI as "cmd_run"
    participant Queue as "TaskQueue"
    participant Worker as "Worker"
    participant Plugin as "PlatformPlugin"

    User->>CLI: 传入 run 参数
    CLI->>Queue: 打开 data/queue.db
    CLI->>Queue: counts() 打印当前状态
    alt 指定 --once
        CLI->>Worker: run_once()
        Worker->>Plugin: 认领并处理一个任务
        Plugin-->>Worker: success 或 failure
        Worker-->>CLI: 本轮处理数量
        CLI-->>User: 显示新一轮后的队列计数
    else 常规守护
        CLI->>Worker: run_forever(interval)
        Worker->>Queue: claim_next()
        Worker->>Plugin: 上传流程
        Worker->>Queue: mark_success / mark_failure
        Note over Worker: Ctrl+C 触发收尾
    end
    CLI->>Queue: close()
```

**图表来源**
- [publisher/cli.py:212-246](file://publisher/cli.py#L212-L246)
- [publisher/queue.py:134-247](file://publisher/queue.py#L134-L247)

**输出说明**

- 先打印当前队列计数或“空”。
- 非一次性模式下提示 worker 数、轮询间隔及 Ctrl+C 停止方式。
- 一次性模式打印本轮处理的任务数与结束计数。
- Ctrl+C 会打印收到信号并开始收尾。

**返回值**

- `run` 的主函数主体未显式返回数值；正常结束时通过 `finally` 关闭队列。
- 实际任务进度应由 `status` 查询，而不是由 `run` 的进程退出码直接表示。

**本节来源**
- [publisher/cli.py:212-246](file://publisher/cli.py#L212-L246)
- [publisher/queue.py:119-247](file://publisher/queue.py#L119-L247)

### `status`

查看任务统计、最近任务、成功链接与失败原因。

**典型用法**

```powershell
python -m publisher status
python -m publisher status --limit 50
python -m publisher status --status failed
```

**参数**

| 参数 | 类型 | 默认值 | 含义 |
|---|---:|---:|---|
| `--limit` | 整数 | `20` | 最多打印任务条数 |
| `--status` | 枚举 | 无 | 按 `VALID_STATUSES` 过滤 |

**输出格式**

- 首行打印当前状态分组计数。
- 每条任务打印编号、状态、平台/账号、模式、标题、尝试次数与创建时间。
- 当任务处于 `failed`、`running` 或 `pending` 且存在错误信息时，打印截断后的错误原因。
- 成功任务若带有 `result_url` 或截图，也会一并打印。

**返回值**

- 成功返回 `0`；没有任务时同样返回 `0`。

**有效状态**

| 状态 | 含义 |
|---|---|
| `pending` | 等待调度或重试 |
| `running` | 正在执行 |
| `success` | 已成功 |
| `failed` | 超过最大尝试次数后失败 |
| `canceled` | 被显式取消 |

**本节来源**
- [publisher/cli.py:249-273](file://publisher/cli.py#L249-L273)
- [publisher/queue.py:189-207](file://publisher/queue.py#L189-L207)

### `add`

向队列添加单个视频任务；可选立即执行。

**典型用法**

```powershell
python -m publisher add --video sample.mp4 --platform douyin
python -m publisher add --video a.mp4 --cover a.jpg --title 测试
python -m publisher add --video b.mp4 --extra "{\"copyright\":1,\"category\":\"日常\"}" --now
```

**参数**

| 参数 | 类型 | 默认值 | 含义 |
|---|---:|---:|---|
| `--video` | 必填 | 无 | 视频文件路径 |
| `--cover` | 字符串 | 无 | 封面文件路径 |
| `--title` | 字符串 | 无 | 标题，默认取文件名主干 |
| `--desc` | 字符串 | `""` | 描述 |
| `--tag` | 列表 | 空 | 追加标签 |
| `--platform` | 字符串 | 所有平台 | 逗号分隔目标平台 |
| `--account` | 字符串 | 无 | 指定账号 |
| `--extra` | 字符串 | 无 | JSON 附加参数 |
| `--dry-run` | 开关 | 关闭 | 标记为演练 |
| `--force` | 开关 | 关闭 | 覆盖幂等检查 |
| `--now` | 开关 | 关闭 | 入队后立刻在本进程执行 |
| `--headless` | 开关 | 无 | 传递给 Worker |
| `--hold` | 浮点 | `0.0` | 演练结束后保留窗口时长 |

**返回值**

- 视频不存在时打印路径并返回 `1`。
- 普通新增成功返回 `0`。
- `--now` 模式由 `Worker.run_forever` 控制后续流程，不应依赖它的退出码表示发布结果。

**本节来源**
- [publisher/cli.py:205-246](file://publisher/cli.py#L205-L246)

### `web`

启动本地 Web 工作台用于实时预览与监控。

**典型用法**

```powershell
python -m publisher web --port 8765
python -m publisher web --host 0.0.0.0 --port 8080 --open
```

**参数**

| 参数 | 类型 | 默认值 | 含义 |
|---|---:|---:|---|
| `--host` | 字符串 | `127.0.0.1` | 监听地址 |
| `--port` | 整数 | `8765` | 监听端口 |
| `--open` | 开关 | 关闭 | 启动后自动打开浏览器 |

**行为差异**

- 打印控制台访问地址。
- 若传入 `--open`，在启动服务器之前调用系统浏览器打开该地址。
- 使用 Uvicorn 启动 FastAPI 应用，日志级别为 `info`。
- 端口冲突或服务无法绑定时会由 Uvicorn 抛出异常并终止。

**返回值**

- 正常结束返回 `0`；通常因 Ctrl+C 或服务器绑定失败而提前退出。

**本节来源**
- [publisher/cli.py:297-313](file://publisher/cli.py#L297-L313)

## 依赖关系分析

CLI 通过三个核心子系统组合出完整命令集：配置、插件与队列。

```mermaid
graph LR
    Args["argparse 子命令"] --> Init["cmd_init"]
    Args --> PluginsCmd["cmd_plugins"]
    Args --> Login["cmd_login"]
    Args --> Check["cmd_check"]
    Args --> Scan["cmd_scan"]
    Args --> Add["cmd_add"]
    Args --> Run["cmd_run"]
    Args --> Status["cmd_status"]
    Args --> Retry["cmd_retry"]
    Args --> Cancel["cmd_cancel"]
    Args --> Web["cmd_web"]
    Login --> PlatformLogin["platform.login"]
    Check --> PlatformIsLoggedIn["platform.is_logged_in"]
    Scan --> Scanner["scanner.scan_directory"]
    Scan --> Builder["build_task_for_platform"]
    Add --> QueueEnq["queue.enqueue"]
    Run --> Claim["queue.claim_next"]
    Run --> Worker["worker.Worker"]
    Status --> QueueList["queue.list 与 counts"]
```

**图表来源**
- [publisher/cli.py:64-313](file://publisher/cli.py#L64-L313)
- [publisher/queue.py:119-207](file://publisher/queue.py#L119-L207)
- [publisher/scanner.py:186-336](file://publisher/scanner.py#L186-L336)

### 账号解析依赖

| 命令 | 使用的账号选择方式 |
|---|---|
| `login` | 支持 `--platform`、`--account` 与 `--all` |
| `check` | 支持 `--platform` 与 `--account` |
| `scan` | 支持 `--platforms` 和 `--account`，默认按 `accounts` 中的所有平台生成任务 |
| `add` | 支持 `--platform` 与 `--account` |
| `plugins` | 不依赖账号，只扫描插件目录与入口点 |

**本节来源**
- [publisher/cli.py:74-159](file://publisher/cli.py#L74-L159)
- [publisher/config.py:89-107](file://publisher/config.py#L89-L107)

## 性能与并发特性

| 维度 | 表现 | 建议 |
|---|---|---|
| 数据库引擎 | SQLite + WAL 模式，减少读写竞争 | 多机器发布请改用外部队列 |
| 锁粒度 | 每次操作加 `threading.Lock` | 单进程多 Worker 场景更稳定 |
| 失败重试 | `mark_failure` 在未超 `max_attempts` 时改为 `pending` | 保持 `--interval` 足够大，避免密集重试 |
| 任务抢占 | `claim_next` 使用即时事务并按 id 升序获取 | 保证任务尽量按顺序消费 |
| 回收残留任务 | 连接建立时把遗留 `running` 重置为 `pending` | 异常中断后可重新消费 |
| Worker 并发 | 通过 `--workers` 提升吞吐，同一账号内部串行加锁 | 高风控平台建议保留较少的 `--workers` |
| Web 框架 | FastAPI + Uvicorn | 仅本地调试，不要直接暴露公网 |

[本节不直接分析特定代码行，因此不附来源条目]

## 故障排查指南

| 现象 | 可能原因 | 处理建议 |
|---|---|---|
| `scan` 显示没有视频 | 目录错误、文件名隐藏文件、扩展名不在白名单 | 确认扩展名属于 mp4/mov/m4v/mkv/avi/flv/webm/ts |
| `scan` 只显示默认文案 | 没有找到侧车 YAML/JSON | 在同级目录放置同名 `.yaml` 或 `.json` |
| 封面未生效 | 相对路径不存在，或被上层配置覆盖 | 让封面文件与视频同名，或使用绝对路径 |
| `login` 找不到账号 | `config.yaml` 的 `accounts` 未配置或名字不一致 | 检查 `--account` 是否与键名完全一致 |
| `check` 报未登录 | Cookie 过期或档案目录不同 | 重新 `login` 并确保 profile 目录不变 |
| `scan --enqueue` 没有新编号 | 已有 pending/running/success 记录 | 加入 `--force` 或先 `cancel` 旧任务 |
| `run` 收不到任务 | `next_run_at` 延迟、`status` 被锁定、Worker 未启动 | 用 `status --status pending` 检查并重启 `run` |
| 任务反复失败 | 网络、验证码、Cookie 或表单字段缺失 | 查看失败行的错误信息与截图路径 |
| 浏览器一直停留 | `--hold` 设置较长或 `--dry-run` 模式 | 调整 `--hold` 或直接 Ctrl+C 收尾 |
| Web 控制台打不开 | 端口占用或 host 受限 | 更换 `--port`，必要时放宽 `--host` 并自行做反向代理 |

**本节来源**
- [publisher/queue.py:48-207](file://publisher/queue.py#L48-L207)
- [publisher/cli.py:249-295](file://publisher/cli.py#L249-L295)
- [publisher/config.py:56-87](file://publisher/config.py#L56-L87)
- [publisher/scanner.py:148-184](file://publisher/scanner.py#L148-L184)

## 完整工作流示例

以下以“放置素材 → scan --enqueue → web 观察 → run”为主线，串联各命令的输出与返回值含义。

**第一步：准备环境与账号**

```powershell
python -m publisher init
python -m publisher plugins
python -m publisher login --all
python -m publisher check
```

- `init` 返回 `0`。
- `plugins` 返回 `0`，并打印每个平台的上传页。
- `login --all` 返回 `0` 时表示所有账号扫码成功。
- `check` 返回 `0` 表示 Cookie 在当前浏览器档案下有效。

**第二步：放置素材**

把视频放在 `inbox` 下；如需递归扫描，确保 `config.yaml` 中 `scan_recursive` 为 `true`，或显式传 `--recursive`。如需关闭递归，请使用 `--no-recursive`，它会覆盖默认策略。

**第三步：预览并写入队列**

```powershell
python -m publisher scan
python -m publisher scan --enqueue
python -m publisher status
```

- 首次不带 `--enqueue` 只打印装配结果。
- 带 `--enqueue` 后会打印每个新任务编号。
- `status` 打印 `pending` 计数、尝试次数与创建时间。

**第四步：在 Web 控制台观察**

```powershell
python -m publisher web --port 8765
```

Web 控制台会读取 `data/queue.db` 中的任务与事件。若端口被占用，改为其他 `--port` 值。

**第五步：执行发布**

```powershell
python -m publisher run --once
python -m publisher run
```

- `--once` 跑完当前可执行任务后返回。
- 默认守护模式会在空闲后轮询下一次任务。
- 使用 Ctrl+C 可在收尾后停止。

**第六步：Dry-run 演练流程**

```powershell
python -m publisher scan --dry-run --enqueue
python -m publisher status
python -m publisher run --dry-run --hold 30
```

### Dry-run 行为与安全意义

| 方面 | 常规模式 | `--dry-run` 模式 |
|---|---|---|
| 队列标识 | `dry_run=0` | `dry_run=1` |
| `status` 展示 | 模式显示为“正式” | 模式显示为“DRY”或“DRY-RUN” |
| 表单填写 | 正常填入标题、封面、标签与额外参数 | 行为等价于正常构建任务，便于核对表单 |
| 最终发布动作 | 由平台插件提交并点击发布 | 不应点击最终发布按钮，避免误发 |
| 浏览器窗口 | 按 `browser.headless` 与 `run --headless` 控制 | 可由 `--hold` 保留一段时间供人工核对 |
| `run --dry-run` | 由任务自身 `dry_run` 字段控制 | `--dry-run` 作为强制覆盖，`--real` 可回退为正式发布 |

安全价值在于：可以在不发布的前提下验证标题、封面、标签、账号与平台是否正确；配合 `--hold`，还能确认浏览器页面停留在预期表单阶段。真正的生产发布应只在确认 `--dry-run` 通过后执行。

**本节来源**
- [publisher/cli.py:35-200](file://publisher/cli.py#L35-L200)
- [publisher/cli.py:212-273](file://publisher/cli.py#L212-L273)
- [publisher/queue.py:48-117](file://publisher/queue.py#L48-L117)
- [publisher/models.py:5-48](file://publisher/models.py#L5-L48)

## 结语

CLI 的设计把“编辑配置”“扫码登录”“扫描素材”“入队预览”“守护发布”拆成清晰的子命令。`init`、`plugins`、`login`、`check`、`scan`、`run`、`status` 形成一条完整的闭环：前者只负责准备数据与登录状态，后者只负责稳定消费队列。`--dry-run` 为这条流水线提供了低风险的安全网，使团队可以先演练表单再放行真实发布。遇到重复任务、失效 Cookie 或失败重试时，应优先查看 `status`、`check` 与失败行的错误信息，而不是直接重复批量入队。

[本节总结整体结论，不直接分析具体代码，因此不附来源条目]