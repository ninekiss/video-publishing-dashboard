# Git 与提交规范

<cite>
**本文档引用的文件**
- [AGENTS.md](file://AGENTS.md)
- [.gitignore](file://.gitignore)
- [config.yaml](file://config.yaml)
- [pyproject.toml](file://pyproject.toml)
</cite>

## 目录
1. [引言](#引言)
2. [白名单策略：`/inbox/*` 的整体忽略与精确放行](#白名单策略inbox整体忽略与精确放行)
3. [`/data/` 与构建缓存：绝对禁止入库](#data与构建缓存绝对禁止入库)
4. [提交前核对流程](#提交前核对流程)
5. [权限红线：不修改全局配置、不擅自推送](#权限红线不修改全局配置不擅自推送)
6. [贡献者工作流程与 Pull Request 自检](#贡献者工作流程与-pull-request-自检)
7. [故障排查](#故障排查)
8. [总结](#总结)

## 引言

本文档是本项目「Git 与提交规范」的完整说明，依据 `AGENTS.md` 第 8 条展开，并直接映射到仓库中的实际 `.gitignore` 规则。其核心目标很明确：**保护用户私有素材与本地运行数据永远不进入版本库**，同时为官方配置的示例与测试素材保留最小、最精确的可提交面。

本规范的三个基本原则：

| 原则 | 含义 | 对应位置 |
| --- | --- | --- |
| 白名单优先 | 整个 `/inbox/` 默认全部忽略，只放行已显式列出的文件 | [`.gitignore`](file://.gitignore) |
| 安全兜底 | `/data/` 与构建缓存（如 `__pycache__/`）绝不入库 | [`.gitignore`](file://.gitignore)、[`.gitignore`](file://.gitignore) |
| 人工核验 | 每次提交前先打印暂存清单，逐条确认无用户数据混入 | [AGENTS.md:118-123](file://AGENTS.md#L118-L123) |

理解这些规则后，即使你不熟悉 Git 内部细节，也能通过「先查看、再提交」的两步动作避免误交隐私数据。

## 白名单策略：`/inbox/*` 的整体忽略与精确放行

### 整体忽略规则

`.gitignore` 中有一条总则式的忽略指令，会把 `inbox` 目录下的一切文件与子目录都加入忽略列表。这条规则的语义是：**凡是在 `inbox/` 下面新增或改动的内容，都不会出现在工作树变更中**，因此也不会被误提交。这是第一道防线。

### 白名单放行的三类对象

在整体忽略之后，仅以下三类对象被精确放行（注意它们是「反忽略」形式）：

| 放行对象 | 作用 |
| --- | --- |
| `文案配置示例.yaml` | 公共配置模板，放在 `inbox/` 根下便于扫描器发现 |
| `公共配置示例.yaml` | 公共配置模板，用于展示扫描器的四级继承用法 |
| `inbox/2026-12-25/` 下的 `sample_*` 系列文件 | 官方测试素材，包含视频、封面与对应的 YAML 配置 |

需要特别注意的是：**放行的是单个文件或整个目录名本身**，而不是「该目录下所有新文件」。对于 `inbox/2026-12-25/`，其后紧跟了多条针对具体 `sample_*` 文件的放行规则。这意味着即便你把新素材放进去，只要名字不带 `sample_` 前缀，就不会被计入提交。

```mermaid
flowchart TD
    Start(["进入 inbox 目录"]) --> CheckTop["检查是否处于 inbox 顶层"]
    CheckTop --> IsConfig{"是否为<br/>文案配置示例.yaml<br/>或 公共配置示例.yaml"}
    IsConfig -->|是| Allow["加入暂存区"]
    IsConfig -->|否| CheckDir2026{"是否在<br/>inbox/2026-12-25/"}
    CheckDir2026 -->|否| Ignore["被 /inbox/* 忽略"]
    CheckDir2026 -->|是| CheckSample{"文件名是否以 sample_ 开头"}
    CheckSample -->|是| Allow
    CheckSample -->|否| Ignore
    Allow --> End(["可被提交"])
    Ignore --> End2(["不可提交"])
```

**图示来源**
- [`.gitignore`:12-29](file://.gitignore#L12-L29)

### 为什么必须用「精确单文件白名单」

当用户确实要求把某个新素材提交进仓库时，正确的做法是：**只在 `.gitignore` 中增加一条指向该文件的反忽略规则**，而绝不能把整条 `/inbox/*` 删除或改成 `/inbox/` 级别的放行。原因有三：

1. **安全性更高**：其他任意新文件仍会被忽略，降低下次忘记关闭白名单的风险。
2. **变更可审查**：新增的文件在 `git diff --cached --name-only` 中清晰可见，review 时可以一眼看出多了一个条目。
3. **符合项目约定**：`AGENTS.md` 明确要求“先在 `.gitignore` 加精确单文件白名单，不要整目录放开”。

此外，`inbox/` 内的素材正是 `publisher/scanner.py` 的扫描起点（见 `AGENTS.md` 第 2 节目录职责说明），其中 `公共配置示例.yaml` 这类配置文件还会参与四级深合并逻辑，因此它们既属于「需要保护的用户数据范畴」，也属于「需要保留的公开文档范畴」，白名单策略恰好平衡了两者。

**小节来源**
- [AGENTS.md:118-121](file://AGENTS.md#L118-L121)
- [`.gitignore`:12-29](file://.gitignore#L12-L29)
- [config.yaml:1-5](file://config.yaml#L1-L5)

## `/data/` 与构建缓存：绝对禁止入库

### `/data/` 的敏感性

`/data/` 是本项目的运行期产物目录，按 `AGENTS.md` 第 2 节的职责说明，它至少包含：

| 子项 | 内容 | 风险等级 |
| --- | --- | --- |
| 浏览器档案 | Playwright 持久化 profile，含登录 Cookie | 极高 |
| SQLite 队列 | `data/queue.db`，保存任务、重试次数等记录 | 高 |
| 后台截图 | Web 工作台采集的任务执行画面帧 | 中 |
| 日志 | 运行时日志输出 | 低 |

`/data/` 的存在意味着：**任何人拿到这个仓库的提交历史，都有可能恢复你的平台账号登录态**。因此它在版本控制中的地位是「绝对排除」，而不是「可选忽略」。这一点在 `.gitignore` 中被表达为独立一行的 `/data/`，位于 Python 缓存与构建产物之后，形成从「语言层缓存」到「应用层运行数据」的层次化排除。

### 构建缓存同样不入库

除了 `/data/`，下列条目也会因 `.gitignore` 而被忽略，不应出现在任何分支上：

| 模式 | 含义 |
| --- | --- |
| `__pycache__/` | CPython 字节码缓存 |
| `*.py[cod]` | `.pyc`、`.pyo`、`.pyd` 等编译产物 |
| `*.egg-info/` | setuptools 生成的包元信息 |
| `build/`、`dist/` | 打包与发布目录 |
| `.venv/`、`venv/` | 虚拟环境目录 |

把这些缓存放进仓库会带来额外成本：二进制体积膨胀、跨平台冲突、以及每次 Python 升级后的大量无意义差异。

```mermaid
graph TB
    subgraph "版本库内允许存在的文件"
        ConfigYaml["config.yaml"]
        Ignore[" .gitignore"]
        ProjectToml["pyproject.toml"]
        AgentMd["AGENTS.md"]
        SampleYaml["inbox/文案配置示例.yaml"]
        PublicYaml["inbox/公共配置示例.yaml"]
        SampleFiles["inbox/2026-12-25/sample_*.*"]
    end

    subgraph "版本库中彻底排除的文件"
        DataDir["data/ 及其全部内容"]
        Cache["__pycache__/ 与 *.py[cod]"]
        Venv[".venv/ 与 venv/"]
        Build["build/ 与 dist/"]
        UserStuff["用户自行添加的任何其他 inbox 文件"]
    end

    Ignore --> ConfigYaml
    Ignore --> DataDir
    Ignore --> Cache
    Ignore --> Venv
    Ignore --> Build
    Ignore --> UserStuff
```

**图示来源**
- [`.gitignore`:1-32](file://.gitignore#L1-L32)
- [AGENTS.md:121-122](file://AGENTS.md#L121-L122)

**小节来源**
- [AGENTS.md:121-122](file://AGENTS.md#L121-L122)
- [`.gitignore`:1-10](file://.gitignore#L1-L10)

## 提交前核对流程

### 第一步：用短格式查看工作树状态

在真正 `add` 之前，先执行一次短格式的 `git status`，它会给出每行一个变更的紧凑视图，适合快速扫视。关键看两类符号：`??` 表示未跟踪文件，`M`、`A`、`D`、`R` 等前缀表示已跟踪文件的变动方向。

### 第二步：用 `git diff --cached --name-only` 锁定真实暂存清单

这一步比只看 `git status` 更稳妥，因为最终真正会被提交的内容都在「已暂存（staged）」区域里；如果中间发生过反复 `git add`，只有这条命令能还原你提交的精确范围。它的输出只有一列文件路径，便于逐项打勾。

### 第三步：推荐用显式文件列表提交

与其写 `git add -A` 这种会一并吞掉临时文件的命令，不如写成 `git add <file...>` 的形式，一次性列出你要提交的几个文件。这样做的收益是：

- `git add` 的命令文本本身就是一份可审阅的清单；
- 编辑命令时会强制你思考每一个文件的用途；
- 不会意外纳入编辑器备份、临时文件或其他遗漏物。

```mermaid
sequenceDiagram
    participant Dev as "开发者"
    participant Git as "Git 索引"
    participant Repo as "版本库"

    Dev->>Git: "查看工作树变更"
    Dev->>Git: "核对已暂存文件清单"
    Git-->>Dev: "仅返回待提交的文件路径"
    Dev->>Dev: "逐个确认无 data/ 与用户 inbox 素材"
    alt 发现不该出现的文件
        Dev->>Git: "从暂存区取消暂存"
        Dev->>Repo: "恢复至上次提交"
    else 确认无误
        Dev->>Git: "显式列出并提交目标文件"
        Git->>Repo: "生成快照并记录提交信息"
    end
```

**图示来源**
- [AGENTS.md:122-123](file://AGENTS.md#L122-L123)

**小节来源**
- [AGENTS.md:122-123](file://AGENTS.md#L122-L123)

## 权限红线：不修改全局配置、不擅自推送

### 不修改用户全局 git config

全局级 Git 配置（例如用户名、邮箱、默认分支策略、远程别名等）会影响当前机器上的所有仓库。维护者只能在**仓库局部**调整行为，且应把改动落在当前仓库的配置范围内，避免对用户的其他项目造成副作用。这一点对协作场景尤为重要：一个人为的全局改名可能让别人的提交历史变得难以追溯。

### 不擅自 `git push` 到远程

推送到远端是不可逆的传播动作，一旦推错会立即影响上游所有人。因此两条纪律是：

1. 没有收到明确授权或 PR 评审通过后，不得推送；
2. 不要在脚本、自动化工具或非预期交互入口中静默 `push`。

与之配套的，是 `AGENTS.md` 第 7 条的安全红线中对测试行为的约束——即使是自动化测试，也必须以 `dry_run=True` 执行，不得真实调用抖音「发布」或 B站「立即投稿」。虽然这不是同一个主题，但二者共同构成了「不做未经授权的远端扩散」这一一致性原则。

```mermaid
stateDiagram-v2
    [*] --> 准备阶段
    准备阶段 --> 工作树核对 : "git status --short"
    工作树核对 --> 暂存核查 : "git diff --cached --nameonly"
    暂存核查 --> 显式提交 : "确认无敏感文件"
    显式提交 --> 本地校验
    暂存核查 --> 回滚 : "发现 data/ 或用户素材"
    回滚 --> 准备阶段
    本地校验 --> 等待评审 : "不自动 push"
    等待评审 --> [*] : "PR 通过或撤销"
```

**图示来源**
- [AGENTS.md:118-123](file://AGENTS.md#L118-L123)
- [AGENTS.md:96-100](file://AGENTS.md#L96-L100)

**小节来源**
- [AGENTS.md:118-123](file://AGENTS.md#L118-L123)
- [AGENTS.md:96-100](file://AGENTS.md#L96-L100)

## 贡献者工作流程与 Pull Request 自检

### 从需求到提交的推荐步骤

1. **先拉取最新上游**：确保自己基于最新版本开发，减少后续冲突成本。
2. **功能开发完成后，先运行前述两步核对**。
3. **若需放行新的示例文件**，在 `.gitignore` 中追加单条精确反忽略规则，不要修改已有的整体忽略语句。
4. **撰写简洁、指向明确的提交信息**，让它能在 `git log` 里自解释。
5. **提交前做一次本地可运行的回归**，包括启动 Web 工作台、扫描一段真实 `inbox/` 素材以及观察 Worker 状态。
6. **推到个人分支并提交 PR**，等待评审后再决定是否由受控方推送合并。

### Pull Request 自检清单

| 检查项 | 期望结果 | 验证方式 |
| --- | --- | --- |
| 暂存清单不含 `data/` 任一子项 | 无任何数据目录出现 | `git diff --cached --nameonly \| grep ^data/` |
| 暂存清单不含用户自有素材 | 除白名单文件外无 `inbox/` 内容 | `git diff --cached --nameonly \| grep ^inbox/` |
| 无 `__pycache__`、`*.py[cod]`、`.egg-info`、`build`、`dist`、`.venv`、`venv` | 零命中 | 同上命令对照 `.gitignore` 匹配项 |
| 若有新增 `sample_*` 之外素材 | 已为其补单文件反忽略规则 | 逐行审阅 `.gitignore` 变更 |
| 未改动用户全局 `~/.gitconfig` 之类内容 | 全局设置保持原样 | 仅查看本次提交的 `git diff`，不含全局路径 |
| 未静默 `push` 到共享远端 | 上游仅存在本地分支与新 PR | 询问协作者或查看远端分支列表 |
| 涉及自动化测试 | 全部以 `dry_run=True` 执行 | 搜索测试代码中的 `dry_run` 与 `dry_run_override` 相关参数 |
| 涉及 Web/Worker 状态 | 测试前后恢复原配置 | 比较变更前后的 `workers`、`headless`、`browser_mode`、`mode` |

其中倒数两项直接对应 `AGENTS.md` 第 7 条的测试与安全红线：自动化测试一律 `dry_run=True`，测试结束后按任务 ID 精确清理队列、不得批量删除他人任务，也不得干扰用户鼠标焦点与登录态。

### 常见误操作与纠正

| 误操作 | 后果 | 纠正方式 |
| --- | --- | --- |
| `git add -A` 后才发现 `data/` 被暂存 | 本地未跟踪数据可能已进入索引 | 用 `git reset HEAD` 取消暂存，再重新逐项 `add` |
| 把 `/inbox/*` 整体删掉 | 之后所有上传素材都会持续被跟踪 | 恢复为原整行忽略 + 单文件反忽略 |
| 用 `git commit -m` 直接推送 | 未经评审即污染上游 | 改用本地分支提交并建立 PR |
| 误改全局用户名或邮箱 | 后续所有仓库提交身份错位 | 回滚全局配置，按需改为仓库级设置 |

**小节来源**
- [AGENTS.md:96-123](file://AGENTS.md#L96-L123)
- [`.gitignore`:1-32](file://.gitignore#L1-L32)

## 故障排查

**现象：某个 `inbox/` 下的视频仍然出现在 `git status` 中**

这通常说明该文件命中了某条精确放行规则。请检查它是否位于 `inbox/2026-12-25/` 之下、并且文件名以 `sample_` 开头；如果是，这是预期行为，不是泄漏。要阻止它，请给它换一个名字，或在 `.gitignore` 中补充针对性的忽略条目而非放开整目录。

**现象：新增的 `public.yaml` 没有被扫描器当作公共配置**

这不属于提交问题，而是命名约定问题：只有 `common.yaml`/`公共配置.yaml`/`_common.yaml`/`default.yaml`/`defaults.yaml` 及对应的 `.yml`、`.json` 变体才会被扫描器识别为公共配置。新增支持类型时需要主动更新常量集合，这也是 `AGENTS.md` 第 4 节明确提醒的事项。

**现象：想提交一个非 `sample_*` 的新测试素材**

请按“精确单文件白名单”的路径操作：在 `.gitignore` 中加入一条针对该文件的反忽略规则，然后在提交前再次执行 `git diff --cached --name-only`，看到新增行即可确认生效。切勿替换或删除原有的 `/inbox/*` 忽略语句。

**现象：希望清理已经误暂存的 `data/` 内容**

先用 `git diff --cached --name-only` 定位具体文件，再用取消暂存的方式移出索引；如果已经提交到本地分支，可在本地回滚该次提交后再重新核对，不要把含有运行期的提交发到协作分支。

**小节来源**
- [AGENTS.md:45-48](file://AGENTS.md#L45-L48)
- [AGENTS.md:118-123](file://AGENTS.md#L118-L123)
- [`.gitignore`:12-29](file://.gitignore#L12-L29)

## 总结

Git 与提交规范在本项目中的意义可以浓缩为一句话：**把用户的数据和账号资产留在本机，只把代码与少量公开示例送进版本库。** 为此，规范给出了三条互相支撑的机制——

- 用 `/inbox/*` 整体忽略作为第一道门；
- 用 `文案配置示例.yaml`、`公共配置示例.yaml` 与 `inbox/2026-12-25/` 下的 `sample_*` 文件作为唯一通道；
- 用 `/data/` 与构建缓存的硬性排除兜住后端运行期风险。

配合提交前的 `git status --short` 与 `git diff --cached --nameonly` 两道复核，再加上「不碰全局 git config、不擅自 push」的纪律，就能形成一个稳定且可审计的协作边界。Pull Request 自检清单则把这些要点固化为评审前必走的动作，使每条提交流程都可以复现、可以被追问。

[No sources needed since this section summarizes without analyzing specific files]