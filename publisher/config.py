from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from publisher import DEFAULT_WEB_PORT, PROJECT_ROOT

DEFAULT_CONFIG: dict[str, Any] = {
    "inbox_dir": "inbox",
    "scan_recursive": True,
    "plugin_dirs": [],
    "browser": {
        "channel": "chrome",  # 优先用本机 Chrome；失败自动回退到 Playwright Chromium
        "headless": False,    # 抖音/B站对无头浏览器风控较严，默认有头运行
        "mode": "dev",        # dev: 最大化窗口便于观察；online: 启动后最小化不打扰桌面
    },
    "queue": {
        "max_attempts": 2,
        "retry_delay_seconds": 60,
        "workers": 1,
        "login_check_interval": 30,
    },
    "web": {
        "host": "0.0.0.0",          # Web 工作台监听地址；仅本机访问可改为 127.0.0.1
        "port": DEFAULT_WEB_PORT,   # Web 工作台监听端口（默认 8766；可在 config.yaml 的 web.port 修改）
    },
    "accounts": {
        "douyin_main": {
            "platform": "douyin",
        },
        "bilibili_main": {
            "platform": "bilibili",
        },
    },
    "defaults": {
        "platforms": {
            "douyin": {},
            "bilibili": {
                "copyright": 1,  # 1 原创，2 转载
            },
        }
    },
}


def default_config_path() -> Path:
    return PROJECT_ROOT / "config.yaml"


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    cfg_path = Path(path) if path else default_config_path()
    cfg: dict[str, Any] = {}
    if cfg_path.exists():
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}

    merged = _deep_merge(DEFAULT_CONFIG, cfg)
    if "accounts" in cfg:
        # 用户显式定义了 accounts 时不混入默认示例账号
        merged["accounts"] = cfg["accounts"] or {}
    merged["_config_path"] = str(cfg_path.resolve())
    merged["_base_dir"] = str(cfg_path.resolve().parent)
    return merged


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def resolve_web_bind(
    cfg: dict[str, Any],
    host: str | None = None,
    port: int | None = None,
) -> tuple[str, int]:
    """解析 Web 工作台监听地址与端口：命令行参数优先，其次 config.yaml 的 web.host / web.port，最后用兜底默认值。"""
    web_cfg = cfg.get("web") or {}
    final_host = host or web_cfg.get("host") or "0.0.0.0"
    try:
        raw_port = port if port is not None else web_cfg.get("port")
        final_port = int(raw_port) if raw_port not in (None, "") else DEFAULT_WEB_PORT
    except (TypeError, ValueError):
        final_port = DEFAULT_WEB_PORT
    return str(final_host), final_port


def web_browse_url(host: str, port: int) -> str:
    """生成浏览器可访问的本地 URL（0.0.0.0 / :: 这类监听通配地址替换为 127.0.0.1）。"""
    h = str(host or "").strip()
    if h in ("", "0.0.0.0", "::", "::0"):
        h = "127.0.0.1"
    if ":" in h and not h.startswith("["):
        h = f"[{h}]"
    return f"http://{h}:{port}"


def resolve_from_base(cfg: dict, p: str | Path) -> Path:
    path = Path(p)
    if not path.is_absolute():
        path = Path(cfg["_base_dir"]) / path
    return path.resolve()


def account_profile_dir(cfg: dict, account_name: str, account_cfg: dict) -> Path:
    if account_cfg.get("user_data_dir"):
        return resolve_from_base(cfg, account_cfg["user_data_dir"])
    platform = account_cfg["platform"]
    return Path(cfg["_base_dir"]) / "data" / "profiles" / platform / account_name


def get_accounts(cfg: dict, platform: str | None = None) -> dict[str, dict]:
    accounts = cfg.get("accounts") or {}
    if platform:
        return {k: v for k, v in accounts.items() if v.get("platform") == platform}
    return dict(accounts)


def resolve_account_for_platform(cfg: dict, platform: str, account: str | None = None) -> tuple[str, dict]:
    accounts = get_accounts(cfg, platform)
    if account:
        if account not in cfg.get("accounts", {}):
            raise KeyError(f"配置中不存在账号 '{account}'，已有账号: {list(cfg.get('accounts', {}).keys())}")
        acc_cfg = cfg["accounts"][account]
        if acc_cfg.get("platform") != platform:
            raise ValueError(f"账号 '{account}' 属于平台 {acc_cfg.get('platform')}，不能用于 {platform}")
        return account, acc_cfg
    if not accounts:
        raise ValueError(f"配置中没有平台 '{platform}' 对应的账号，请在 config.yaml 的 accounts 中添加")
    name = next(iter(accounts))
    return name, accounts[name]


