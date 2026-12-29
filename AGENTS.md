# AGENTS.md — 项目说明与协作规范

面向 AI 编码助手与维护者的项目导览、运行方式、架构约定与安全红线。
面向使用者的完整功能说明与参数选项见同目录 [FEATURES.md](FEATURES.md)（新增或调整功能时请同步更新该文档）。

## 1. 项目概览

- **定位**：本地视频 + 封面自动发布工作台。以插件支持抖音（Douyin）与哔哩哔哩（Bilibili），支持 CLI 与本地 Web 工作台（实时预览、任务监控、实时操作画面、扫码登录、Worker 控制）。
- **技术栈**：Python 3.10+（当前环境 3.11）、Playwright（sync API，优先本机 Chrome 持久化档案）、SQLite 任务队列、FastAPI + Uvicorn 内嵌 Web UI、原生 HTML/JS 单页前端（无前端构建步骤）。
- **平台要求**：主要在 Windows 上运行（Git Bash / PowerShell 均可）。

## 2. 目录与模块职责

```
publisher/
  __main__.py / cli.py    CLI 入口（python -m publisher ...）
  config.py               config.yaml 加载、默认配置合并、账号与档案路径解析
  models.py               PublishTask / PublishOptions / PublishResult 数据模型
  browser.py              persistent_context：Chrome 持久化档案、窗口模式（dev/online）、CDP 端口
  plugins.py              PlatformPlugin 抽象基类与插件发现（内置、entry_points、plugin_dirs）
  scanner.py              递归素材扫描、四级公共配置深合并、通用封面识别、生成 PublishTask
  queue.py                SQLite 任务队列（data/queue.db），任务状态与重试
  worker.py               Worker 调度循环、浏览器锁、CDP 实时流事件发布、账号登录态检测
  events.py               进程内事件总线 bus（SSE 推送任务/日志/登录态/实时流事件）
  web/
    app.py                FastAPI 路由、SSE、扫描与入队、Worker 生命周期、/api/live/mjpg/{task_id}
    live_stream.py        CDP Page.startScreencast 采集与 MJPEG 订阅分发（LiveStreamHub）
    static/index.html     单页 Web UI（修改后浏览器刷新即生效，无需重启服务）
    static/material_picker.html  素材选择器页（/picker，上传素材弹窗内嵌，独立打开也可用）
plugins/
  _common.py              多选择器容错、可见元素优先、文件注入等通用辅助函数
  douyin/plugin.py        抖音上传插件
  bilibili/plugin.py      B站投稿插件
custom_plugins/_template.py  外部插件模板（去掉文件名前导下划线即可被 plugin_dirs 加载）
config.yaml / config.example.yaml  本地运行配置 / 配置模板
inbox/                    默认素材投放目录（用户素材不入 git）
data/                     浏览器档案（含 Cookie）、queue.db、截图与日志（不入 git）
```

## 3. 常用运行命令

在项目根目录执行：

```bash
# 启动 Web 工作台（默认 http://127.0.0.1:<web.port>，端口在 config.yaml 的 web.port 配置，缺省 8766）
python -m publisher web
python -m publisher.web --port 8766 --open
# 一键启动脚本（Windows 双击 start.bat 或命令行 start.bat；Git Bash 用 ./start.sh）
# 自动挑选带依赖的 Python（优先 .venv），缺依赖自动 pip 安装，服务已在运行则只打开浏览器；--no-open 不弹浏览器
start.bat
./start.sh --no-open

# CLI
python -m publisher init                     # 初始化配置与目录
python -m publisher plugins                  # 查看已发现插件
python -m publisher login --all              # 打开有头浏览器扫码登录（档案存于 data/profiles/）
python -m publisher check                    # 检查账号 Cookie 登录态
python -m publisher scan inbox               # 扫描素材（默认递归），--no-recursive 关闭递归
python -m publisher scan inbox --enqueue     # 扫描并写入队列
python -m publisher run --dry-run            # 运行队列（--dry-run 填完表单不点发布）
python -m publisher status                   # 查看队列状态
```

环境注意：

