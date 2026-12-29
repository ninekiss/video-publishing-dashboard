from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import yaml

from publisher import PROJECT_ROOT
from publisher.browser import persistent_context
from publisher.config import (
    DEFAULT_CONFIG,
    account_profile_dir,
    default_config_path,
    get_accounts,
    load_config,
    resolve_account_for_platform,
    resolve_from_base,
    resolve_web_bind,
    web_browse_url,
)
from publisher.models import PublishTask
from publisher.plugins import PlatformPlugin, discover_plugins, resolve_extra_plugin_dirs
from publisher.queue import TaskQueue, VALID_STATUSES
from publisher.scanner import build_task_for_platform, scan_directory
from publisher.worker import Worker


def _comma_list(value: str | None) -> list[str]:
    if not value:
        return []
    return [v.strip() for v in value.split(",") if v.strip()]


def _open_queue(cfg: dict) -> TaskQueue:
    return TaskQueue(Path(cfg["_base_dir"]) / "data" / "queue.db")


def _plugin_dirs(cfg: dict, args: argparse.Namespace) -> list[str]:
    return resolve_extra_plugin_dirs(cfg, getattr(args, "plugin_dir", None))


def cmd_init(args: argparse.Namespace) -> int:
    cfg_path = Path(args.config) if args.config else default_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    if cfg_path.exists() and not args.force:
        print(f"配置文件已存在（未覆盖）: {cfg_path}")
    else:
        with open(cfg_path, "w", encoding="utf-8") as f:
            yaml.safe_dump(DEFAULT_CONFIG, f, allow_unicode=True, sort_keys=False)
        print(f"已生成配置文件: {cfg_path}")

    base = cfg_path.resolve().parent
    (base / "inbox").mkdir(exist_ok=True)
    (base / "data" / "screenshots").mkdir(parents=True, exist_ok=True)
    (base / "data" / "logs").mkdir(parents=True, exist_ok=True)
    print(f"已创建素材投放目录: {base / 'inbox'}")
    print("下一步：1) python -m publisher login --all   2) 把视频放进 inbox 后执行 scan --enqueue   3) python -m publisher run")
    return 0


def cmd_plugins(cfg: dict, args: argparse.Namespace) -> int:
    plugins = discover_plugins(_plugin_dirs(cfg, args))
    print(f"共发现 {len(plugins)} 个平台插件：")
    for name, p in plugins.items():
        print(f"  - {name:<10} {p.display_name:<24} 上传页: {p.upload_url}")
    return 0


def _iter_target_accounts(cfg: dict, platform: str | None, account: str | None) -> list[tuple[str, dict]]:
    accounts = cfg.get("accounts") or {}
    out = []
    for name, acfg in accounts.items():
        if account and name != account:
            continue
        if platform and acfg.get("platform") != platform:
            continue
        out.append((name, acfg))
    if account and not out:
        raise SystemExit(f"配置中找不到账号 '{account}'")
    return out


def cmd_login(cfg: dict, args: argparse.Namespace) -> int:
    plugins = discover_plugins(_plugin_dirs(cfg, args))
    targets = _iter_target_accounts(cfg, args.platform, args.account)
    if args.all:
        targets = _iter_target_accounts(cfg, args.platform, None)
    if not targets:
        print("没有匹配的账号，请检查 config.yaml 的 accounts 配置。")
        return 1

    rc = 0
    for name, acfg in targets:
        platform = acfg["platform"]
        plugin = plugins.get(platform)
        if not plugin:
            print(f"未知平台插件: {platform}")
            rc = 1
            continue
        profile = account_profile_dir(cfg, name, acfg)
        print(f"\n=== 登录 {platform} 账号 '{name}'（浏览器档案: {profile}）===")
        with persistent_context(profile, headless=False, channel=(cfg.get("browser") or {}).get("channel", "chrome")) as context:
            page = context.pages[0] if context.pages else context.new_page()
            ok = plugin.login(context, page, timeout_seconds=args.timeout)
            if ok:
                try:
                    state_file = profile.parent / f"{profile.name}.storage_state.json"
                    context.storage_state(path=str(state_file))
                except Exception:
                    pass
            else:
                rc = 1
    return rc


def cmd_check(cfg: dict, args: argparse.Namespace) -> int:
    plugins = discover_plugins(_plugin_dirs(cfg, args))
    targets = _iter_target_accounts(cfg, args.platform, args.account)
    if not targets:
        print("没有匹配的账号。")
        return 1
    rc = 0
    for name, acfg in targets:
        platform = acfg["platform"]
        plugin = plugins.get(platform)
        if not plugin:
            print(f"  {name} ({platform}): 插件不存在")
            rc = 1
            continue
        profile = account_profile_dir(cfg, name, acfg)
        with persistent_context(profile, headless=True, channel=(cfg.get("browser") or {}).get("channel", "chrome")) as context:
            ok = plugin.is_logged_in(context)
        print(f"  {name} ({platform}): {'已登录' if ok else '未登录 / 登录已失效，请执行 login --account ' + name}")
        if not ok:
            rc = 1
    return rc


