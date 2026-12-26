from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

from publisher.scanner import COVER_KEYS, SIDECAR_EXTS

ALLOWED_TOP_FIELDS = {"title", "description", "tags", "cover", "platforms", "cover_43", "cover_169", "cover_34"}


def _new_yaml() -> YAML:
    y = YAML(typ="rt")
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def find_sidecar_target(video_path: Path) -> tuple[Path, bool]:
    """返回 (目标配置文件路径, 是否为已存在的文件)。

    优先级与 scanner._find_sidecar 保持一致：.yaml > .yml > .json，只更新已有文件，不新建重复 sidecar。
    """
    folder = video_path.parent
    stem = video_path.stem
    for ext in SIDECAR_EXTS:
        p = folder / f"{stem}{ext}"
        if p.is_file():
            return p, True
    return folder / f"{stem}.yaml", False


def _clean_cover_value(val: Any, video_dir: Path) -> Any:
    if not isinstance(val, str) or not val.strip():
        return val
    p = Path(val.strip())
    if not p.is_absolute():
        return p.as_posix()
    try:
        rp = p.resolve()
        rel = os.path.relpath(rp, video_dir.resolve())
        return Path(rel).as_posix()
    except Exception:
        return str(val).replace("\\", "/")


def _to_plain(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _to_plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_plain(v) for v in value]
    return value


def _merge_fields(data: dict[str, Any], fields: dict[str, Any], video_dir: Path, written: list[str]) -> dict[str, Any]:
    for key, val in fields.items():
        if key not in ALLOWED_TOP_FIELDS:
            continue
        if key in COVER_KEYS:
            if val is None or val == "":
                data.pop(key, None)
                written.append(f"清除 {key}")
            else:
                data[key] = _clean_cover_value(val, video_dir)
                written.append(key)
        elif key in ("title", "description"):
            data[key] = str(val or "")
            written.append(key)
        elif key == "tags":
            tags = []
            for t in (val or []):
                t = str(t).strip().lstrip("#").strip()
                if t and t not in tags:
                    tags.append(t)
            data[key] = tags
            written.append("tags")
        elif key == "platforms" and isinstance(val, dict):
            plats = data.get("platforms")
            if not isinstance(plats, dict):
                plats = {}
            for plat, pv in val.items():
                if not isinstance(pv, dict):
                    continue
                cur = plats.get(plat)
                if not isinstance(cur, dict):
                    cur = {}
                for pk, pval in pv.items():
                    if pk in ("title", "description"):
                        if pval is None or pval == "":
                            cur.pop(pk, None)
                        else:
                            cur[pk] = str(pval)
                    elif pk == "tags":
                        if pval:
                            cleaned: list[str] = []
                            for t in pval:
                                t = str(t).strip().lstrip("#").strip()
                                if t and t not in cleaned:
                                    cleaned.append(t)
                            cur["tags"] = cleaned
                        else:
                            cur.pop("tags", None)
                    elif pk in COVER_KEYS:
                        if pval is None or pval == "":
                            cur.pop(pk, None)
                        else:
                            cur[pk] = _clean_cover_value(pval, video_dir)
                    elif pk == "enabled":
                        if pval is None or pval == "":
                            cur.pop("enabled", None)
                        else:
                            cur["enabled"] = bool(pval)
                    elif pk in ("copyright",):
                        if pval is None or pval == "":
                            cur.pop(pk, None)
                        else:
                            cur[pk] = int(pval)
                    else:
                        # 其余平台参数（含 account 等）：留空/None 视为移除覆盖、回退继承
                        if pval is None or pval == "":
                            cur.pop(pk, None)
                        else:
                            cur[pk] = pval
                if cur:
                    plats[plat] = cur
                else:
                    plats.pop(plat, None)
                written.append(f"platforms.{plat}")
            data["platforms"] = plats
    return data


def _atomic_write_text(target: Path, text: str) -> None:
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


def save_asset_sidecar(video_path: Path, fields: dict[str, Any], backup_root: Path | None = None) -> dict[str, Any]:
    video_path = video_path.resolve()
    if not video_path.is_file():
        raise FileNotFoundError(f"视频文件不存在: {video_path}")
    target, existed = find_sidecar_target(video_path)

    import io
    if target.suffix.lower() == ".json":
        raw = json.loads(target.read_text(encoding="utf-8")) if existed else {}
        data = _to_plain(raw) if isinstance(raw, dict) else {}
        written = []
        data = _to_plain(_merge_fields(data, fields, video_path.parent, written))
        text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    else:
        yml = _new_yaml()
        loaded = yml.load(target.read_text(encoding="utf-8")) if existed else None
        data = loaded if isinstance(loaded, CommentedMap) else CommentedMap()
        written = []
        data = _merge_fields(data, fields, video_path.parent, written)
        buf = io.StringIO()
        yml.dump(data, buf)
        text = buf.getvalue()

    # 去掉重复记录的 written 项
    seen_w: list[str] = []
    for w in written:
        if w not in seen_w:
            seen_w.append(w)

    if backup_root is not None and existed:
        import hashlib
        from datetime import datetime
        digest = hashlib.md5(str(target.parent).encode("utf-8")).hexdigest()[:10]
        bdir = backup_root / digest
        bdir.mkdir(parents=True, exist_ok=True)
        bpath = bdir / f"{target.stem}_{datetime.now():%Y%m%d_%H%M%S}_{target.suffix.lstrip('.')}.bak"
        bpath.write_bytes(target.read_bytes())

    _atomic_write_text(target, text)
    return {
        "video_path": str(video_path),
        "yaml_path": str(target),
        "created": not existed,
        "fields": seen_w,
    }
