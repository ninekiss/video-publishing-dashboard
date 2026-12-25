from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".flv", ".webm", ".ts"}
COVER_EXTS = (".jpg", ".jpeg", ".png", ".webp")
SIDECAR_EXTS = (".yaml", ".yml", ".json")

COVER_KEYS = ("cover", "cover_43", "cover_169", "cover_34")
# 每个目录最多取一个公共配置文件（按下列顺序优先）
COMMON_FILENAMES = (
    "common.yaml", "common.yml", "common.json",
    "公共配置.yaml", "公共配置.yml", "公共配置.json",
    "_common.yaml", "_common.yml", "default.yaml", "defaults.yaml",
)

GENERIC_COVER_ALIASES: dict[str, tuple[str, ...]] = {
    "cover": ("cover", "thumb", "thumbnail"),
    "cover_43": ("cover_43", "cover_4x3", "cover_4_3"),
    "cover_34": ("cover_34", "cover_3x4", "cover_3_4"),
    "cover_169": ("cover_169", "cover_16x9", "cover_16_9"),
}

_GENERIC_STEM_RE = re.compile(r"^(?:video|default|untitled)\d*$", re.I)


@dataclass
class ScannedAsset:
    video_path: Path
    stem: str
    cover_path: Path | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    meta_sources: list[str] = field(default_factory=list)
    rel_dir: str = "."