def _enqueue_built(cfg: dict, queue: TaskQueue, built: dict, max_attempts: int, force: bool) -> int | None:
    task = PublishTask(**built)
    if not force and queue.has_active(task.platform, task.account, task.video_path):
        print(f"  [跳过] 已有相同视频在队列中或已发布成功: {task.platform} {Path(task.video_path).name}")
        return None
    tid = queue.enqueue(task, max_attempts=max_attempts)
    mode = "DRY-RUN" if task.dry_run else "正式"
    print(f"  [入队 #{tid}] ({mode}) {task.platform}/{task.account} | {task.title}")
    return tid


def cmd_scan(cfg: dict, args: argparse.Namespace) -> int:
    directory = resolve_from_base(cfg, args.directory) if args.directory else resolve_from_base(cfg, cfg.get("inbox_dir", "inbox"))
    rec = bool(cfg.get("scan_recursive", True)) if getattr(args, "recursive", None) is None else bool(args.recursive)
    assets = scan_directory(directory, recursive=rec, cfg=cfg)
    if not assets:
        print(f"目录中没有找到视频文件: {directory}")
        return 0

    platforms = _comma_list(args.platforms)
    if not platforms:
        platforms = sorted({v["platform"] for v in get_accounts(cfg).values()})

    max_attempts = int((cfg.get("queue") or {}).get("max_attempts", 2))
    queue = _open_queue(cfg) if args.enqueue else None
    count_enqueued = 0
    try:
        for asset in assets:
            print(f"\n视频: {asset.video_path}")
            if asset.meta_sources:
                print(f"  配置来源（低→高优先级）: {' → '.join(asset.meta_sources)}")
            for w in asset.warnings:
                print(f"  ! {w}")
            for platform in platforms:
                try:
                    acc_name, _ = resolve_account_for_platform(cfg, platform, args.account)
                except Exception as e:
                    print(f"  [{platform}] 跳过：{e}")
                    continue
                built = build_task_for_platform(asset, platform, acc_name, cfg, dry_run=args.dry_run, title_override=args.title)
                if built.get("skip"):
                    print(f"  [{platform}] 已在配置中禁用，跳过")
                    continue
                if args.tag:
                    built["tags"] = list(dict.fromkeys(built["tags"] + args.tag))
                cover_info = Path(built["cover_path"]).name if built["cover_path"] else "无封面(平台截帧)"
                print(f"  [{platform} -> {acc_name}] 标题: {built['title']} | 封面: {cover_info} | 标签: {built['tags']} | 额外: {built['extra'] or '-'}")
                if queue is not None:
                    tid = _enqueue_built(cfg, queue, built, max_attempts, args.force)
                    if tid is not None:
                        count_enqueued += 1
    finally:
        if queue is not None:
            queue.close()

    if args.enqueue:
        print(f"\n完成：本次新入队 {count_enqueued} 个任务。" + ("（DRY-RUN 模式，不会真正点击发布）" if args.dry_run else ""))
    else:
        print("\n（预览模式，未入队。加 --enqueue 写入任务队列，加 --dry-run 一起用时只演练不真发）")
    return 0


def cmd_add(cfg: dict, args: argparse.Namespace) -> int:
    video = Path(args.video).resolve()
    if not video.is_file():
        print(f"视频文件不存在: {video}")
        return 1
    cover = str(Path(args.cover).resolve()) if args.cover else None
    platforms = _comma_list(args.platform) if args.platform else sorted({v["platform"] for v in get_accounts(cfg).values()})
    max_attempts = int((cfg.get("queue") or {}).get("max_attempts", 2))
    extra_override = json.loads(args.extra) if args.extra else {}
    title = args.title or video.stem
    dry_run = bool(args.dry_run)

    queue = _open_queue(cfg)
    ids: list[int] = []
    try:
        for platform in platforms:
            acc_name, _ = resolve_account_for_platform(cfg, platform, args.account)
            defaults = (cfg.get("defaults", {}).get("platforms", {}) or {}).get(platform, {}) or {}
            tags = list(defaults.get("tags") or []) + [t for t in (args.tag or []) if t not in defaults.get("tags", [])]
            extra = {k: v for k, v in defaults.items() if k not in ("title", "description", "tags")}
            extra.update(extra_override)
            task = PublishTask(
                platform=platform,
                account=acc_name,
                video_path=str(video),
                cover_path=cover,
                title=title,
                description=args.desc or "",
                tags=tags,
                extra=extra,
                dry_run=dry_run,
            )
            tid = _enqueue_built(cfg, queue, dict(
                platform=task.platform, account=task.account, video_path=task.video_path,
                cover_path=task.cover_path, title=task.title, description=task.description,
                tags=task.tags, extra=task.extra, dry_run=task.dry_run,
            ), max_attempts, args.force)
            if tid:
                ids.append(tid)
    finally:
        queue.close()

    if args.now and ids:
        plugins = discover_plugins(_plugin_dirs(cfg, args))
        worker = Worker(cfg, plugins, _open_queue(cfg), headless=args.headless, hold_seconds=args.hold)
        print("\n立即执行刚入队的任务 ...")
        worker.run_forever(poll_interval=2, stop_after_idle=True)
    return 0