- **Windows 中文输出乱码**：在 Git Bash 里跑临时 Python 脚本时，用 `PYTHONIOENCODING=utf-8 python -X utf8 ...` 并将输出重定向到 UTF-8 临时文件再 `cat`，避免控制台 GBK 解码错误；用完清理临时文件。
- **改前端 vs 改后端**：`index.html` 每次请求实时读取，刷新页面即可；修改任何 Python 文件后必须重启 Web 服务才生效。
- **重启 Web 的副作用**：Web 内嵌 Worker 随进程退出。重启后需调用 `POST /api/worker/start`（或 Web 界面按钮）按原参数恢复 Worker 运行，不要改变用户原有的 Worker 配置。

## 4. 素材扫描与配置继承（`publisher/scanner.py`）

### 优先级（低 → 高，深合并）

1. 全局 `config.yaml` 中的 `defaults`（封面相对路径相对 `config.yaml` 目录解析）
2. 上级目录公共配置（如 `inbox/common.yaml`）
3. 更深层 / 所在目录公共配置（如 `inbox/系列A/公共配置.yaml`）
4. 视频专属配置（`<视频同名>.yaml` / `.yml` / `.json`；单视频目录额外兼容 `meta.yaml` / `metadata.yaml`）

- **公共配置文件名白名单**：`common.yaml/.yml/.json`、`公共配置.yaml/.yml/.json`、`_common.yaml/.yml`、`default.yaml`、`defaults.yaml`。像 `文案配置示例.yaml`、`公共配置示例.yaml`、`config.yaml` 这类名字**不会**被当作公共配置加载，新增公共配置支持时必须显式加入 `COMMON_FILENAMES`。
- **合并规则**：普通字段就近覆盖；`tags` 列表追加并去重；`cover` / `cover_43` / `cover_169` / `cover_34` 设为 `null` 或 `""` 可清除上级继承值。
- **封面路径解析**：每一层的封面相对路径在合并前按**该 YAML 所在目录**解析为绝对路径；文件不存在时丢弃该键并记录 warning，保留上级有效封面。
- **标题占位符**：支持 `{dir}`（所在目录名）、`{parent}`（上级目录名）、`{stem}`（视频文件名去扩展名）、`{n}` / `{nn}`（目录内序号），使用字符串 `.replace` 实现，标题本身含 `{}` 也不会报错。
- **通用文件名自动识别**（无需 yaml 也能配对，就近目录优先、向上继承）：
  - 主封面：`cover.*`、`thumb.*`、`thumbnail.*`（扩展名支持 jpg/jpeg/png/webp）
  - 4:3 横封面：`cover_43.*`、`cover_4x3.*`、`cover_4_3.*`
  - 抖音 3:4 竖封面：`cover_34.*`、`cover_3x4.*`、`cover_3_4.*`
  - B站 16:9 封面：`cover_169.*`、`cover_16x9.*`、`cover_16_9.*`
  - 视频通用名：`video.mp4`（及 `video1.mp4` 等数字后缀）若未配置 `title`，自动用所在文件夹名作为标题。
- **配置优先级提示**：`PublishTask.extra` 会带上平台覆盖项，`platforms.<name>.enabled: false` 可跳过该平台；入队时 `platform_overrides` 中除 `title/tags/account` 外写入 `extra`，封面覆盖 `cover_path`。

## 5. 平台插件约定

- 实现 `publisher.plugins.PlatformPlugin`：`name`、`validate`、`publish` 必须实现；模块底部暴露 `PLUGIN = ...`。
- 发现方式：内置 `plugins.<name>.plugin`、`pyproject.toml` entry_points（`video_publisher.platforms`）、`config.yaml` 的 `plugin_dirs`（如 `custom_plugins`）目录下非 `_` 开头的 `.py` 文件。
- **文件上传**：统一使用 `set_input_files`（配合 `plugins/_common.py` 的 `set_file_first` / `wait_and_set_file`，兼容子 frame 异步挂载）。**不要**通过点击“上传封面/更换封面”按钮来触发文件选择——那会弹出原生文件对话框，阻塞自动化并干扰用户。
- **抖音要点**：横封面 `cover_43`（4:3）与竖封面 `cover_34`（3:4）分开上传；`cover` 作为兜底；自主声明 `declaration` 支持完整文案或简称归一化，通过 `label.semi-radio` 选择后点“确定”。
- **B站要点**：个人空间 16:9 封面（`cover` / `cover_169`）与首页推荐 4:3 封面（`cover_43`）分开上传；上传完成后站点会自动填充标签/推荐分区，插件先用 `.tag-pre-wrp .label-item-v2-container svg.close` 清空自动标签再按配置 `tags` 重填；分区通过 `.video-human-type .select-controller` 打开 `.drop-list-v2-container.human-type-list` 面板，在面板内点选 `.item-cont-main` 精确匹配配置的 `category`（覆盖自动推荐；未配置 category 时保留自动推荐）；`copyright`（1 原创 / 2 转载，转载配 `source`）、`declaration`（`.bcc-select` 下拉中选 `.bcc-option`）需校验回显，失败要重试。
- **dry-run 分支**：所有插件必须在 `options.dry_run` 为 `True` 时于最终发布按钮之前返回 `PublishResult(success=True, ..., data={"dry_run": True})`，绝不能点击发布/投稿按钮。

