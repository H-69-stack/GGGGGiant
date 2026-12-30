"""硬模成型（外径型腔 + 成型芯轴）持久化磁盘缓存与双哈希别名管理。"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
import threading
import time
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

CACHE_SCHEMA_VERSION = "shaping_v1"
_ALIASES_FILE = "aliases.json"
_MAX_CACHE_ENTRIES = 100
_LOCK = threading.RLock()


def cache_root() -> str:
    """动态解析成型缓存根目录（支持测试时切换 GTAPP_DATA_DIR 或 config.CACHE_DIR）。"""
    import config

    env_override = os.environ.get("GTAPP_SHAPING_CACHE_DIR", "").strip()
    root = env_override if env_override else os.path.join(config.CACHE_DIR, "rfm_shaping")
    os.makedirs(root, exist_ok=True)
    return root


def _aliases_path() -> str:
    return os.path.join(cache_root(), _ALIASES_FILE)


def _write_json_atomic(path: str, payload: Any) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, allow_nan=False)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _write_bytes_atomic(path: str, content: bytes) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _read_aliases_unlocked() -> dict[str, str]:
    path = _aliases_path()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items() if k and v}
    except Exception as exc:  # noqa: BLE001
        logger.debug("[shaping_cache] 读取别名表失败：%s", exc)
    return {}


_HASH_CACHE: dict[tuple[str, int, int], str] = {}
_HASH_CACHE_MAX = 256


def sha256_file(path: str) -> str:
    """流式计算文件 SHA-256 十六进制摘要（按绝对路径 + mtime_ns + size 做轻量缓存）。"""
    abs_path = os.path.abspath(path)
    try:
        st = os.stat(abs_path)
        cache_key = (abs_path, int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))), int(st.st_size))
    except OSError:
        cache_key = None
    if cache_key is not None:
        with _LOCK:
            hit = _HASH_CACHE.get(cache_key)
            if hit is not None:
                return hit
    h = hashlib.sha256()
    with open(abs_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    digest = h.hexdigest()
    if cache_key is not None:
        with _LOCK:
            if len(_HASH_CACHE) >= _HASH_CACHE_MAX:
                _HASH_CACHE.clear()
            _HASH_CACHE[cache_key] = digest
    return digest


def resolve_primary_hash(file_hash: str) -> str:
    """沿 aliases.json 解析主哈希（带防环保护）。"""
    cur = str(file_hash or "").strip().lower()
    if not cur:
        return ""
    with _LOCK:
        aliases = _read_aliases_unlocked()
        seen = set()
        while cur in aliases and cur not in seen:
            seen.add(cur)
            nxt = str(aliases[cur]).strip().lower()
            if not nxt or nxt == cur:
                break
            cur = nxt
    return cur


def register_hash_alias(alias_hash: str, primary_hash: str) -> None:
    """将 alias_hash（如 canonical STEP 哈希）映射到 primary_hash（如原上传 STEP 哈希）。"""
    a = str(alias_hash or "").strip().lower()
    p = resolve_primary_hash(primary_hash)
    if not a or not p or a == p:
        return
    with _LOCK:
        aliases = _read_aliases_unlocked()
        if aliases.get(a) == p:
            return
        # 防成环：若 p 最终指向 a 则跳过
        check = p
        seen = {a}
        while check in aliases:
            nxt = aliases[check]
            if nxt in seen:
                return
            seen.add(nxt)
            check = nxt
        aliases[a] = p
        _write_json_atomic(_aliases_path(), aliases)


def register_path_alias(alias_path: str, primary_path: str) -> tuple[str, str]:
    """计算两个文件的哈希并登记别名关系，返回 (alias_hash, primary_hash)。"""
    if not alias_path or not os.path.isfile(alias_path):
        return "", ""
    if not primary_path or not os.path.isfile(primary_path):
        return "", ""
    a_hash = sha256_file(alias_path)
    p_hash = sha256_file(primary_path)
    register_hash_alias(a_hash, p_hash)
    return a_hash, p_hash


def make_cache_key(
    file_sha256: str,
    *,
    parting_mode: str = "ab",
    parting_topology: str = "three",
    parting_angle: float = 45.0,
    coordinates: str = "aligned",
) -> str:
    mode = str(parting_mode or "ab").strip().lower()
    topo = str(parting_topology or "three").strip().lower()
    coord = str(coordinates or "aligned").strip().lower()
    ang_f = float(parting_angle if parting_angle is not None else 45.0)
    ang_tag = str(int(ang_f)) if ang_f.is_integer() else f"{ang_f:g}"
    resolved = resolve_primary_hash(file_sha256)
    return f"{resolved[:32]}_{mode}_{topo}_{ang_tag}_{coord}"


def _entry_dir(cache_key: str) -> str:
    return os.path.join(cache_root(), cache_key)


def _valid_entry(entry_dir: str) -> Optional[dict[str, Any]]:
    meta_path = os.path.join(entry_dir, "meta.json")
    if not os.path.isfile(meta_path):
        return None
    try:
        with open(meta_path, encoding="utf-8") as fh:
            meta = json.load(fh)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(meta, dict) or meta.get("schema_version") != CACHE_SCHEMA_VERSION:
        return None
    for req in ("outer.step", "outer.stl"):
        if not os.path.isfile(os.path.join(entry_dir, req)):
            return None
    if meta.get("has_outer_preview") and not os.path.isfile(os.path.join(entry_dir, "outer_preview.json")):
        return None
    if meta.get("has_mandrel"):
        for req in ("mandrel.step", "mandrel.stl"):
            if not os.path.isfile(os.path.join(entry_dir, req)):
                return None
        if meta.get("has_mandrel_preview") and not os.path.isfile(os.path.join(entry_dir, "mandrel_preview.json")):
            return None
    return meta


def has_cache_by_hash(
    file_sha256: str,
    *,
    parting_mode: str = "ab",
    parting_topology: str = "three",
    parting_angle: float = 45.0,
    coordinates: str = "aligned",
) -> tuple[bool, str, Optional[dict[str, Any]]]:
    if not file_sha256:
        return False, "", None
    key = make_cache_key(
        file_sha256,
        parting_mode=parting_mode,
        parting_topology=parting_topology,
        parting_angle=parting_angle,
        coordinates=coordinates,
    )
    meta = _valid_entry(_entry_dir(key))
    return (meta is not None), key, meta


def has_cache(
    step_path: str,
    *,
    parting_mode: str = "ab",
    parting_topology: str = "three",
    parting_angle: float = 45.0,
    coordinates: str = "aligned",
) -> tuple[bool, str]:
    if not step_path or not os.path.isfile(step_path):
        return False, ""
    file_hash = sha256_file(step_path)
    ok, key, _meta = has_cache_by_hash(
        file_hash,
        parting_mode=parting_mode,
        parting_topology=parting_topology,
        parting_angle=parting_angle,
        coordinates=coordinates,
    )
    return ok, key


def load_cache(
    step_path: str,
    *,
    parting_mode: str = "ab",
    parting_topology: str = "three",
    parting_angle: float = 45.0,
    coordinates: str = "aligned",
    file_sha256: str = "",
) -> Optional[dict[str, Any]]:
    """读取持久化缓存产物；任一文件缺失或损坏返回 None。"""
    fhash = str(file_sha256 or "").strip().lower()
    if not fhash:
        if not step_path or not os.path.isfile(step_path):
            return None
        fhash = sha256_file(step_path)
    ok, key, meta = has_cache_by_hash(
        fhash,
        parting_mode=parting_mode,
        parting_topology=parting_topology,
        parting_angle=parting_angle,
        coordinates=coordinates,
    )
    if not ok or meta is None:
        return None
    edir = _entry_dir(key)
    try:
        with open(os.path.join(edir, "outer.step"), "rb") as fh:
            outer_step = fh.read()
        with open(os.path.join(edir, "outer.stl"), "rb") as fh:
            outer_stl = fh.read()
        outer_preview = None
        if meta.get("has_outer_preview"):
            with open(os.path.join(edir, "outer_preview.json"), encoding="utf-8") as fh:
                outer_preview = json.load(fh)
        mandrel_step = None
        mandrel_stl = None
        mandrel_preview = None
        if meta.get("has_mandrel"):
            with open(os.path.join(edir, "mandrel.step"), "rb") as fh:
                mandrel_step = fh.read()
            with open(os.path.join(edir, "mandrel.stl"), "rb") as fh:
                mandrel_stl = fh.read()
            if meta.get("has_mandrel_preview"):
                with open(os.path.join(edir, "mandrel_preview.json"), encoding="utf-8") as fh:
                    mandrel_preview = json.load(fh)
        # 轻量触碰 meta.json 以刷新 LRU mtime
        try:
            os.utime(os.path.join(edir, "meta.json"), None)
        except OSError:
            pass
        return {
            "cache_key": key,
            "meta": meta,
            "outer_step": outer_step,
            "outer_stl": outer_stl,
            "outer_preview": outer_preview,
            "outer_entity": meta.get("outer_entity"),
            "outer_vertices": int(meta.get("outer_vertices") or 0),
            "outer_faces": int(meta.get("outer_faces") or 0),
            "quality": meta.get("quality"),
            "section_summary": meta.get("section_summary"),
            "has_mandrel": bool(meta.get("has_mandrel")),
            "mandrel_step": mandrel_step,
            "mandrel_stl": mandrel_stl,
            "mandrel_preview": mandrel_preview,
            "mandrel_entity": meta.get("mandrel_entity"),
            "mandrel_vertices": int(meta.get("mandrel_vertices") or 0),
            "mandrel_faces": int(meta.get("mandrel_faces") or 0),
            "mandrel_error": meta.get("mandrel_error"),
            "elapsed_seconds": float(meta.get("elapsed_seconds") or 0.0),
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("[shaping_cache] 读取缓存 %s 失败：%s", key, exc)
        return None


def save_cache(
    step_path: str,
    payload: dict[str, Any],
    *,
    parting_mode: str = "ab",
    parting_topology: str = "three",
    parting_angle: float = 45.0,
    coordinates: str = "aligned",
    file_sha256: str = "",
    extra_alias_hashes: Iterable[str] = (),
) -> str:
    """原子保存成型外径型腔 + 成型芯轴产物到持久化磁盘缓存。"""
    fhash = str(file_sha256 or "").strip().lower() or sha256_file(step_path)
    primary = resolve_primary_hash(fhash)
    key = make_cache_key(
        primary,
        parting_mode=parting_mode,
        parting_topology=parting_topology,
        parting_angle=parting_angle,
        coordinates=coordinates,
    )
    edir = _entry_dir(key)
    root = cache_root()
    tmp_dir = tempfile.mkdtemp(dir=root, prefix=f".{key}_")
    try:
        _write_bytes_atomic(os.path.join(tmp_dir, "outer.step"), payload["outer_step"])
        _write_bytes_atomic(os.path.join(tmp_dir, "outer.stl"), payload["outer_stl"])
        outer_preview = payload.get("outer_preview")
        if outer_preview is not None:
            _write_json_atomic(os.path.join(tmp_dir, "outer_preview.json"), outer_preview)
        has_mandrel = bool(payload.get("has_mandrel") and payload.get("mandrel_step") and payload.get("mandrel_stl"))
        mandrel_preview = payload.get("mandrel_preview")
        if has_mandrel:
            _write_bytes_atomic(os.path.join(tmp_dir, "mandrel.step"), payload["mandrel_step"])
            _write_bytes_atomic(os.path.join(tmp_dir, "mandrel.stl"), payload["mandrel_stl"])
            if mandrel_preview is not None:
                _write_json_atomic(os.path.join(tmp_dir, "mandrel_preview.json"), mandrel_preview)

        meta = {
            "schema_version": CACHE_SCHEMA_VERSION,
            "cache_key": key,
            "primary_hash": primary,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "elapsed_seconds": float(payload.get("elapsed_seconds") or 0.0),
            "workers_used": int(payload.get("workers_used") or 1),
            "parting_mode": str(parting_mode).lower(),
            "parting_topology": str(parting_topology).lower(),
            "parting_angle": float(parting_angle),
            "coordinates": str(coordinates).lower(),
            "has_outer_preview": outer_preview is not None,
            "outer_entity": payload.get("outer_entity"),
            "outer_vertices": int(payload.get("outer_vertices") or 0),
            "outer_faces": int(payload.get("outer_faces") or 0),
            "quality": payload.get("quality"),
            "section_summary": payload.get("section_summary"),
            "has_mandrel": has_mandrel,
            "has_mandrel_preview": bool(has_mandrel and mandrel_preview is not None),
            "mandrel_entity": payload.get("mandrel_entity"),
            "mandrel_vertices": int(payload.get("mandrel_vertices") or 0),
            "mandrel_faces": int(payload.get("mandrel_faces") or 0),
            "mandrel_error": payload.get("mandrel_error"),
        }
        _write_json_atomic(os.path.join(tmp_dir, "meta.json"), meta)

        with _LOCK:
            if os.path.isdir(edir):
                old_dir = edir + f".old_{int(time.time() * 1000)}"
                os.replace(edir, old_dir)
                os.replace(tmp_dir, edir)
                shutil.rmtree(old_dir, ignore_errors=True)
            else:
                os.replace(tmp_dir, edir)
    finally:
        if os.path.isdir(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)

    for alias in extra_alias_hashes:
        if alias:
            register_hash_alias(alias, primary)
    try:
        cleanup_old_cache()
    except Exception:  # noqa: BLE001
        pass
    return key


def cleanup_old_cache(max_entries: int = _MAX_CACHE_ENTRIES) -> int:
    """按 meta.json 修改时间执行轻量 LRU 清理，保留最近 max_entries 条。"""
    root = cache_root()
    entries = []
    for name in os.listdir(root):
        if name.startswith(".") or name == _ALIASES_FILE:
            continue
        full = os.path.join(root, name)
        if not os.path.isdir(full):
            continue
        meta_path = os.path.join(full, "meta.json")
        try:
            mtime = os.path.getmtime(meta_path if os.path.isfile(meta_path) else full)
        except OSError:
            mtime = 0.0
        entries.append((mtime, full))
    if len(entries) <= max_entries:
        return 0
    entries.sort(key=lambda item: item[0], reverse=True)
    removed = 0
    for _mtime, path in entries[max_entries:]:
        shutil.rmtree(path, ignore_errors=True)
        removed += 1
    return removed