def cmd_run(cfg: dict, args: argparse.Namespace) -> int:
    plugins = discover_plugins(_plugin_dirs(cfg, args))
    queue = _open_queue(cfg)
    qcfg = cfg.get("queue") or {}
    workers = args.workers or int(qcfg.get("workers", 1))
    worker = Worker(
        cfg,
        plugins,
        queue,
        headless=args.headless if args.headless is not None else None,
        dry_run_override=args.dry_run_override,
        hold_seconds=args.hold,
        workers=workers,
    )
    counts = queue.counts()
    print(f"队列当前状态: {counts or '空'}")
    try:
        if args.once:
            n = worker.run_once()
            print(f"本轮处理 {n} 个任务，最终统计: {queue.counts()}")
        else:
            print(f"开始持续消费队列（workers={workers}, 空闲轮询间隔={args.interval}s），Ctrl+C 停止")
            worker.run_forever(poll_interval=args.interval)
    except KeyboardInterrupt:
        print("\n收到 Ctrl+C，当前任务收尾后停止...")
    finally:
        queue.close()
    return 0


def cmd_status(cfg: dict, args: argparse.Namespace) -> int:
    queue = _open_queue(cfg)
    try:
        print("统计:", queue.counts() or "暂无任务")
        rows = queue.list(limit=args.limit, status=args.status)
        if not rows:
            return 0
        print(f"\n最近 {len(rows)} 条任务：")
        for r in rows:
            ts = datetime.fromtimestamp(r["created_at"]).strftime("%m-%d %H:%M:%S")
            mode = "DRY" if r["dry_run"] else "正式"
            print(f"  #{r['id']:<4} [{r['status']:<8}] [{r['platform']:<8}/{r['account']:<12}] ({mode}) {r['title'][:30]}  尝试 {r['attempts']}/{r['max_attempts']}  创建于 {ts}")
            if r["status"] in ("failed", "running", "pending") and r["error"]:
                print(f"        错误: {r['error'][:160]}")
            if r["result_url"]:
                print(f"        链接: {r['result_url']}")
            if r["screenshot"]:
                print(f"        截图: {r['screenshot']}")
    finally:
        queue.close()
    return 0


def cmd_retry(cfg: dict, args: argparse.Namespace) -> int:
    queue = _open_queue(cfg)
    try:
        n = queue.retry(ids=args.ids or None, all_failed=args.all_failed)
        print(f"已重新入队 {n} 个任务（执行 python -m publisher run 进行发布）")
    finally:
        queue.close()
    return 0


def cmd_cancel(cfg: dict, args: argparse.Namespace) -> int:
    queue = _open_queue(cfg)
    try:
        n = queue.cancel(args.ids)
        print(f"已取消 {n} 个 pending 任务")
    finally:
        queue.close()
    return 0