## 6. 实时执行画面架构（CDP 投屏，非截图轮询）

- Worker 每次执行任务时为 Chrome 分配空闲本地端口并传入 `--remote-debugging-port=<port>`，开启 `--disable-backgrounding-occluded-windows` 等防节流参数（因此 `online` 模式最小化窗口也能持续出帧），通过 `Target.getTargetInfo` 取 `target_id`，经 `bus` 广播 `live_stream` started/stopped。
- `LiveStreamHub` 订阅总线，用独立守护线程 + `websockets.sync.client` **直连 CDP WebSocket**（不要改用跨线程 Playwright greenlet session，避免回调时序与 TargetClosed 噪音），发送 `Page.startScreencast` 并逐帧立即 `screencastFrameAck`。
- **清晰度**：用户屏幕为 4K + 150% 缩放，浏览器原生物理帧可达 3840×1886。必须传 `maxWidth: 3840, maxHeight: 2160` 保持原生分辨率，否则会缩放变糊。
- 质量档位（`QUALITY_PRESETS`）：
  - `png`（默认）：原生尺寸无损 PNG，清晰度和截图一致；
  - `hd`：原生尺寸 JPEG quality=92；
  - `sd`：1920×1200 JPEG quality=75，省带宽。
- MJPEG 通过 `StreamingResponse` 分发，每帧 part 头写对应 `Content-Type`；订阅队列 `maxsize=2`，满则丢旧帧放新帧保证零延迟；切档位通过关闭当前 ws 触发外层重连应用新参数。
- 前端 `<img>` 在流式模式下**不要反复重设 `src`**（会断流重连）；流结束（任务完成或无订阅者空闲超时）自动回落到任务最新截图。
- 用户偏好：实时预览要连续流而非截图轮询，默认 `png` 原生全像素无损画质，不要擅自改低默认分辨率。

## 7. 测试与安全红线（必须遵守）

1. **严禁擅自真实发布**：任何自动化测试、插件联调一律 `dry_run=True`（Worker 参数 `dry_run_override=True`），不得点击抖音“发布”或 B站“立即投稿”，除非用户当场明确授权。
2. **Worker 状态与参数恢复**：测试结束后必须恢复原 Worker 配置并保持运行状态。用户基准配置：
   `workers=1, headless=False, browser_mode='online', dry_run_override=True, hold_seconds=0.0, mode='daemon'`（具体以测试前读取到的实时状态为准，测试前先记录）。
3. **队列清理**：用户会并发自行入队任务。测试后**只能按自己创建的任务 ID 精确删除**测试任务，严禁按文件名、时间范围或状态批量删除他人任务。操作 SQLite 用 `data/queue.db`（表 `tasks`）。
4. **不干扰用户鼠标与焦点**：测试浏览器优先用 `browser_mode="online"`（最小化）或无头；不要抢焦点、不要移动真实鼠标、不要弹原生文件选择框。
5. **用户素材保护**：`inbox/` 下用户投放的视频、封面、配置文件属于用户私有数据，**严禁**未经用户明确要求删除、移动、覆盖或提交到 git。

### Web 接口与热更新约定（UI 重构后新增）

