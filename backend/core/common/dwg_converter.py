# -*- coding: utf-8 -*-
"""DXF -> DWG 批量转换模块（优先 ODA File Converter，其次本机 AutoCAD）。

设计要点：
- 仅使用系统已安装的外部 CLI 转换器（不依赖 COM 或 GUI 弹窗）。
- 探测优先级：环境变量 -> 打包内置 tools/oda -> 本机/系统默认 ODA -> 本机 AutoCAD。
- 使用纯 ASCII 临时文件名与隔离输入/输出目录，规避中文路径和空格问题。
- 全流程软降级：缺失转换器或转换失败时不抛出异常，仅返回结构化报告，由调用方提示用户。
"""
from __future__ import annotations

import glob
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import config

logger = logging.getLogger(__name__)

DEFAULT_DWG_VERSION = "ACAD2013"
VALID_DWG_VERSIONS = frozenset({
    "ACAD9",
    "ACAD10",
    "ACAD12",
    "ACAD13",
    "ACAD14",
    "ACAD2000",
    "ACAD2004",
    "ACAD2007",
    "ACAD2010",
    "ACAD2013",
    "ACAD2018",
})
AUTOCAD_SAVEAS_VERSION_MAP = {
    "ACAD2018": "2018",
    "ACAD2013": "2013",
    "ACAD2010": "2010",
    "ACAD2007": "2007",
    "ACAD2004": "2004",
    "ACAD2000": "2000",
}


def get_target_dwg_version(version: Optional[str] = None) -> str:
    """解析目标 DWG 版本；非法值回退为 ACAD2013（兼容中望 CAD 全系版本）。"""
    raw = version if version is not None else os.environ.get("GTAPP_DWG_VERSION", DEFAULT_DWG_VERSION)
    candidate = str(raw or "").strip().upper()
    if candidate in VALID_DWG_VERSIONS:
        return candidate
    return DEFAULT_DWG_VERSION


def _normalize_exe_candidate(raw: Optional[str], exe_name: str) -> Optional[str]:
    if not raw:
        return None
    p = Path(str(raw).strip().strip('"'))
    if p.is_dir():
        p = p / exe_name
    if p.is_file():
        return str(p.resolve())
    return None


def find_oda_converter() -> Optional[str]:
    """按优先级探测 ODAFileConverter.exe 路径。"""
    exe_name = "ODAFileConverter.exe"

    # 1. 环境变量
    for env_key in ("GTAPP_ODA_CONVERTER", "ODA_FILE_CONVERTER"):
        hit = _normalize_exe_candidate(os.environ.get(env_key), exe_name)
        if hit:
            return hit

    # 2. 打包内置目录（INSTALL_ROOT/tools/oda 与开发态仓库根目录 tools/oda）
    bundled_roots: List[Path] = []
    if config.INSTALL_ROOT:
        bundled_roots.append(Path(config.INSTALL_ROOT))
    bundled_roots.append(Path(config.BASE_DIR).resolve().parent)

    for root in bundled_roots:
        hit = _normalize_exe_candidate(str(root / "tools" / "oda" / exe_name), exe_name)
        if hit:
            return hit

    # 3. 本机常见路径与默认 Program Files 安装目录
    for fixed in (r"D:\ODA\ODAFileConverter.exe", r"C:\ODA\ODAFileConverter.exe"):
        hit = _normalize_exe_candidate(fixed, exe_name)
        if hit:
            return hit

    for pattern in (
        r"C:\Program Files\ODA\ODAFileConverter*\ODAFileConverter.exe",
        r"C:\Program Files (x86)\ODA\ODAFileConverter*\ODAFileConverter.exe",
    ):
        matches = sorted(glob.glob(pattern), reverse=True)
        for m in matches:
            hit = _normalize_exe_candidate(m, exe_name)
            if hit:
                return hit

    # 4. PATH
    for name in ("ODAFileConverter", "ODAFileConverter.exe"):
        found = shutil.which(name)
        if found:
            hit = _normalize_exe_candidate(found, exe_name)
            if hit:
                return hit

    return None


def find_autocad_console() -> Optional[str]:
    """探测本机 AutoCAD accoreconsole.exe 路径。"""
    exe_name = "accoreconsole.exe"

    hit = _normalize_exe_candidate(os.environ.get("GTAPP_AUTOCAD_CONSOLE"), exe_name)
    if hit:
        return hit

    matches = sorted(glob.glob(r"C:\Program Files\Autodesk\AutoCAD *\accoreconsole.exe"), reverse=True)
    for m in matches:
        hit = _normalize_exe_candidate(m, exe_name)
        if hit:
            return hit

    for name in ("accoreconsole", "accoreconsole.exe"):
        found = shutil.which(name)
        if found:
            hit = _normalize_exe_candidate(found, exe_name)
            if hit:
                return hit

    return None