def _atomic_write_text(target: Path, text: str) -> None:
    """原子写文本文件（同目录临时文件 + os.replace），避免写一半损坏配置。"""
    import os
    import tempfile

    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.stem}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def save_worker_opts_to_config(
    config_path: str | Path,
    opts: dict[str, Any],
    backup_root: Path | None = None,
) -> dict[str, Any]:
    """把 Web 工作台运行设置写回 config.yaml（ruamel 保留注释，写前备份、原子写）。

    映射：workers -> queue.workers，browser_mode -> browser.mode，
    dry_run_override / hold_seconds -> web.*（dry_run_override 为 None 时写入空值，表示跟随任务设置）。
    返回 {"changed": bool, "backup": 备份路径或 None, "written": {配置键: 新值}}。
    """
    import io
    from datetime import datetime

    from ruamel.yaml import YAML
    from ruamel.yaml.comments import CommentedMap

    path = Path(config_path)
    yml = YAML(typ="rt")
    yml.preserve_quotes = True
    yml.width = 4096
    yml.indent(mapping=2, sequence=4, offset=2)

    existed = path.exists()
    loaded = yml.load(path.read_text(encoding="utf-8")) if existed else None
    data = loaded if isinstance(loaded, CommentedMap) else CommentedMap()

    written: dict[str, Any] = {}

    def _section(name: str) -> CommentedMap:
        sec = data.get(name)
        if not isinstance(sec, CommentedMap):
            sec = CommentedMap()
            data[name] = sec
        return sec

    if opts.get("workers") is not None:
        q = _section("queue")
        new_val = int(opts["workers"])
        if q.get("workers") != new_val:
            q["workers"] = new_val
            written["queue.workers"] = new_val

    if opts.get("browser_mode"):
        b = _section("browser")
        new_val = str(opts["browser_mode"])
        if b.get("mode") != new_val:
            b["mode"] = new_val
            written["browser.mode"] = new_val

    for key in ("dry_run_override", "hold_seconds"):
        if key not in opts:
            continue
        new_val = opts[key]
        if key == "hold_seconds" and new_val is not None:
            new_val = float(new_val)
        w = _section("web")
        # 缺省语义：dry_run_override 未配置时等价 True（演练保护），hold_seconds 等价 0
        if key == "dry_run_override":
            old_val = w.get(key, True)
        else:
            old_val = w.get(key, 0.0)
            try:
                old_val = float(old_val) if old_val is not None else 0.0
            except (TypeError, ValueError):
                old_val = 0.0
        if old_val != new_val:
            w[key] = new_val
            written[f"web.{key}"] = new_val

    if not written:
        return {"changed": False, "backup": None, "written": {}}

    buf = io.StringIO()
    yml.dump(data, buf)

    backup_path: Path | None = None
    if existed and backup_root is not None:
        backup_root = Path(backup_root)
        backup_root.mkdir(parents=True, exist_ok=True)
        backup_path = backup_root / f"config_{datetime.now():%Y%m%d_%H%M%S}.yaml"
        if backup_path.exists():
            backup_path = backup_root / f"config_{datetime.now():%Y%m%d_%H%M%S_%f}.yaml"
        backup_path.write_bytes(path.read_bytes())

    _atomic_write_text(path, buf.getvalue())
    return {"changed": True, "backup": str(backup_path) if backup_path else None, "written": written}


def save_inbox_dir_to_config(config_path: str | Path, inbox_dir: str, backup_root: Path | None = None) -> dict[str, Any]:
    """把 inbox_dir 写入 config.yaml（ruamel 保留注释与其它字段，写前备份、原子写）。

    返回 {"previous": 旧值或 None, "written": 新值, "backup": 备份文件路径或 None}。
    """
    import io
    from datetime import datetime

    from ruamel.yaml import YAML
    from ruamel.yaml.comments import CommentedMap

    path = Path(config_path)
    yml = YAML(typ="rt")
    yml.preserve_quotes = True
    yml.width = 4096
    yml.indent(mapping=2, sequence=4, offset=2)

    existed = path.exists()
    loaded = yml.load(path.read_text(encoding="utf-8")) if existed else None
    data = loaded if isinstance(loaded, CommentedMap) else CommentedMap()
    previous = data.get("inbox_dir")
    data["inbox_dir"] = inbox_dir

    buf = io.StringIO()
    yml.dump(data, buf)

    backup_path: Path | None = None
    if existed and backup_root is not None:
        backup_root = Path(backup_root)
        backup_root.mkdir(parents=True, exist_ok=True)
        backup_path = backup_root / f"config_{datetime.now():%Y%m%d_%H%M%S}.yaml"
        backup_path.write_bytes(path.read_bytes())

    _atomic_write_text(path, buf.getvalue())
    return {
        "previous": str(previous) if previous is not None else None,
        "written": inbox_dir,
        "backup": str(backup_path) if backup_path else None,
    }