- **Worker 参数热更新**：`POST /api/worker/config`（字段 `workers` / `browser_mode` / `dry_run_override` / `hold_seconds`）运行中直接调 `Worker.update_options()` 在线生效并返回 `applied_live: true`，不再返回 409；`dry_run_override` 未传 key 与显式传 `null` 通过 `model_fields_set` / `exclude_unset` 区分。
- **安全总开关默认值**：`WebState` 初始化 `dry_run_override` 取 config.yaml 的 `web.dry_run_override`（未配置该键时默认 `True` 演练保护），UI 解除保护时设为 `None`（跟随任务标记），不在 UI 暴露 `False`（避免把存量演练任务强行变真发）。
- **运行设置持久化**：通过 `/api/worker/config` 或 `/api/worker/start` 修改的运行设置（`workers` / `browser_mode` / `dry_run_override` / `hold_seconds`）会由 `publisher.config.save_worker_opts_to_config` 写回 config.yaml（ruamel 保留注释、写前备份到 `data/config_backups/`、原子写；映射 `queue.workers`、`browser.mode`、`web.dry_run_override`、`web.hold_seconds`），下次启动 Web 工作台自动恢复，不再重置。`web.dry_run_override` 为空值表示跟随任务设置。
- **预检 / YAML 写回**：`POST /api/precheck` 不写库、返回每项状态与 `effective_dry_run`（综合 Worker 覆盖）；`POST /api/assets/save_yaml` 用 `ruamel.yaml` 写同名 sidecar（保留注释，先备份到 `data/yaml_backups/`），路径必须在 `state.allowed_write_roots`（默认 inbox + 已扫描目录）内。
- **素材目录选择与写回（inbox_dir）**：`POST /api/config/inbox_dir`（`{dir}`）把素材目录写入 `config.yaml` 的 `inbox_dir`（`publisher.config.save_inbox_dir_to_config`，ruamel 保留注释、原配置备份到 `data/config_backups/`、原子写；项目内目录写相对路径、项目外写绝对路径，不存在则新建），并即时更新 `WebState.default_inbox`、`cfg` 与允许读写根目录——`/api/upload`、默认 `/api/scan` 立刻改用新目录。`POST /api/fs/pick_folder`（`{initial?}`）在服务器本机弹出系统文件夹选择框：`publisher/web/folder_picker.py` 用**独立子进程**跑 tkinter（Tk 必须在主线程，不能塞进 uvicorn 线程池），Windows 加 `CREATE_NO_WINDOW`；同一时刻只允许一个选择框（冲突 409），用户取消返回 `{ok:true, cancelled:true}`，tkinter 不可用返回 501。前端「选择文件夹」成功后才调写入接口并重扫（不写配置的临时扫描仍走输入框 + 回车/「扫描」）。
- **任务元信息更新与删除**：`POST /api/tasks/update`（仅非 running，校验 `plugin.validate`，支持 `requeue` 重置排队）；`POST /api/tasks/delete`（仅删 DB 非 running 记录，绝不碰磁盘文件）。`queue.retry()` 限定 `status != 'running'`。`/api/state` 返回的 `tags`/`extra` 已解析为 JSON 对象/数组（默认 limit 200）。
- **素材选择器弹窗（上传素材）**：`GET /picker` 返回 `static/material_picker.html`；工作台「上传素材」按钮不再触发隐藏 file input，而是打开 `#pickerMask` 里的 iframe（`/picker?t=...` 每次重载拿干净列表，加载完 `contentWindow.focus()` 让 Ctrl+V 落进选择器）。选择器只接受与 `/api/upload` 白名单一致的类型（视频/图片/yaml·json），逐个 `POST /api/upload?filename=` 上传；结果用 `postMessage`（同源 `location.origin`）通知父页面：`{type:'materials:uploaded', uploaded, failed, errors}` / `{type:'materials:cancel'}`。父页面：全部成功才关闭弹窗，成功数 >0 时走 `refreshAssetsAfterUpload()` 刷新并勾选新素材；有失败时弹窗保持打开、失败项留在选择器列表里。拖拽到素材面板仍走原来的 `uploadFiles()` 直接上传。
- **选择器粘贴（Ctrl+V）**：选择器 `document` 监听 `paste`（输入框内不拦截，保留正常文字粘贴），从 `clipboardData.files/items` 取文件 → 剪贴板图片/截图（名字为空或 `image.png`/`blob.png` 且 lastModified 是刚刚）重命名为 `粘贴图片_YYYYMMDD_HHMMSS.png`，复制的真实文件保留原名，非白名单图片类型用 canvas 转 PNG，不支持的类型忽略并提示；工具栏「粘贴剪贴板」按钮用 `navigator.clipboard.read()` 兜底（被拒时提示按 Ctrl+V）。父页面在弹窗打开时若收到 `paste`（焦点还在父页面）会把文件转交给 iframe 的 `window.__pickerPasteFiles(files)`。
- **更换封面**：`POST /api/assets/cover?video_path=&slot=&filename=`（raw body 为图片，query 参数）——校验视频存在、`state.is_yaml_write_allowed(vp)`（否则 403）、slot ∈ `cover|cover_43|cover_169|cover_34`（也支持 `platform:<plat>` 写 `platforms.<plat>.cover`）、图片扩展名 jpg/jpeg/png/webp；图片存到**视频同目录**（重名 `_1` 不覆盖）。**WebP 自动转 PNG**：写入后用 `convert_webp_cover_to_png(dest)`（`run_in_threadpool` 调用，Pillow 已装且支持 webp）检查，扩展名为 `.webp` 或文件内容 `Image.format == WEBP` 时转为同目录同名 `.png`（保留透明通道，同名 png 已存在加 `_1`；`.webp` 源文件删除；扩展名是 png/jpg 但内容是 webp 时原地转 PNG 保留原名），转换失败返回 400 并删掉已写入的临时文件；响应带 `converted_from`（原 webp 文件名或 null），选择器/父页面 toast 据此提示「WebP 已转为 PNG」，之后 YAML 与入队都指向 png。再用 `save_asset_sidecar` 写该视频同名 YAML（`_clean_cover_value` 转相对路径、备份 `data/yaml_backups/`、没有 sidecar 则新建；写失败删除刚存的图片）。`/api/scan` 的 `cover_previews` 每项都带 `slot`（默认封面→`cover`、`* · 4:3`→`cover_43`、`* · 3:4`→`cover_34`、`* · 16:9`→`cover_169`、`* 封面`→`cover`）。前端入口有两处：① 素材抽屉 `[data-action="change-cover"][data-slot=...]`；② 封面预览弹窗底部「更换封面（label）」按钮（同一 action，带 `data-slot`，点击时若 `#modalMask` 开着必须先 `closeModal()` 再开选择器，因为预览弹窗 140 高于选择器 130）。两者都走 `openCoverPicker(vp, slot)` 打开 `/picker?mode=cover&slot=&video=&label=`；选择器 `COVER_MODE` 只收图片（`COVER_ALLOWED`）、单选 `selectedId`（卡片点击选中、`.zoom` 放大预览）、按钮「设为封面」→ `setCover()`；成功后 `postMessage {type:'cover:changed', video_path, slot, saved, name, converted_from, yaml_path, created}`，父页面 `scanAssets('refresh')` + 重建抽屉 + toast。`closePicker()` 必须把焦点从 iframe 还给 `pickerReturnFocus`/window，否则关闭后 Esc 落在 about:blank 里失灵。
- **前端单文件约定**：仍为原生零构建 `publisher/web/static/index.html`。素材编辑在内存 `drafts`（按 `video_path`）中维护，列表 DOM 用 `data-action` 事件委托避免 Windows 反斜杠路径/引号注入；任务列表通过签名比对跳过无变化重绘，SSE `task_progress` 只原地改 `[data-role="bar"]` / `[data-role="step"]` / `[data-role="pct"]`。测试 UI 时**必须用临时 `config.yaml`（独立 base_dir + 临时 inbox + 独立 data/queue.db）**，严禁对正式 `data/queue.db` 调用删除接口测试。
- **P1 界面结构约定（路径 chip / 批量浮条 / 队列置顶 / 抽屉分组）**：
  - **宽屏（`min-width: 1351px`）三栏独立滚动布局**：`body` 是 `height:100vh; overflow:hidden; display:flex; flex-direction:column`，`.layout` `flex:1; min-height:0; grid-template-rows:minmax(0,1fr)`；左栏 `#assetListWrap`、中栏 `#taskList`、右栏日志 `#logPanel .log-box` 各自 `flex:1; min-height:0; overflow-y:auto` 独立滚动（顶栏、路径 chip、筛选条件、任务操作条都固定在滚动区外）。批量浮条 `#assetFloatWrap` 是 `.col-left > .panel` 的 flex 尾部停靠条（宽屏下 `position: static`），位于 `#assetListWrap` **外侧下方**、不覆盖列表行。窄屏 `≤1350px` 自动回退为整页滚动。
  - `#assetPanel` 保持 `overflow: visible`（覆盖 `.panel` 的 `hidden`，否则路径 chip 弹层和底部批量弹层会被面板边缘裁切）；弹层走 `--z-popover: 45`。新增任何固定高度/最小高度（如 `min-height:600px`）都不要加回 `.layout` / `.col-resizer`，否则会撑破一屏高度。
  - 目录相关原 ID `#scanDir` / `#scanRecursive` / `#btnPickFolder` / `#inboxDirStatus` 都在路径弹层 `#pathPop` 内（DOM 常驻不销毁）。临时扫描（`scan-assets`、`scan-input-close`、`scanDir` 回车）不改 `config.yaml` 的 `inbox_dir`；只有 `saveInboxDir`（系统选文件夹或「改为上传保存目录」）写配置并在成功后 `closeAllPops()`。chip 的黄点/黄框由 `updateInboxDirStatus()` 在 `curScan !== savedInboxDir` 时点亮，改动 `scanDir` 同步逻辑时必须保留它。
  - 底部批量条左侧的 `#assetFloatCheck` 是全选/取消全选复选框（三态：全中=checked、部分选=indeterminate、当前筛选无勾选=unchecked），由 `syncAssetFloatCheck()` 维护状态，作用域为当前 `filteredAssets()`（取消则清空全部已选）。日志框「自动滚动」已改为智能跟随：用户向上滚动离开底部 28px 以上自动取消勾选、新日志不拽滚动条且顶部裁剪行按高度补偿 `scrollTop`；滚回底部自动恢复勾选，手动勾选立即吸底。SSE `hello` 历史日志后端推送最近 500 条（改 `app.py` 需重启 Web）。
  - 批量控件 `#bulkPlatforms` / `#bulkTitleTpl` / `#bulkAddTags` / `#bulkActionHint` / `#selCountLabel` / `#btnEnqueueSelected` 都在 `#bulkEditPop` 或底部浮条里**常驻 DOM、只切 `.show`/`display`**，绝不能销毁或重建这些节点。入队去重分两套互不影响的开关：① **批量开关** `allowDupEnqueue`（全局，持久化 `localStorage['wbAllowDupEnqueue']`，仅用于 `enqueue-selected` 批量入队与批量预检）——勾选框带 `data-allow-dup` 属性，共 3 处（素材库筛选栏下方 `#allowDupHint` 旁、底部浮条、批量编辑弹层），由 `syncAllowDupUI()` 同步；② **单素材开关** `assetAllowDup`（`Map<video_path, true>`，仅本次页面会话有效，入队成功后自动 `delete`）——只用于该素材的抽屉入队、行内 `enqueue-one` 入队、抽屉预检，抽屉底部勾选框带 `data-asset-allow-dup`，渲染时按 `isAssetAllowDup(a.video_path)` 设 `checked`，不再调用 `syncAllowDupUI()`。`precheckItems(items, force=allowDupEnqueue)` 与 `enqueueFlow(targetAssets, successCloseDrawer=false, force=allowDupEnqueue)` 通过 `force` 参数区分来源，`/api/precheck`、`/api/enqueue` 的 `force` 即由它传入；旧的 `#bulkDedup` 已移除，不要再恢复。`#assetFloatWrap` 的显隐统一由 `renderEnqueueBtnText()` 根据 `selected.size > 0` 控制（入队成功会自动取消已入队素材勾选从而收起浮条）。
  - 队列卡片 `running` 在 `visibleTasks()` 里用稳定排序置顶；卡片操作按钮用 `opacity` + `:hover` / `:focus-within` 显隐（不要 `visibility:hidden` 或 `display:none` 切换，保留宽度避免重排且键盘 Tab 可聚焦触发）。
  - 素材抽屉四组 `<details class="coll" open>`（媒体/封面/文案/平台参数）保持全部 `data-df` 输入与 `#titleLenHint` 原 ID；继承链 `.src-chip` 用 `data-action="copy-path"` 复制完整来源路径。