def detect_dwg_converter() -> Dict[str, Optional[str]]:
    """探测当前可用的 DWG 转换引擎。"""
    version = get_target_dwg_version()
    oda = find_oda_converter()
    if oda:
        return {"engine": "oda", "path": oda, "version": version}
    acad = find_autocad_console()
    if acad:
        return {"engine": "autocad", "path": acad, "version": version}
    return {"engine": None, "path": None, "version": version}


def _hidden_subprocess_kwargs() -> Dict[str, Any]:
    kwargs: Dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0
        kwargs["startupinfo"] = startupinfo
    return kwargs


def _is_valid_dwg_file(path: Path) -> bool:
    try:
        if not path.is_file() or path.stat().st_size <= 6:
            return False
        with path.open("rb") as f:
            header = f.read(6)
        return header[:4] == b"AC10"
    except OSError:
        return False


def _convert_with_oda(
    exe: str,
    in_dir: Path,
    out_dir: Path,
    target_version: str,
    timeout: int,
) -> subprocess.CompletedProcess:
    # ODAFileConverter <Input Folder> <Output Folder> <Version> <File Type> <Recurse> <Audit> [Filter]
    cmd = [exe, str(in_dir), str(out_dir), target_version, "DWG", "0", "1", "*.dxf"]
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
        **_hidden_subprocess_kwargs(),
    )


def _convert_with_autocad(
    exe: str,
    ascii_items: List[tuple[str, Path, Path]],
    tmp_root: Path,
    target_version: str,
    timeout: int,
) -> None:
    saveas_ver = AUTOCAD_SAVEAS_VERSION_MAP.get(target_version, "2013")
    for stem, in_dxf, out_dwg in ascii_items:
        scr_path = tmp_root / f"{stem}.scr"
        out_dwg_str = str(out_dwg).replace("\\", "/")
        scr_content = f'_.SAVEAS {saveas_ver} "{out_dwg_str}"\n_.QUIT _Y\n'
        scr_path.write_text(scr_content, encoding="utf-8")
        cmd = [exe, "/i", str(in_dxf), "/s", str(scr_path), "/l", "en-US"]
        subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
            **_hidden_subprocess_kwargs(),
        )