def _read_sidecar(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.suffix.lower() != ".json" else json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _find_sidecar(folder: Path, stem: str, single_video_in_dir: bool) -> Path | None:
    candidates = [folder / f"{stem}{ext}" for ext in SIDECAR_EXTS]
    if single_video_in_dir:
        candidates += [folder / f"{name}{ext}" for name in ("meta", "metadata") for ext in SIDECAR_EXTS]
    for c in candidates:
        if c.is_file():
            return c
    return None


def _find_generic_covers(folder: Path) -> dict[str, Path]:
    found: dict[tuple[str, str], Path] = {}
    for p in folder.iterdir():
        if p.is_file() and p.suffix.lower() in COVER_EXTS:
            found.setdefault((p.stem.lower(), p.suffix.lower()), p)
    out: dict[str, Path] = {}
    for slot, aliases in GENERIC_COVER_ALIASES.items():
        for name in aliases:
            for ext in COVER_EXTS:
                hit = found.get((name, ext))
                if hit is not None:
                    out[slot] = hit
                    break
            if slot in out:
                break
    return out


def _find_cover(folder: Path, stem: str, single_video_in_dir: bool) -> Path | None:
    for ext in COVER_EXTS:
        p = folder / f"{stem}{ext}"
        if p.is_file():
            return p
    generic = _find_generic_covers(folder)
    if generic.get("cover"):
        return generic["cover"]
    for slot in ("cover_43", "cover_169", "cover_34"):
        if generic.get(slot):
            return generic[slot]
    return None


def _merge_layer(base: dict[str, Any], over: dict[str, Any]) -> None:
    for k, v in (over or {}).items():
        if k == "tags" and isinstance(v, list) and isinstance(base.get(k), list):
            merged = list(base[k])
            for item in v:
                if item not in merged:
                    merged.append(item)
            base[k] = merged
        elif isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge_layer(base[k], v)
        elif k in COVER_KEYS and (v is None or v == ""):
            base.pop(k, None)
        else:
            base[k] = copy.deepcopy(v)


def _resolve_cover_refs(
    data: dict[str, Any], base_folder: Path, warnings: list[str], source_label: str
) -> dict[str, Any]:
    out = copy.deepcopy(data)

    def _fix(d: dict[str, Any]) -> None:
        for ck in COVER_KEYS:
            val = d.get(ck)
            if val is None or val == "":
                continue
            if not isinstance(val, str):
                continue
            p = Path(val)
            if not p.is_absolute():
                p = (base_folder / p).resolve()
            else:
                p = p.resolve()
            if p.is_file():
                d[ck] = str(p)
            else:
                warnings.append(f"{source_label} 指定的封面不存在: {val}（该项已忽略，沿用上级或自动封面）")
                d.pop(ck, None)

    _fix(out)
    plats = out.get("platforms")
    if isinstance(plats, dict):
        for pv in plats.values():
            if isinstance(pv, dict):
                _fix(pv)
    return out


def _fill_placeholders(text: Any, folder: Path, stem: str, index_in_folder: int) -> Any:
    if not isinstance(text, str):
        return text
    return (
        text.replace("{dir}", folder.name)
        .replace("{parent}", folder.parent.name)
        .replace("{stem}", stem)
        .replace("{nn}", f"{index_in_folder:02d}")
        .replace("{n}", str(index_in_folder))
    )


def _apply_title_templates(meta: dict[str, Any], folder: Path, stem: str, n: int) -> None:
    for key in ("title", "description"):
        if key in meta:
            meta[key] = _fill_placeholders(meta[key], folder, stem, n)
    plats = meta.get("platforms")
    if isinstance(plats, dict):
        for pv in plats.values():
            if isinstance(pv, dict):
                for key in ("title", "description"):
                    if key in pv:
                        pv[key] = _fill_placeholders(pv[key], folder, stem, n)


def _dir_chain(root: Path, folder: Path) -> list[Path]:
    rel = folder.relative_to(root)
    chain = [root]
    cur = root
    for part in rel.parts:
        cur = cur / part
        chain.append(cur)
    return chain


def scan_directory(
    directory: Path,
    recursive: bool = False,
    cfg: dict[str, Any] | None = None,
) -> list[ScannedAsset]:
    directory = directory.resolve()
    if not directory.is_dir():
        raise FileNotFoundError(f"目录不存在: {directory}")

    videos = [
        p for p in (directory.rglob("*") if recursive else directory.iterdir())
        if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in VIDEO_EXTS
    ]
    videos.sort()

    counts: dict[Path, int] = {}
    for v in videos:
        counts[v.parent] = counts.get(v.parent, 0) + 1
    seen_in_folder: dict[Path, int] = {}

    base_dir = Path((cfg or {}).get("_base_dir") or directory)
    global_defaults = (cfg or {}).get("defaults") or {}
    common_cache: dict[Path, tuple[Path | None, dict[str, Any], list[str]]] = {}

    def _common_for(d: Path) -> tuple[Path | None, dict[str, Any], list[str]]:
        if d in common_cache:
            return common_cache[d]
        cf = next((d / name for name in COMMON_FILENAMES if (d / name).is_file()), None)
        data: dict[str, Any] = {}
        warns: list[str] = []
        if cf is not None:
            try:
                raw = _read_sidecar(cf)
                label = f"公共配置 {cf.name}"
                data = _resolve_cover_refs(raw, d, warns, label)
            except Exception as e:
                warns.append(f"解析公共配置失败 {cf.name}: {e}")
        common_cache[d] = (cf, data, warns)
        return common_cache[d]

    assets: list[ScannedAsset] = []
    for video in videos:
        folder = video.parent
        single = counts[folder] == 1
        seen_in_folder[folder] = seen_in_folder.get(folder, 0) + 1
        n_in_folder = seen_in_folder[folder]

        meta: dict[str, Any] = {}
        warnings: list[str] = []
        sources: list[str] = []

        if global_defaults:
            _merge_layer(meta, _resolve_cover_refs(global_defaults, base_dir, warnings, "全局 defaults"))

        for d in _dir_chain(directory, folder):
            auto_covers = {k: str(p) for k, p in _find_generic_covers(d).items()}
            if auto_covers:
                _merge_layer(meta, auto_covers)
            cf, cdata, cwarns = _common_for(d)
            if cdata:
                _merge_layer(meta, cdata)
            if cf is not None:
                sources.append(str(cf.relative_to(directory)))
            warnings.extend(w for w in cwarns if w not in warnings)

        stem_cover = next((folder / f"{video.stem}{ext}" for ext in COVER_EXTS if (folder / f"{video.stem}{ext}").is_file()), None)
        if stem_cover is not None:
            _merge_layer(meta, {"cover": str(stem_cover)})

        meta_file = _find_sidecar(folder, video.stem, single)
        if meta_file is not None:
            try:
                raw_meta = _read_sidecar(meta_file)
                data = _resolve_cover_refs(raw_meta, folder, warnings, f"配置 {meta_file.name}")
                _merge_layer(meta, data)
                sources.append(str(meta_file.relative_to(directory)))
            except Exception as e:
                warnings.append(f"解析元数据文件失败 {meta_file.name}: {e}")

        _apply_title_templates(meta, folder, video.stem, n_in_folder)

        cover: Path | None = None
        mc = meta.get("cover")
        if mc and Path(str(mc)).is_file():
            cover = Path(str(mc))
        if cover is None:
            for ck in ("cover_169", "cover_43", "cover_34"):
                cv = meta.get(ck)
                if cv and Path(str(cv)).is_file():
                    cover = Path(str(cv))
                    break

        plats_meta = meta.get("platforms") or {}
        has_plat_cover = any(
            isinstance(pv, dict) and pv.get("cover") and Path(str(pv["cover"])).is_file()
            for pv in plats_meta.values()
        )
        if cover is None and not has_plat_cover:
            warnings.append("未找到匹配封面（将依赖平台自动截帧）")

        if not meta.get("title"):
            meta["title"] = folder.name if _GENERIC_STEM_RE.match(video.stem) else video.stem

        rel_dir = "." if folder == directory else str(folder.relative_to(directory))
        assets.append(ScannedAsset(
            video_path=video, stem=video.stem, cover_path=cover,
            meta=meta, warnings=warnings, meta_sources=sources, rel_dir=rel_dir,
        ))
    return assets


def build_task_for_platform(
    asset: ScannedAsset,
    platform: str,
    account: str,
    cfg: dict[str, Any],
    dry_run: bool = False,
    title_override: str | None = None,
) -> dict[str, Any]:
    defaults = (cfg.get("defaults", {}).get("platforms", {}) or {}).get(platform, {}) or {}
    meta = asset.meta
    plat_meta = (meta.get("platforms", {}) or {}).get(platform, {}) or {}
    if plat_meta.get("enabled") is False:
        return {"skip": True}

    known_top = ("cover", "platforms", "enabled")
    base_extra = {k: v for k, v in defaults.items() if k not in ("title", "description", "tags")}
    extra = {**base_extra, **{k: v for k, v in meta.items() if k not in known_top and k not in ("title", "description", "tags")}, **{k: v for k, v in plat_meta.items() if k not in ("enabled", "title", "description", "tags", "cover")}}
    for ckey in ("cover_43", "cover_169", "cover_34"):
        if extra.get(ckey):
            cp = Path(str(extra[ckey]))
            extra[ckey] = str(cp.resolve() if cp.is_absolute() else (asset.video_path.parent / cp).resolve())

    title = title_override or plat_meta.get("title") or meta.get("title") or asset.stem
    description = plat_meta.get("description", meta.get("description", ""))
    tags = list(defaults.get("tags") or [])
    for t in (meta.get("tags") or []) + (plat_meta.get("tags") or []):
        if t not in tags:
            tags.append(t)

    cover = asset.cover_path
    if plat_meta.get("cover"):
        cp = Path(plat_meta["cover"])
        cover = cp if cp.is_absolute() else (asset.video_path.parent / cp).resolve()
    elif not cover:
        # 平台专属 cover_169 等可作为主封面兜底
        for ck in ("cover_169", "cover_43"):
            if extra.get(ck):
                cover = Path(str(extra[ck]))
                break

    return {
        "platform": platform,
        "account": account,
        "video_path": str(asset.video_path),
        "cover_path": str(cover) if cover else None,
        "title": title,
        "description": description or "",
        "tags": tags,
        "extra": extra,
        "dry_run": dry_run,
    }
