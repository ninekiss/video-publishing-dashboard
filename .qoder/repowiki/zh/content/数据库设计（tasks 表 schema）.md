# 数据库设计（tasks 表 schema）

<cite>
**本文档引用的文件**   
- [queue.py](file://publisher/queue.py)
- [models.py](file://publisher/models.py)
- [.gitignore](file://.gitignore)
</cite>

## 目录
1. [引言](#引言)
2. [存储载体与建表 SQL](#存储载体与建表-sql)
3. [tasks 表字段说明](#tasks-表字段说明)
4. [关键字段语义与取值范围](#关键字段语义与取值范围)
5. [历史增量迁移逻辑与兼容性](#历史增量迁移逻辑与兼容性)
6. [样例记录 JSON 表示](#样例记录-json-表示)
7. [索引策略与查询性能](#索引策略与查询性能)
8. [选择本地 SQLite 而非外部数据库的原因](#选择本地-sqlite-而非外部数据库的原因)
9. [data/queue.db 的纳入范围与备份注意事项](#dataqueue-db-的纳入范围与备份注意事项)

## 引言

`tasks` 表是任务发布队列的核心持久化结构，用于记录每个素材从入队、执行到完成或失败的完整生命周期。它由 `TaskQueue` 在进程启动时初始化，并通过 SQLite 保存在运行机器的本地文件系统上。对外暴露的 Python API 包括入队、认领、进度上报、成功/失败标记、重试和取消等。

本章节聚焦 `tasks` 表的 schema 定义、字段含义、状态流转、索引设计和运维注意事项，帮助读者理解队列如何可靠地管理多平台素材投放任务。

**章节来源**
- [queue.py:1-247](file://publisher/queue.py#L1-L247)
- [models.py:1-48](file://publisher/models.py#L1-L48)

## 存储载体与建表 SQL

### 存储载体

队列使用内置 `sqlite3` 驱动连接目标数据库路径，并在连接对象上启用 `check_same_thread=False` 与事务超时时间 `timeout=30`；同时在首次创建后把日志模式设置为 `WAL`。这些配置使多 writer / reader 场景下的并发访问更安全，并减少锁竞争。

### 完整建表脚本

以下语句等价于代码中定义的主 schema：

```sql
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL,
    account TEXT NOT NULL,
    video_path TEXT NOT NULL,
    cover_path TEXT,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    extra TEXT NOT NULL DEFAULT '{}',
    dry_run INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 2,
    next_run_at REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    result_url TEXT NOT NULL DEFAULT '',
    result_message TEXT NOT NULL DEFAULT '',
    screenshot TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    step TEXT NOT NULL DEFAULT '',
    progress INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tasks_claim ON tasks(status, next_run_at, id);
```

其中 `PRAGMA table_info(tasks)` 只返回列名集合，因此后续 `ALTER TABLE ADD COLUMN` 只能安全追加列，无法修改已有列的数据类型或约束。

**章节来源**
- [queue.py:13-45](file://publisher/queue.py#L13-L45)

## tasks 表字段说明

下表列出 `tasks` 表的全部字段及其语义、类型、默认值与约束。为便于对照，右侧同时给出典型数据来源。

| 字段 | 类型 | 约束与默认值 | 含义与取值范围 |
|---|---|---|---|
| `id` | INTEGER | `PRIMARY KEY AUTOINCREMENT` | 自增主键，对应任务标识 `task_id`，唯一且非空 |
| `platform` | TEXT | `NOT NULL` | 目标内容平台的名称，例如 Bilibili、抖音 |
| `account` | TEXT | `NOT NULL` | 账号名称或账号标识 |
| `video_path` | TEXT | `NOT NULL` | 经绝对路径解析后的视频文件路径 |
| `cover_path` | TEXT | 可空 | 封面文件路径；未提供时为 NULL |
| `title` | TEXT | `NOT NULL` | 标题文案 |
| `description` | TEXT | `NOT NULL DEFAULT ''` | 描述文案，默认为空字符串 |
| `tags` | TEXT | `NOT NULL DEFAULT '[]'` | JSON 数组文本，保存标签列表 |
| `extra` | TEXT | `NOT NULL DEFAULT '{}'` | JSON 对象文本，保存额外业务参数 |
| `dry_run` | INTEGER | `NOT NULL DEFAULT 0` | 0 表示真实执行，1 表示仅预览 |
| `status` | TEXT | `NOT NULL DEFAULT 'pending'` | 任务状态，见下节状态语义 |
| `attempts` | INTEGER | `NOT NULL DEFAULT 0` | 已尝试次数，每次认领时递增 |
| `max_attempts` | INTEGER | `NOT NULL DEFAULT 2` | 允许的最大重试次数 |
| `next_run_at` | REAL | `NOT NULL DEFAULT 0` | Unix 秒级时间戳，表示最早可执行时间 |
| `created_at` | REAL | `NOT NULL` | 任务入队的 Unix 秒级时间戳 |
| `started_at` | REAL | 可空 | 被认领开始执行的 Unix 秒级时间戳 |
| `finished_at` | REAL | 可空 | 成功或失败时的终止时间戳 |
| `result_url` | TEXT | `NOT NULL DEFAULT ''` | 发布结果链接，如视频 URL |
| `result_message` | TEXT | `NOT NULL DEFAULT ''` | 结果提示信息 |
| `screenshot` | TEXT | `NOT NULL DEFAULT ''` | 截图路径或描述 |
| `error` | TEXT | `NOT NULL DEFAULT ''` | 错误信息文本 |
| `step` | TEXT | `NOT NULL DEFAULT ''` | 当前步骤描述，如“开始执行”“已完成”“等待重试”“发布失败” |
| `progress` | INTEGER | `NOT NULL DEFAULT 0` | 步骤进度百分比，通常为 0~100 |

注意：`PublishTask` 数据类只显式携带 `platform、video_path、title、account、cover_path、description、tags、extra、dry_run、id`，但数据库中的 `status、attempts、max_attempts、next_run_at、created_at、started_at、finished_at、result_url、result_message、screenshot、error、step、progress` 均由队列写入并参与调度与查询。

**章节来源**
- [queue.py:13-45](file://publisher/queue.py#L13-L45)
- [queue.py:47-87](file://publisher/queue.py#L47-L87)
- [queue.py:93-116](file://publisher/queue.py#L93-L116)
- [queue.py:213-226](file://publisher/queue.py#L213-L226)
- [models.py:7-23](file://publisher/models.py#L7-L23)

## 关键字段语义与取值范围

### 状态：pending、running、success、failed、canceled

当前 schema 及实现实际维护的状态集合是：`pending`、`running`、success、`failed`、`canceled`。

| 状态 | 常见触发位置 | 语义 |
|---|---|---|
| `pending` | 入队、重试、异常重启后的清洗 | 尚未被认领执行，或失败后计划稍后重试 |
| `running` | 认领成功时立即写入 | 正在执行中 |
| `success` | 成功标记 | 任务已成功结束 |
| `failed` | 不再满足重试条件时 | 最终失败 |
| `canceled` | 取消接口 | 主动终止排队任务 |

需要注意的是，常量 `VALID_STATUSES` 的定义包含 `success`，而文档目标中的 `retry` 并不是独立存储状态；重试通过把 `status` 恢复为 `pending` 并设置 `next_run_at` 未来时间点来实现。调用方若传入不在实现范围内的状态，当前 API 没有统一的枚举校验，状态变化直接跟随各 `UPDATE` 语句执行。

### step 与 progress

`step` 记录人类可读的步骤名称，例如开始执行、等待重试、已完成、发布失败。`progress` 以整数表示当前进度，通常用 0 表示初始阶段、100 表示完成，可通过进度更新方法覆盖指定值；当未显式传入进度时，只更新步骤名称。

### next_run_at

`next_run_at` 决定任务何时可以被再次认领：只有 `next_run_at <= now` 的任务才会进入候选集，并按 `id` 升序取出最早的一条。失败后可重试的任务会把该值设为当前时间加重试延迟，从而实现延迟重入队。

### error 与 result

`error` 保留最近一次错误或回滚信息；成功时会把 `error` 清空。结果信息分别放在 `result_url` 与 `result_message` 中，`screenshot` 则保留截图路径或摘要，这三者共同构成任务的可视结果。

### task_id

应用侧使用 `task_id` 概念引用 `tasks.id`。入队成功后，SQL 插入语句返回的 `lastrowid` 即被转为 Python 整数任务 ID，随后作为事件负载通知前端和其他组件。

```mermaid
stateDiagram-v2
    [*] --> pending : "入队"
    pending --> running : "认领且未超过重试次数"
    running --> success : "完成"
    running --> pending : "失败且仍可重试"
    running --> failed : "达到最大尝试次数"
    pending --> canceled : "主动取消"
    pending --> failed : "其他终结场景"
    success --> [*]
    canceled --> [*]
    failed --> [*]
```

[该图展示任务状态的概念流转，不直接绑定具体源码行，因此不提供图表来源]

**章节来源**
- [queue.py:9](file://publisher/queue.py#L9)
- [queue.py:110-155](file://publisher/queue.py#L110-L155)
- [queue.py:161-200](file://publisher/queue.py#L161-L200)
- [queue.py:201-226](file://publisher/queue.py#L201-L226)
- [models.py:7-23](file://publisher/models.py#L7-L23)

## 历史增量迁移逻辑与兼容性

### 迁移时机

迁移逻辑位于 `TaskQueue.__init__` 中，因此每次实例化队列、建立新连接时都会检查并补齐缺失列。这意味着：

1. 首次启动会在 `data/queue.db` 中执行主 `CREATE TABLE IF NOT EXISTS`。
2. 读取表结构后进行列存在性判断。
3. 逐条对缺失列执行 `ALTER TABLE ADD COLUMN ... NOT NULL DEFAULT ...`。
4. 统一把残留的 `running` 任务重置为 `pending`，并把 `next_run_at` 归零，以便它们能在下次调度中被重新认领。
5. 提交事务，使 schema 变更生效。

### 兼容性保证

- **新增列带默认值**：所有历史新增字段都声明了 `DEFAULT`，因此旧数据库不会因 `NOT NULL` 约束抛出错误。
- **幂等检查**：只有在 `PRAGMA table_info(tasks)` 的结果中确实缺少列时才追加列。
- **兼容旧数据**：由于默认值机制，历史行在补列后会填充空字符串、`[]`、`{}`、`0` 等合理初始值。
- **运行时自愈**：即使程序崩溃导致任务停留在 `running`，下一次启动也会自动清洗为 `pending`，避免任务永久丢失。

需要强调一个限制：SQLite 不支持原地删除或改列类型。因此未来如需改名或调整类型，应采用新建临时表、复制数据、交换表名、删除旧表的方式，而不能继续依赖简单的 `ALTER COLUMN`。

```mermaid
flowchart TD
    Start["打开数据库连接"] --> SetWAL["设置 WAL 日志模式"]
    SetWAL --> CreateTable["执行 CREATE TABLE IF NOT EXISTS"]
    CreateTable --> ReadInfo["读取表结构列集合"]
    ReadInfo --> HasStep{"是否存在 step？"}
    HasStep -->|否| AddStep["ADD COLUMN step TEXT NOT NULL DEFAULT ''"]
    HasStep -->|是| HasProgress
    AddStep --> HasProgress{"是否存在 progress？"}
    HasProgress -->|否| AddProgress["ADD COLUMN progress INTEGER NOT NULL DEFAULT 0"]
    HasProgress -->|是| Reclaim
    AddProgress --> Reclaim["修复残留 running 任务"]
    Reclaim --> Commit["提交并解锁"]
    Commit --> End["队列就绪"]
```

**图表来源**
- [queue.py:47-70](file://publisher/queue.py#L47-L70)

**章节来源**
- [queue.py:47-70](file://publisher/queue.py#L47-L70)

## 样例记录 JSON 表示

下面是一条经过序列化后的 `tasks` 记录示例。时间字段采用 Unix 浮点秒，`tags` 与 `extra` 为 JSON 字符串，`step` 和 `progress` 反映调度阶段的中间状态。

```json
{
  "id": 42,
  "platform": "bilibili",
  "account": "example-user",
  "video_path": "/data/inbox/2026-12-25/sample_5s.mp4",
  "cover_path": "/data/inbox/2026-12-25/sample_cover_16x9_1920x1080.jpg",
  "title": "部署测试视频",
  "description": "来自采集样本的自动化发布用例",
  "tags": "[\"测试\", \"演示\"]",
  "extra": "{}",
  "dry_run": 0,
  "status": "running",
  "attempts": 1,
  "max_attempts": 2,
  "next_run_at": 1766588000.123456,
  "created_at": 1766587900.0,
  "started_at": 1766588010.0,
  "finished_at": null,
  "result_url": "",
  "result_message": "",
  "screenshot": "",
  "error": "",
  "step": "开始执行",
  "progress": 0
}
```

该 JSON 中的数值型时间戳可直接比较；若要构造失败后重试的记录，应把 `status` 改回 `pending`、增大 `next_run_at` 并清空 `started_at`，否则任务将不再匹配认领条件。

**章节来源**
- [queue.py:13-45](file://publisher/queue.py#L13-L45)
- [queue.py:110-155](file://publisher/queue.py#L110-L155)
- [queue.py:161-200](file://publisher/queue.py#L161-L200)

## 索引策略与查询性能

### 设计目的

主索引 `idx_tasks_claim` 由 `(status, next_run_at, id)` 三列组成，主要服务于两个高频查询：

1. 按 `status='pending'` 筛选待办任务；
2. 再按 `next_run_at <= now` 做范围比较；
3. 最后按 `id ASC` 选取最早加入的任务。

这个顺序既过滤出有效工作集，又保证任务按入队顺序优先执行。

### 其他查询情况

- 精确按 `id` 查询时使用主键 `id` 索引。
- 列出某状态的任务、统计各类状态数量等操作会扫描剩余列并排序。对于大量历史数据，建议在 `id DESC` 的场景保持现有 `ORDER BY id` 风格，并考虑按业务需求增加辅助索引。
- 重复任务检查基于 `platform、account、video_path` 三元组进行，若该组合频繁查询，可在未来评估是否增加唯一约束或索引以避免重复入队。

```mermaid
erDiagram
  TASKS {
    integer id PK
    text platform
    text account
    text video_path
    text cover_path
    text title
    text description
    text tags
    text extra
    integer dry_run
    text status
    integer attempts
    integer max_attempts
    real next_run_at
    real created_at
    real started_at
    real finished_at
    text result_url
    text result_message
    text screenshot
    text error
    text step
    integer progress
  }
```

**图表来源**
- [queue.py:13-35](file://publisher/queue.py#L13-L35)

**章节来源**
- [queue.py:35-36](file://publisher/queue.py#L35-L36)
- [queue.py:110-155](file://publisher/queue.py#L110-L155)
- [queue.py:183-200](file://publisher/queue.py#L183-L200)

## 选择本地 SQLite 而非外部数据库的原因

### 单机自托管

该队列服务是单主机、本地调度的发布工具。其调用链集中在本地插件、浏览器实例与文件系统之间，不涉及跨机器共享写端，因此不需要分布式事务或高可用集群能力。

### 零运维成本

使用内置 SQLite 意味着：

- 无需安装、配置和守护外部数据库服务；
- 配置文件不暴露认证凭据；
- 进程退出时数据库文件仍存在磁盘上；
- 部署形态更简单，适合个人或小团队工具。

### 与 Playwright 同进程

浏览器自动化模块与任务处理流程处于同一进程，Playwright 启动、会话管理与截图输出都与队列在同一套资源空间内运行。队列仅负责结构化状态持久化与轻量并发控制；把浏览器扩展为另一个远程数据库客户端会增加连接池、故障隔离、版本迁移和排障复杂度。在当前单机场景中，使用本地 WAL 模式的 SQLite 可以在正确加锁的前提下获得足够吞吐量。

### 权衡

- 优势：部署简单、调试方便、文件即可拷贝迁移。
- 风险：大表下全表扫描与长事务可能放大锁竞争；因此当前实现通过 `with self._lock`、事务超时、短事务和 WAL 缓解压力。
- 建议：若未来改为外部数据库，应保持相同的列名、默认值和状态语义，以避免 API 行为变化。

[本节为架构决策说明，不直接分析具体源码行]

## data/queue.db 的纳入范围与备份注意事项

### Git 忽略策略

`.gitignore` 中的规则明确忽略 `/data/` 目录，并解释这是本地运行数据目录，用于存放浏览器 Cookie、队列 SQLite 文件、日志以及后台截图。因此 `data/queue.db` 属于运行时产物，不应提交到仓库。

需要注意忽略路径使用斜杠开头的写法，其根目录指向仓库顶层，而不是项目子目录。若构建脚本把数据库输出到其他路径，也应在仓库级别统一排除。

### 备份注意事项

- **停止或锁定时务再备份**：虽然启用了 WAL 模式，但仍在 `TaskQueue` 内部持有连接与事务锁。最佳做法是在关闭队列实例后复制文件，或在数据库空闲时执行快照。
- **不要只备份片段**：SQLite 在 WAL 模式下可能还产生日志文件，应从数据库进程所在目录整体备份所需文件，并记录对应进程版本与表结构版本。
- **备份元数据**：除 `queue.db` 外，还应保留浏览器档案、截图目录与相关日志，以便还原任务上下文。
- **校验后再替换**：恢复前检查文件大小与 SQLite 头部，并先备份原文件，防止损坏覆盖。
- **敏感路径脱敏**：`video_path`、`cover_path` 和 `extra` 中可能包含服务器内网路径，备份文件在分享前应清理或脱敏。

**章节来源**
- [.gitignore:1-32](file://.gitignore#L1-L32)
- [queue.py:47-70](file://publisher/queue.py#L47-L70)
- [queue.py:110-155](file://publisher/queue.py#L110-L155)