def convert_dxf_dir_to_dwg(
    dxf_dir: str,
    output_dir: Optional[str] = None,
    *,
    version: Optional[str] = None,
    timeout: int = 120,
) -> Dict[str, Any]:
    """将 dxf_dir 顶层的所有 .dxf 文件批量转换为同名 .dwg 文件。

    默认输出到 dxf_dir 本身（与 DXF 平铺在同一目录），绝不抛异常阻断导出。
    """
    target_version = get_target_dwg_version(version)

    if str(os.environ.get("GTAPP_DWG_ENABLED", "1")).strip() == "0":
        return {
            "ok": False,
            "status": "skipped",
            "engine": None,
            "converter_path": None,
            "version": target_version,
            "dxf_count": 0,
            "dwg_count": 0,
            "dwg_files": [],
            "missing": [],
            "warning": "已通过配置禁用 DWG 自动转换",
        }

    src_dir = Path(dxf_dir)
    dst_dir = Path(output_dir) if output_dir else src_dir

    if not src_dir.is_dir():
        return {
            "ok": False,
            "status": "failed",
            "engine": None,
            "converter_path": None,
            "version": target_version,
            "dxf_count": 0,
            "dwg_count": 0,
            "dwg_files": [],
            "missing": [],
            "warning": "DXF 输出目录不存在，无法转换 DWG",
        }

    dxf_files = sorted(
        (p for p in src_dir.iterdir() if p.is_file() and p.suffix.lower() == ".dxf"),
        key=lambda p: p.name.lower(),
    )
    dxf_count = len(dxf_files)
    if dxf_count == 0:
        return {
            "ok": True,
            "status": "ok",
            "engine": None,
            "converter_path": None,
            "version": target_version,
            "dxf_count": 0,
            "dwg_count": 0,
            "dwg_files": [],
            "missing": [],
            "warning": None,
        }

    info = detect_dwg_converter()
    engine = info.get("engine")
    converter_path = info.get("path")
    if not engine or not converter_path:
        return {
            "ok": False,
            "status": "skipped",
            "engine": None,
            "converter_path": None,
            "version": target_version,
            "dxf_count": dxf_count,
            "dwg_count": 0,
            "dwg_files": [],
            "missing": [p.name for p in dxf_files],
            "warning": "未检测到 ODA File Converter 或 AutoCAD，本次仅导出 DXF 图纸",
        }

    dwg_files: List[str] = []
    missing: List[str] = []
    error_detail: Optional[str] = None

    try:
        dst_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="gtapp_dwg_") as tmp:
            tmp_root = Path(tmp)
            in_dir = tmp_root / "in"
            out_dir = tmp_root / "out"
            in_dir.mkdir(parents=True, exist_ok=True)
            out_dir.mkdir(parents=True, exist_ok=True)

            mapping: List[tuple[Path, str, Path, Path]] = []
            ascii_items: List[tuple[str, Path, Path]] = []
            for idx, orig in enumerate(dxf_files):
                ascii_stem = f"f_{idx:04d}"
                in_dxf = in_dir / f"{ascii_stem}.dxf"
                out_dwg = out_dir / f"{ascii_stem}.dwg"
                shutil.copy2(orig, in_dxf)
                mapping.append((orig, ascii_stem, in_dxf, out_dwg))
                ascii_items.append((ascii_stem, in_dxf, out_dwg))

            if engine == "oda":
                proc = _convert_with_oda(converter_path, in_dir, out_dir, target_version, timeout)
                if proc.returncode != 0:
                    stderr_text = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
                    error_detail = f"ODA 退出码 {proc.returncode}" + (f": {stderr_text[:120]}" if stderr_text else "")
                    logger.warning("ODA DWG 转换返回非零: %s", error_detail)
            else:
                _convert_with_autocad(converter_path, ascii_items, tmp_root, target_version, timeout)

            for orig, _stem, _in_dxf, out_dwg in mapping:
                if _is_valid_dwg_file(out_dwg):
                    final_dwg = dst_dir / f"{orig.stem}.dwg"
                    shutil.copy2(out_dwg, final_dwg)
                    dwg_files.append(final_dwg.name)
                else:
                    missing.append(orig.name)
    except subprocess.TimeoutExpired:
        error_detail = f"转换超时（超过 {timeout} 秒）"
        logger.warning("DWG 转换超时: engine=%s timeout=%s", engine, timeout)
        if not dwg_files:
            missing = [p.name for p in dxf_files]
    except Exception as exc:
        error_detail = str(exc)
        logger.warning("DWG 转换异常: engine=%s err=%s", engine, exc)
        if not dwg_files:
            missing = [p.name for p in dxf_files]

    dwg_count = len(dwg_files)
    if dwg_count == dxf_count:
        status = "ok"
        ok = True
        warning = None
    elif dwg_count > 0:
        status = "partial"
        ok = False
        warning = f"DWG 部分转换失败（成功 {dwg_count}/{dxf_count} 份）"
        if error_detail:
            warning += f"：{error_detail}"
    else:
        status = "failed"
        ok = False
        warning = "DWG 转换失败，本次仅导出 DXF 图纸"
        if error_detail:
            warning += f"（{error_detail}）"

    return {
        "ok": ok,
        "status": status,
        "engine": engine,
        "converter_path": converter_path,
        "version": target_version,
        "dxf_count": dxf_count,
        "dwg_count": dwg_count,
        "dwg_files": dwg_files,
        "missing": missing,
        "warning": warning,
    }


def attach_dwg_export_headers(response: Any, report: Optional[Dict[str, Any]]) -> Any:
    """将 DWG 转换状态写入 HTTP 响应头（非 ASCII 警告进行 URL 编码）。"""
    rep = report or {}
    response.headers["X-DWG-Status"] = str(rep.get("status") or "skipped")
    response.headers["X-DWG-Engine"] = str(rep.get("engine") or "none")
    response.headers["X-DWG-Version"] = str(rep.get("version") or get_target_dwg_version())
    response.headers["X-DWG-Count"] = str(int(rep.get("dwg_count") or 0))
    response.headers["X-DWG-Total"] = str(int(rep.get("dxf_count") or 0))
    warning = rep.get("warning")
    if warning:
        response.headers["X-DWG-Warning"] = quote(str(warning), safe="")
    return response
