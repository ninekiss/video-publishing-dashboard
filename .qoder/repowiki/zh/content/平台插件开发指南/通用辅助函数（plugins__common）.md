# 通用辅助函数（plugins/_common）

<cite>
**本文档引用的文件**
- [plugins/_common.py](file://plugins/_common.py)
- [publisher/worker.py](file://publisher/worker.py)
- [publisher/web/live_stream.py](file://publisher/web/live_stream.py)
- [plugins/bilibili/plugin.py](file://plugins/bilibili/plugin.py)
- [plugins/douyin/plugin.py](file://plugins/douyin/plugin.py)
</cite>

## 目录
1. [简介](#简介)
2. [设计约定与整体结构](#设计约定与整体结构)
3. [核心工具函数逐项说明](#核心工具函数逐项说明)
4. [架构总览：辅助函数、平台插件与工作线程](#架构总览辅助函数平台插件与工作线程)
5. [依赖关系分析](#依赖关系分析)
6. [性能与并发特征](#性能与并发特征)
7. [故障排查与安全失败策略](#故障排查与安全失败策略)
8. [总结](#总结)

## 简介

`plugins/_common.py` 是发布任务运行期共享的 Playwright 选择器辅助层。它并不负责任何具体平台的业务流程，只提供“按选择器集合查找可见元素”“执行安全点击”“先清空后填充”“对上传控件注入文件”“截图”和“上报进度回调”等原子操作。

这些函数的一个关键目标是兼容不同平台甚至同一平台多次改版带来的页面变化：调用方始终传入多个候选选择器，公共库按顺序尝试匹配，找不到或出现异常时不中断整个流程。因此，它们更适合被称为“选择器集合操作工具”，而不是针对单一节点的便捷封装。

## 设计约定与整体结构

`_common.py` 只暴露六个顶层工具函数：

| 函数 | 入口范围类型 | 返回含义 | 典型使用场景 |
|---|---|---|---|
| `visible_first` | 当前页或某个局部作用域 | 第一个可见元素；找不到则返回空 | 判断按钮、弹窗容器、标题输入框是否存在且可见 |
| `click_first` | 当前页或某个局部作用域 | 是否成功点击 | 打开分区下拉、确认弹窗、选择封面入口 |
| `fill_first` | 当前页或某个局部作用域 | 是否成功填写 | 填写标题、描述、标签 |
| `set_file_first` | 当前页或某个局部作用域 | 是否成功写入文件 | 已挂载上传控件的直接注入 |
| `wait_and_set_file` | 浏览器当前页对象 | 是否在规定时间内完成注入 | 对话框延迟渲染、iframe/frame 中挂载上传控件 |
| `save_shot` | 页面对象 | 输出图片路径字符串；保存失败返回空字符串 | 失败诊断截图 |
| `report_progress` | 可选页面对象 + 选项对象 | 最近一次截图文本路径 | 驱动任务进度、SSE 消息与 Web 预览画面 |

所有函数都采用如下统一约束：

1. **选择器总是列表**。即使当前业务只需要一个候选项，也应放入数组，为后续平台 UI 调整保留回退空间。
2. **异常一律静默降级**。`except Exception: continue` 使单个选择器失效不会中断插件主流程。
3. **可见性优先于命中数量**。大多数工具会检查 `is_visible()`，避免触发隐藏节点或旧 DOM 残留。
4. **最多检查前若干个节点**。除 `set_file_first` 外，多数工具会把匹配数量限制在较小范围内，防止误操作多余副本。
5. **布尔结果表达可用性**。没有抛出异常不等于逻辑成功，需要由返回值告诉调用方下一步动作。

```mermaid
flowchart TD
    Start["选择器集合操作请求"] --> TryNextSelector["按顺序遍历候选选择器"]
    TryNextSelector --> CreateLocator["在当前作用域创建定位器"]
    CreateLocator --> LocatorValid{"定位器创建成功？"}
    LocatorValid -->|"否"| SkipOne["跳过该选择器"]
    LocatorValid -->|"是"| CountNodes["读取匹配节点数量"]
    CountNodes --> LimitCount["把遍历次数限制在小范围"]
    LimitCount --> CheckVisible["逐个判断可见性"]
    CheckVisible --> VisibleFound{"找到可见节点？"}
    VisibleFound -->|"是"| ApplyAction["执行对应行为<br/>点击 / 清空后填写 / 注入文件 / 提交截图"]
    VisibleFound -->|"否"| NextNode["继续下一个节点"]
    NextNode --> CheckVisible
    ApplyAction --> SuccessResult{"行为成功？"}
    SuccessResult -->|"是"| ReturnSuccess["返回可用结果"]
    SuccessResult -->|"否"| SkipOne
    SkipOne --> MoreSelectors{"还有候选选择器？"}
    MoreSelectors -->|"是"| TryNextSelector
    MoreSelectors -->|"否"| ReturnFail["返回空结果或 False"]
```

[此图为通用调用模式的概念说明，不绑定某一具体实现行号]

**本节来源**
- [plugins/_common.py:1-113](file://plugins/_common.py#L1-L113)

## 核心工具函数逐项说明

### visible_first：按顺序查找第一个可见元素

`visible_first(scope, selectors)` 接收当前作用域和一组选择器，然后依次尝试生成定位器。若定位器存在，它会读取匹配节点数量并截取较小上限，再逐个判断 `is_visible()`；一旦找到可见元素就立即返回该项；所有选择器和全部节点都被遍历仍未成功时返回空值。

这个函数适合用于“判断界面状态而非直接操作”。例如视频上传页面切换到成功态时需要检查提示文案或切换按钮；封面编辑区打开时需要定位编辑容器；提交前先检测提交按钮。

典型调用方式是在平台插件的选择器集合中使用。B 站上传成功后可能显示“上传完成”或“更换视频”，抖音也可能替换为“重新上传”；调用方可用同一组选择器轮询完成态，而不必硬编码某个类名。

```mermaid
sequenceDiagram
    participant Plugin as "平台插件"
    participant Common as "visible_first"
    participant Page as "Playwright 页或定位器"
    
    Plugin->>Common: "传递作用域和选择器列表"
    loop 遍历选择器
        Common->>Page: "根据选择器创建定位器"
        Page-->>Common: "定位结果"
        alt 定位成功
            Common->>Page: "读取匹配个数"
            Page-->>Common: "计数"
            loop 遍历有限数量的节点
                Common->>Page: "获取第 i 个节点并判断可见性"
                Page-->>Common: "可见性或异常"
                alt 节点可见
                    Common-->>Plugin: "返回首个可见元素"
                else 不可见
                    Common->>Page: "继续下一个节点"
                end
            end
        else 定位失败
            Common->>Common: "静默跳过该选择器"
        end
    end
    Common-->>Plugin: "未找到时返回空"
```

**图表来源**
- [plugins/_common.py:9-20](file://plugins/_common.py#L9-L20)

**本节来源**
- [plugins/_common.py:9-20](file://plugins/_common.py#L9-L20)
- [plugins/bilibili/plugin.py:74-85](file://plugins/bilibili/plugin.py#L74-L85)

### click_first：点击首个可见项

`click_first(scope, selectors, timeout)` 与 `visible_first` 的查找策略相近，但进入可见分支后会调用 `click(timeout=timeout)` 并立刻返回成功标志。超时参数默认是 3000 毫秒。

它的语义是“尽快点下一个可用入口”，而不是“确保只有唯一按钮”。因此在多副本存在的页面里，只要最先可见的一个能正确响应即可。这对分区下拉、声明弹窗入口、提交按钮等尤其有用。

需要注意：如果页面上有多个同名按钮，并且第一个被匹配到的不是真实入口，点击会被视为成功但业务失败。插件应通过更具体的选择器减少歧义，并在必要时增加断言。

实际使用中，B 站会在指定分区时先点击分区入口，再挑选目标分区文本。抖音打开自主声明弹窗时也会先点击“请选择自主声明”之类的入口。

**本节来源**
- [plugins/_common.py:23-38](file://plugins/_common.py#L23-L38)
- [plugins/bilibili/plugin.py:97-108](file://plugins/bilibili/plugin.py#L97-L108)
- [plugins/douyin/plugin.py:101-125](file://plugins/douyin/plugin.py#L101-L125)

### fill_first：先清空后填写

`fill_first(scope, selectors, value)` 在找到可见节点后先调用点击，再清空内容，最后填入目标文本。这比直接 `fill(value)` 更安全，因为有些富文本编辑器或第三方组件在已有内容上追加填充时会保留历史值。

该方法返回布尔值，无法填写时静默失败。插件仍可通过日志进一步确认情况，但不应因填充失败而抛出让任务立即崩溃的异常——通常更合适的处理是先报告进度，再尝试其他选择器或直接失败。

适用场景包括稿件标题、作品简介、标签输入和自定义表单字段。由于选择器以集合形式传入，当平台升级换掉输入框 class 名时，只需补充新选择器而不影响现有插件代码。

```mermaid
flowchart TD
    Entry["进入 fill_first"] --> ForEachSelector["选择选择器集合"]
    ForEachSelector --> Locate["创建定位器"]
    Locate --> Visible{"找到可见节点？"}
    Visible -->|"否"| NextSelector["尝试下一个选择器"]
    Visible -->|"是"| ClickInput["点击激活输入框"]
    ClickInput --> Clear["清空已有内容"]
    Clear --> Fill["写入目标文本"]
    Fill --> Done{"操作成功？"}
    Done -->|"是"| ReturnTrue["返回 True"]
    Done -->|"否"| RetrySame["继续在相同定位器内重试"]
    RetrySame --> NextSelector
    NextSelector --> End{"无更多选择器？"}
    End -->|"否"| ForEachSelector
    End -->|"是"| ReturnFalse["返回 False"]
```

**图表来源**
- [plugins/_common.py:41-56](file://plugins/_common.py#L41-L56)

**本节来源**
- [plugins/_common.py:41-56](file://plugins/_common.py#L41-L56)

### set_file_first：对 input 控件直接注入文件

`set_file_first(scope, selectors, path, timeout_ms)` 的作用是把本地文件注入到 `<input type="file">` 控件。它先将路径解析为绝对路径字符串，然后逐一尝试定位器上的 `set_input_files(path, timeout)`。

关键点有三点：

1. **不要再次点击弹出原生上传对话框。** Playwright 的 `set_input_files` 直接绑定底层控件，绕过操作系统对话框。重复点击按钮既容易弹出系统窗口导致后续流程卡住，也可能在多 modal 场景中匹配错误节点。
2. **`timeout_ms` 控制控件可写入前的等待时间。** 当文件很大时，浏览器内部处理可能需要数秒到数十秒，因此默认值为 10000 毫秒，插件可根据业务调大。
3. **返回布尔值代表是否完成写入。** 即便定位器命中，若文件不存在、权限受限或控件状态不被接受，也会捕获异常并继续尝试其他选择器。

该函数适合“确定能找到上传 input”的场景。例如在上传弹窗已经稳定加载、DOM 已挂好的情况下，直接注入视频文件或封面图片。

```mermaid
flowchart TD
    Start["开始 set_file_first"] --> Resolve["将输入路径转为绝对路径"]
    Resolve --> IterateSelectors["遍历选择器集合"]
    IterateSelectors --> MakeLocator["在当前作用域创建定位器"]
    MakeLocator --> LoopNodes["最多遍历前几个匹配节点"]
    LoopNodes --> CallSetFiles["调用 set_input_files 并传入超时"]
    CallSetFiles --> Injected{"注入成功？"}
    Injected -->|"是"| ReturnTrue["返回 True"]
    Injected -->|"否"| NextNode["尝试同选择器下其他节点"]
    NextNode --> LoopNodes
    LoopNodes --> Exhausted["该选择器遍历结束"]
    Exhausted --> MoreSelectors{"还有选择器？"}
    MoreSelectors -->|"是"| IterateSelectors
    MoreSelectors -->|"否"| ReturnFalse["返回 False"]
```

**图表来源**
- [plugins/_common.py:59-72](file://plugins/_common.py#L59-L72)

**本节来源**
- [plugins/_common.py:59-72](file://plugins/_common.py#L59-L72)

### wait_and_set_file：轮询等待异步挂载并搜索子 frame

`wait_and_set_file(page, selectors, path, timeout_ms)` 是面向“动态渲染型上传控件”的高层封装。它默认超时 60000 毫秒，会以约 500 毫秒为一个周期做以下事情：

1. 以当前页作为第一个作用域。
2. 再把 `page.frames` 展开为额外作用域，从而覆盖 iframe、Shadow DOM 外层 frame 以及某些跨 frame 挂载的对话框。
3. 在每个作用域调用 `set_file_first`。
4. 直到成功、总时间耗尽或到达截止时间才返回。

这是 `set_file_first` 与它在复杂页面中的扩展版本之间的区别所在：

| 对比维度 | `set_file_first` | `wait_and_set_file` |
|---|---|---|
| 职责 | 对已知存在或短时间内可附加的元素写入文件 | 主动等待元素出现，同时扫描子 frame |
| 超时控制 | 交给 `set_input_files` 自身 | 外层循环 + `set_input_files` 双重超时 |
| 典型超时值 | 约 10 秒 | 约 60 秒 |
| 副作用 | 不改变外部节奏 | 每次周期固定等待约 500 毫秒 |
| 最适合场景 | 控件已挂载，仅需要安全的文件注入 | Modal 懒加载、子 frame 注入、网络或 JS 延迟渲染 |
| 失败传播 | 快速返回 False | 轮询结束后返回 False |

D 音封面上传注释明确要求不要点击弹出文件对话框，而要直接向对应 input 注入。当封面弹窗是通过异步组件渲染时，直接使用 `set_file_first` 容易命中空框架或未挂载节点；此时应改用 `wait_and_set_file`。

```mermaid
sequenceDiagram
    participant Plugin as "平台插件"
    participant Wait as "wait_and_set_file"
    participant Page as "当前页"
    participant Frame as "子 frame"
    participant SetFile as "set_file_first"
    
    Plugin->>Wait: "传入 page、选择器集合与路径"
    loop 直到达到截止时间
        Wait->>Page: "尝试在当前页注入"
        Page->>SetFile: "遍历作用域并调用 set_input_files"
        alt 注入成功
            SetFile-->>Wait: "返回 True"
            Wait-->>Plugin: "提前返回 True"
        else 尚未挂载
            Wait->>Frame: "遍历全部子 frame"
            Frame->>SetFile: "在不同 frame 中注入"
            alt 注入成功
                SetFile-->>Wait: "返回 True"
                Wait-->>Plugin: "提前返回 True"
            else 仍然失败
                Wait->>Page: "等待约 500 毫秒后继续"
            end
        end
    end
    Wait-->>Plugin: "超时后返回 False"
```

**图表来源**
- [plugins/_common.py:75-85](file://plugins/_common.py#L75-L85)
- [plugins/_common.py:59-72](file://plugins/_common.py#L59-L72)

**本节来源**
- [plugins/_common.py:75-85](file://plugins/_common.py#L75-L85)
- [plugins/douyin/plugin.py:22-39](file://plugins/douyin/plugin.py#L22-L39)

### save_shot：保存截图到数据目录

`save_shot(page, directory, tag)` 会先确保目录存在，再构造形如 `{tag}_{unix_timestamp}.png` 的输出文件名，最后调用 `page.screenshot` 并将完整路径返回。如果截图过程抛出异常，它不会向上抛出错误，而是返回空字符串。

这种“失败返回空字符串”的设计与 `report_progress` 形成配合：Web 端收到空截图路径时可安全忽略，而不会中断任务流水线。

截图目录应由工作线程负责初始化。`Worker.__init__` 会把截图目录定位为项目根目录下 `data/screenshots`，并通过 `mkdir(parents=True, exist_ok=True)` 保证存在；插件再通过 `PublishOptions.screenshot_dir` 拿到该目录。

```mermaid
flowchart TD
    Begin["调用 save_shot"] --> EnsureDir["确保目录存在"]
    EnsureDir --> BuildName["拼接 tag 和时间戳 PNG 文件名"]
    BuildName --> Capture["调用页面对象截图"]
    Capture --> ShotOK{"截图成功？"}
    ShotOK -->|"是"| ReturnPath["返回图片路径"]
    ShotOK -->|"否"| ReturnEmpty["返回空字符串"]
```

**图表来源**
- [plugins/_common.py:88-98](file://plugins/_common.py#L88-L98)

**本节来源**
- [plugins/_common.py:88-98](file://plugins/_common.py#L88-L98)
- [publisher/worker.py:45-55](file://publisher/worker.py#L45-L55)

### report_progress：写入步骤截图并回调工作线程

`report_progress` 的职责是把插件当前步骤、数值进度和一张截图交给 Worker，再由 Worker 推送到任务队列和 Web 实时预览通道。

其流程为：

1. 若提供了页面对象且允许截图，则从 `options.screenshot_dir` 取出目录；若选项本身为空也回退到 `data/screenshots`。
2. 调用 `save_shot` 生成截图文本路径。
3. 通过 `getattr(options, "progress_cb", None)` 安全取得回调对象，并用 `callable` 校验。
4. 真正调用 `progress_cb(step, progress, shot or None)`。
5. 捕获回调过程中的所有异常，避免插件内部问题扩散到任务主线。

最终返回值是截图文本路径，这样插件可在失败分支中记录最后一张截图。

Worker 侧会构造 `PublishOptions`，把 `screenshot_dir` 和名为 `progress_cb` 的回调一起传给平台插件。回调内部更新任务队列进度，并把截图路径与时间戳一并通过事件总线发送给 Web 订阅者。`live_stream.py` 则提供基于 WebSocket 的画面流转能力，配合截图信息形成 SSE 风格的实时体验。

```mermaid
sequenceDiagram
    participant Plugin as "平台插件"
    participant Common as "report_progress"
    participant Save as "save_shot"
    participant Worker as "Worker 进度回调"
    participant Queue as "任务队列"
    participant Bus as "事件总线"
    
    Plugin->>Common: "step、progress、tag 与截图开关"
    Common->>Save: "根据 options.screenshot_dir 截图"
    Save-->>Common: "截图路径或空字符串"
    Common->>Common: "校验 options.progress_cb 是否为可调用对象"
    Common->>Worker: "调用 progress_cb(step, progress, shot)"
    Worker->>Queue: "更新任务进度"
    Worker->>Bus: "发送 task_progress 消息"
    Bus-->>Plugin: "Web 预览获得 step、progress 和截图路径"
    Common-->>Plugin: "返回截图路径"
```

**图表来源**
- [plugins/_common.py:101-113](file://plugins/_common.py#L101-L113)
- [publisher/worker.py:130-145](file://publisher/worker.py#L130-L145)

**本节来源**
- [plugins/_common.py:101-113](file://plugins/_common.py#L101-L113)
- [publisher/worker.py:130-145](file://publisher/worker.py#L130-L145)

## 架构总览：辅助函数、平台插件与工作线程

平台插件负责“哪个按钮、哪个输入框、哪种交互”，`plugins/_common.py` 负责“怎么安全地对这些选择器集合执行基础操作”，Worker 负责“如何驱动页面、收集截图并把进度广播给 Web 层”。

```mermaid
graph TB
    subgraph "发布编排层"
        Worker["Worker<br/>任务调度与上下文生命周期"]
        Options["PublishOptions<br/>headless、dry_run、截图目录、进度回调"]
    end
    
    subgraph "通用辅助层"
        Common["plugins/_common.py<br/>可见查找、点击、填写、文件注入、截图、进度上报"]
    end
    
    subgraph "平台适配层"
        Bilibili["B 站插件<br/>投稿、分区、标签、封面"]
        Douyin["抖音插件<br/>标题、描述、封面、发布"]
    end
    
    subgraph "浏览器层"
        PWPage["Playwright Page<br/>定位器、截图、frame"]
        Frames["子 frame"]
    end
    
    subgraph "对外输出"
        Queue["任务队列"]
        Event["事件总线"]
        Web["Web 实时预览"]
    end
    
    Worker --> Options
    Worker --> Bilibili
    Worker --> Douyin
    Bilibili --> Common
    Douyin --> Common
    Common --> PWPage
    PWPage --> Frames
    Common --> Options
    Options --> Event
    Event --> Queue
    Event --> Web
```

[这张架构图反映模块层次关系，并非单文件类图]

**图表来源**
- [plugins/_common.py:1-113](file://plugins/_common.py#L1-L113)
- [publisher/worker.py:30-62](file://publisher/worker.py#L30-L62)
- [publisher/worker.py:130-145](file://publisher/worker.py#L130-L145)
- [plugins/bilibili/plugin.py:1-20](file://plugins/bilibili/plugin.py#L1-L20)
- [plugins/douyin/plugin.py:1-20](file://plugins/douyin/plugin.py#L1-L20)

## 依赖关系分析

`plugins/_common.py` 的内部依赖很轻，主要依赖 Python 标准库和 Playwright 同步 API：

| 依赖 | 用途 |
|---|---|
| `time` | 计算截止时间、生成截图文件名时间戳、设置轮询休眠间隔 |
| `pathlib.Path` | 规范化文件路径、生成截图目录 |
| `playwright.sync_api.Locator` | 类型注解 |
| `playwright.sync_api.Page` | 类型注解、截图、子 frame 访问 |

它不导入任何平台模块，也不导入 `publisher.*` 包。这使得它可以被 B 站插件、抖音插件或其他未来平台插件共同复用，不会被发布服务耦合。

`publisher.worker.Worker` 负责创建 `PublishOptions`，并把 `screenshot_dir` 和 `progress_cb` 注入到插件。`plugin.validate`、`_execute`、`persistent_context`、CDP 端口分配以及任务完成后的结果落盘都由 Worker 负责；辅助函数只专注单次 UI 操作。

```mermaid
classDiagram
    class ReportProgress {
        "+page"
        "+options"
        "+step"
        "+progress"
        "+tag"
        "+take_screenshot"
        "+report_progress() str"
    }
    
    class SaveShot {
        "+page"
        "+directory"
        "+tag"
        "+save_shot() str"
    }
    
    class WaitForFile {
        "+page"
        "+selectors"
        "+path"
        "+timeout_ms"
        "+wait_and_set_file() bool"
    }
    
    class FileInjector {
        "+scope"
        "+selectors"
        "+path"
        "+timeout_ms"
        "+set_file_first() bool"
    }
    
    class Filler {
        "+scope"
        "+selectors"
        "+value"
        "+fill_first() bool"
    }
    
    class Clicker {
        "+scope"
        "+selectors"
        "+timeout"
        "+click_first() bool"
    }
    
    class Finder {
        "+scope"
        "+selectors"
        "+visible_first() Locator"
    }
    
    WaitForFile --> FileInjector : "复用在每个作用域"
    FileInjector --> Locator : "使用 set_input_files"
    Filler --> Locator : "使用 click 和 fill"
    Clicker --> Locator : "使用 click"
    Finder --> Locator : "使用 count、nth、is_visible"
    ReportProgress --> SaveShot : "在回调之前生成截图"
```

**图表来源**
- [plugins/_common.py:9-113](file://plugins/_common.py#L9-L113)

**本节来源**
- [plugins/_common.py:1-113](file://plugins/_common.py#L1-L113)
- [publisher/worker.py:40-62](file://publisher/worker.py#L40-L62)
- [publisher/worker.py:130-145](file://publisher/worker.py#L130-L145)

## 性能与并发特征

这些辅助函数运行在 Worker 的任务线程中，并与浏览器主线程及可能的子 frame 交互。评估时需关注以下几点：

1. **选择器查找是串行且保守的**。每个选择器都会创建定位器并读取计数，因此应避免在列表中放入大量昂贵 XPath，也不要使用全量匹配通配符。
2. **`wait_and_set_file` 的轮询频率约为每秒两次**。长时间轮询会增加浏览器事件循环压力，建议在 `selectors` 中尽量精确，以减少无效尝试。
3. **`set_input_files` 的超时参数决定最坏等待时间**。上传大文件或磁盘 I/O 较慢时，应显式增大 `timeout_ms`；小封面图片可用较短超时加快失败反馈。
4. **`save_shot` 默认只截取可视区域**。它设置 `full_page=False`，因此输出速度高于全屏截图，但不会包含滚动页脚或虚拟列表外的内容。
5. **`report_progress` 的截图路径是文本**。向 Web 层传递的是文件路径字符串，而不是图像二进制，有利于降低内存占用。
6. **进度回调应幂等**。虽然辅助函数本身不缓存结果，但上层回调会反复更新队列进度，频繁调用不会影响浏览器行为，只会多出少量任务状态写入。

## 故障排查与安全失败策略

| 现象 | 原因 | 建议处理方式 |
|---|---|---|
| `visible_first` 一直返回空 | 选择器集合失效、元素被隐藏、JS 未渲染完成 | 先用 `report_progress` 生成诊断截图，再增补新选择器；不要用 `assert` 打断整个任务 |
| `click_first` 一直返回 False | 多个相似按钮、点击目标处于非活跃 tab、父级弹窗未打开 | 检查当前选中 Tab 或弹窗；缩小选择器范围后再重试 |
| `fill_first` 写入不完整 | 富文本编辑器需要先聚焦，或组件未进入编辑态 | 让 `fill_first` 先行点击并等待；必要时在插件中追加 `wait_for_timeout` |
| `set_file_first` 返回 False | input 未挂载、路径不存在、文件被占用、超时过短 | 改由 `wait_and_set_file` 处理异步挂载；检查绝对路径；适当提高 `timeout_ms` |
| `wait_and_set_file` 始终超时 | 选择器只匹配到隐藏 modal、子 frame 地址变更、上传控件被销毁重建 | 通过截图观察真实 DOM；扩大作用域检查范围；考虑在弹窗渲染钩子后延迟一次 |
| `save_shot` 返回空 | 页面实例失效、渲染未完成、目录缺失 | 先确保 `data/screenshots` 由 Worker 创建；恢复后可用 `report_progress` 重新生成 |
| `report_progress` 不推送进度 | `options.progress_cb` 缺失或为空 | 库会安全忽略；这是预期行为，插件不需要强制要求回调存在 |

需要特别强调三条约定：

1. **选择器失效时应静默失败**。所有查找和操作都在 try 块内捕获异常并继续下一条候选。这意味着调用方不能把返回值当作强一致断言，而应在关键步骤后追加状态检查。
2. **截图书目必须存在**。`save_shot` 会创建目录，但 Worker 已在初始化阶段统一创建 `data/screenshots`。插件应优先使用 `PublishOptions.screenshot_dir`，避免因多线程或相对路径问题落到错误位置。
3. **`progress_cb` 缺失时被安全忽略**。`report_progress` 使用 `callable(getattr(options, "progress_cb", None))` 做保护；回调体异常也被独立捕获。因此即使 Web 前端未启动，任务仍可继续运行。

**本节来源**
- [plugins/_common.py:9-113](file://plugins/_common.py#L9-L113)
- [publisher/worker.py:45-55](file://publisher/worker.py#L45-L55)
- [publisher/worker.py:130-145](file://publisher/worker.py#L130-L145)
- [plugins/douyin/plugin.py:22-39](file://plugins/douyin/plugin.py#L22-L39)

## 总结

`plugins/_common.py` 的核心价值在于“选择器集合 + 健壮失败 + 统一交互契约”。它为平台插件屏蔽了 Playwright 低层细节，把注意力留给 UI 布局演进时的选择器治理。

- 查找类函数优先返回可见节点，失败时静默尝试下一个候选。
- 交互函数统一返回布尔值，使调用方能区分“未找到”和“执行失败”。
- 文件注入分为两层：`set_file_first` 适用于已挂载控件，`wait_and_set_file` 适用于动态挂载或位于子 frame 的场景。两者都应避免再点击原生上传按钮。
- `save_shot` 保证目录存在、文件名唯一，并在异常情况下返回空字符串。
- `report_progress` 将截图与步骤进度安全注入 Worker 回调；缺少回调时不影响任务主体。

在页面结构经常变化的前提下，最佳实践是用 `SELECTORS` 常量管理选择器，用 `_common` 统一执行，用 `report_progress` 记录状态，并在关键阶段加入可见性判断，而不是用单一硬编码选择器和一次性 `click` 串起整条流程。