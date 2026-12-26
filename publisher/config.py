from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from publisher import PROJECT_ROOT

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