- **窄屏 Grid 与 popover 防溢出约定**：窄屏（`≤1350px`）媒体查询的列宽必须写 `minmax(0, 1fr)` 且 `.col-left/.col-mid/.col-right` 基础样式带 `min-width: 0`（防止 `1fr` = `minmax(auto,1fr)` 被不换行内容撑出横向滚动）。所有顶栏/局部 popover 打开时必须走 `togglePop()`（内部调用 `fitPopover()`）：若弹层超出视口左右 8px 边距会自动向内夹取并固定当前宽度，关闭重开时清内联位置重新计算，保证顶栏换行或超窄屏下不伸出屏幕外。
- **P2 引导条与 token 约定**：`theme.css` 现含间距 `--sp-1..6`（4/8/12/16/20/24px）、圆角 `--radius-xs/sm/md/lg/xl/pill`（4/6/8/10/12/999px）、阴影 `--shadow-sm/md/pop/lg/modal/drawer` 与字号 `--fs-11..15`；新增 CSS 优先引用令牌，批量替换令牌时必须保持像素值不变。新手引导条 `#guideBar`（顶栏下方细条，四步：选目录/登录账号/选素材/启动 Worker）由 `renderGuide()` 按 `assets.length`、`accounts` 已登录数、`selected.size`、`worker.running` 计算状态，通过签名缓存避免重复重绘；点 `×` 关闭写 `localStorage.wbGuideDismissed='1'`，「运行设置」弹层里有「重新显示」按钮清除该标记；点步骤用 `data-action="guide-step" data-step="dir|login|asset|worker"` 复用现有 popover / 聚焦 / `#btnWorkerToggle` 点击逻辑，不改后端接口。
- **前端主题与图标约定**：`static/theme.css` 是主工作台（`index.html`）和素材选择器（`material_picker.html`）共用的设计令牌与基础样式（Dark-tech 深色风，不用 `backdrop-filter` 毛玻璃），定义颜色（含 `--green-text`/`--amber-text`/`--red-text`/`--accent-text` 等状态文字色）、圆角、字号、`--z-*` 层级与 `--focus-ring`；**JS 动态生成的内联提示色也写 `var(--...)`，不要写死 hex**，新增颜色令牌放 `theme.css`。图标统一走 `static/icons.js` 的 `AppIcon(name, size)`（Lucide 本地子集，只保留实际用到的图标，增删图标同步更新顶部注释数量）：静态按钮用 `data-icon="..."`（页面底部统一注入），动态 HTML 用 `ico(...)` / 选择器里的 `svg(...)`；两页均内联 data-URI favicon 避免 `/favicon.ico` 404。
- **层级（z-index）约定（低→高）**：顶栏 40（`--z-sticky`）< 局部浮层 popover 45（`--z-popover`，如顶栏「运行设置」下拉，局部非模态，不进 `.modal-mask`）< 实时画面最大化 90 < 抽屉遮罩 110 < 抽屉 115 < 素材选择器弹窗 130（`.modal-mask.picker-mask`，必须带双类提高优先级，否则会被 `.modal-mask` 的 140 覆盖）< 预览弹窗 `.modal-mask` 140（要盖在抽屉上，抽屉里的封面/视频/截图预览才不会被挡）< 二次确认 `.confirm-mask` 160 < toast / 顶部进度条 200。Esc 关闭顺序：**已打开的局部 popover** → 确认 → 预览弹窗 → 选择器弹窗 → 抽屉 → 实时画面最大化。预览弹窗和二次确认打开时聚焦弹窗内按钮（确认默认聚焦「取消」），关闭归还触发元素焦点。

## 8. Git 与提交规范

- 仓库采用 `.gitignore` 白名单策略保护素材目录：`/inbox/*` 默认全部忽略，仅精确放行 `文案配置示例.yaml`、`公共配置示例.yaml` 以及 `inbox/2026-12-25/` 下已改名的 `sample_*` 测试素材。
- 用户后续往 `inbox/` 任意位置（包括 `2026-12-25/`）添加的文件都会被忽略；如果用户明确要求提交某个新素材，先在 `.gitignore` 加精确单文件白名单，不要整目录放开。
- `/data/` 绝对不入库（含登录 Cookie、SQLite 历史记录与后台截图）；`__pycache__/` 等构建缓存不入库。
- 本地运行配置 `config.yaml` 不入库（含个人素材目录/端口/并发等本机设置，模板见 `config.example.yaml`）；工具生成的 `*.miora` 产物也不入库。
- 提交前务必运行 `git status --short` 与 `git diff --cached --name-only` 逐一核对暂存文件清单，确认没有任何用户素材或 `data/` 文件混入；推荐使用显式文件列表 `git add <file...>`。
- 不修改用户全局 git config，不擅自 `git push` 到远程。