def cmd_web(cfg: dict, args: argparse.Namespace) -> int:
    import uvicorn
    import webbrowser

    from publisher.web.app import create_app, ensure_stdio_redirect

    ensure_stdio_redirect(cfg)
    host, port = resolve_web_bind(cfg, args.host, args.port)
    url = web_browse_url(host, port)
    if args.open:
        webbrowser.open(url)
    print(f"Web 工作台已启动: {url}  （Ctrl+C 停止服务）")
    app = create_app(args.config)
    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="video-publisher",
        description="插件式视频+封面自动发布工作流（内置抖音、B站；CLI + SQLite 本地任务队列）",
    )
    p.add_argument("--config", default=None, help="配置文件路径（默认 config.yaml）")
    p.add_argument("--plugin-dir", action="append", default=[], help="额外插件目录（可多次指定）")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("init", help="初始化 config.yaml、inbox 与 data 目录")
    s.add_argument("--force", action="store_true", help="覆盖已存在的 config.yaml")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("plugins", help="列出已加载的平台插件")
    s.set_defaults(func=cmd_plugins)

    s = sub.add_parser("login", help="打开浏览器扫码登录并保存登录态")
    s.add_argument("--platform", help="平台名，如 douyin / bilibili")
    s.add_argument("--account", help="config.yaml 中的账号名")
    s.add_argument("--all", action="store_true", help="逐个登录所有账号")
    s.add_argument("--timeout", type=int, default=300, help="扫码等待秒数（默认 300）")
    s.set_defaults(func=cmd_login)

    s = sub.add_parser("check", help="检查各账号当前 Cookie 登录态是否有效")
    s.add_argument("--platform")
    s.add_argument("--account")
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("scan", help="扫描目录，配对视频+同名封面+YAML/JSON 文案")
    s.add_argument("directory", nargs="?", default=None, help="素材目录（默认 config 中 inbox_dir，即 inbox/）")
    s.add_argument("--platforms", help="逗号分隔平台列表，默认取 accounts 中所有平台")
    s.add_argument("--account", help="指定账号名（多平台共用时各平台需同名账号）")
    s.add_argument("--enqueue", action="store_true", help="写入本地任务队列（不加则仅预览）")
    s.add_argument("--dry-run", action="store_true", help="标记为演练任务：完整填写但不点最终发布")
    s.add_argument("--recursive", dest="recursive", action="store_true", default=None, help="递归扫描子目录（默认取 config scan_recursive=true）")
    s.add_argument("--no-recursive", dest="recursive", action="store_false", help="只扫描当前目录，不递归子目录")
    s.add_argument("--title", help="统一覆盖标题")
    s.add_argument("--tag", action="append", help="追加标签，可多次指定")
    s.add_argument("--force", action="store_true", help="即使队列中已有相同视频也强制入队")
    s.set_defaults(func=cmd_scan)

    s = sub.add_parser("add", help="添加单个视频任务到队列")
    s.add_argument("--video", required=True)
    s.add_argument("--cover")
    s.add_argument("--title")
    s.add_argument("--desc", default="")
    s.add_argument("--tag", action="append")
    s.add_argument("--platform", help="逗号分隔平台，如 douyin,bilibili；默认所有已配置平台")
    s.add_argument("--account")
    s.add_argument("--extra", help="平台额外参数 JSON，如 '{\"copyright\":1,\"category\":\"日常\"}'")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--force", action="store_true")
    s.add_argument("--now", action="store_true", help="入队后立即在本进程执行")
    s.add_argument("--headless", action="store_true", default=None)
    s.add_argument("--hold", type=float, default=0.0)
    s.set_defaults(func=cmd_add)

    s = sub.add_parser("run", help="消费任务队列执行发布")
    s.add_argument("--once", action="store_true", help="只跑一轮（把当前可执行任务跑完即退出）")
    s.add_argument("--interval", type=float, default=5.0, help="守护模式空闲轮询秒数")
    s.add_argument("--workers", type=int, default=0, help="并发工作线程数（同一账号自动串行加锁）")
    s.add_argument("--headless", action="store_true", default=None, help="使用无头浏览器（风控较严，默认关闭）")
    s.add_argument("--dry-run", dest="dry_run_override", action="store_true", default=None, help="强制全部任务只演练不真发")
    s.add_argument("--real", dest="dry_run_override", action="store_false", help="强制覆盖队列中的 dry_run 标记")
    s.add_argument("--hold", type=float, default=0.0, help="dry-run 完成后保留浏览器窗口秒数，方便人工核对")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("status", help="查看任务状态与发布结果/失败原因")
    s.add_argument("--limit", type=int, default=20)
    s.add_argument("--status", choices=VALID_STATUSES)
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("retry", help="重试失败任务")
    s.add_argument("ids", nargs="*", type=int)
    s.add_argument("--all-failed", action="store_true")
    s.set_defaults(func=cmd_retry)

    s = sub.add_parser("cancel", help="取消尚未执行的 pending 任务")
    s.add_argument("ids", nargs="+", type=int)
    s.set_defaults(func=cmd_cancel)

    s = sub.add_parser("web", help="启动 Web 工作台（实时预览与监控）")
    s.add_argument("--host", default=None, help="监听地址，默认取 config.yaml 的 web.host（缺省 0.0.0.0）")
    s.add_argument("--port", type=int, default=None, help="监听端口，默认取 config.yaml 的 web.port（缺省 8766）")
    s.add_argument("--open", action="store_true", help="启动后自动在浏览器中打开")
    s.set_defaults(func=cmd_web)

    return p


def main(argv: list[str] | None = None) -> None:
    # Windows 控制台中文输出兜底
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "init":
        raise SystemExit(args.func(args))
    cfg = load_config(args.config)
    raise SystemExit(args.func(cfg, args))


if __name__ == "__main__":
    main()
