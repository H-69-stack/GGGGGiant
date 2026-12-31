# -*- coding: utf-8 -*-
"""本地 GPU（客户机 NVIDIA GPU）精确截面引擎。

设计（与方案一致，详见根目录 SPEC.md）：
- 运行库 ``backend/native/liuyu_gpu_engine.dll``（Windows 原生 CUDA 动态库，
  由交付侧 ``gpu_engine.cu`` 编译，配套 ``cudart64_12.dll``）。
- 本模块不依赖 OpenCASCADE 之外的第三方包：用进程内 ``OCP`` 复刻
  ``dump_geometry_cpp.cpp`` 的 ``LIUYU_GEOM`` 几何导出，再用 ``ctypes`` 批量
  调用 DLL 的 ``gpu_engine_create/sections/destroy``，最后按与云端插件
  ``convert.py`` 相同的口径把 2D 轮廓/壁厚整理成 ``section_record`` 输入。
- 跨进程文件锁（``DATA_DIR/local_gpu.lock``）保护显存，排队串行；等待超时或
  DLL 缺失 / CUDA 错误 / 几何导出失败时抛出 :class:`LocalGpuError`，由调用方
  回退本地多进程 OCP（绝不自动转云端 GPU）。
- 个别站位 GPU 未拼出双闭环时，可当场只对该站位回落进程内 OCP
  ``section_shape``（0.0005 mm 微偏移补算），避免整批失败。
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import sys
import tempfile
import threading
import time
import uuid
from typing import Iterable, Optional, Sequence

import numpy as np

logger = logging.getLogger(__name__)

ENGINE_DLL_NAME = "liuyu_gpu_engine.dll"
CUDART_DLL_NAME = "cudart64_12.dll"
PROBE_BUF_SIZE = 4096
MAX_POINTS = 12000
BATCH_CHUNK = 64
PROBE_TTL_S = 10.0

_PROBE_LOCK = threading.Lock()
_PROBE_CACHE: dict = {"at": 0.0, "path": "", "info": None}
_DLL_DIR_COOKIES: dict = {}
_LOADED_LIBRARIES: dict = {}
_FILE_LOCK_THREAD = threading.Lock()


class LocalGpuError(RuntimeError):
    """本地 GPU 引擎不可用或执行失败（调用方据此回退本地 OCP）。"""


def _backend_dir() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))))


def resolve_native_dir() -> str:
    override = (os.environ.get("GTAPP_LOCAL_GPU_DIR") or "").strip()
    if override:
        return os.path.abspath(override)
    return os.path.join(_backend_dir(), "native")


def engine_dll_path(native_dir: Optional[str] = None) -> str:
    override = (os.environ.get("GTAPP_LOCAL_GPU_ENGINE_PATH") or "").strip()
    if override:
        return os.path.abspath(override)
    return os.path.join(native_dir or resolve_native_dir(), ENGINE_DLL_NAME)


def _probe_cache_key() -> str:
    return engine_dll_path()


def _empty_probe(reason: Optional[str], *, dll_loaded: bool = False,
                 native_dir: Optional[str] = None) -> dict:
    return {
        "available": False,
        "gpu_name": "",
        "vram_mb": None,
        "compute_cap": None,
        "driver_version": None,
        "reason": reason,
        "dll_loaded": bool(dll_loaded),
        "native_dir": native_dir or resolve_native_dir(),
    }


def _configure_library(lib) -> None:
    """Declare ctypes signatures on a real CDLL or a test double."""
    probe = getattr(lib, "gpu_engine_probe_device", None)
    if probe is not None:
        probe.argtypes = [ctypes.c_void_p, ctypes.c_int]
        probe.restype = ctypes.c_int
    create = getattr(lib, "gpu_engine_create", None)
    if create is not None:
        create.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_int]
        create.restype = ctypes.c_void_p
    sections = getattr(lib, "gpu_engine_sections", None)
    if sections is not None:
        sections.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_int, ctypes.c_void_p,
        ]
        sections.restype = ctypes.c_int
    section = getattr(lib, "gpu_engine_section", None)
    if section is not None:
        section.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
        ]
        section.restype = ctypes.c_int
    destroy = getattr(lib, "gpu_engine_destroy", None)
    if destroy is not None:
        destroy.argtypes = [ctypes.c_void_p]
        destroy.restype = None


def _load_library(native_dir: Optional[str] = None):
    """Load ``liuyu_gpu_engine.dll`` (cached per native directory)."""
    native_dir = os.path.abspath(native_dir or resolve_native_dir())
    if os.name != "nt":
        raise LocalGpuError("本地 GPU 引擎仅支持 Windows 原生运行库")
    cached = _LOADED_LIBRARIES.get(native_dir)
    if cached is not None:
        return cached
    dll_path = engine_dll_path(native_dir)
    if not os.path.isfile(dll_path):
        raise LocalGpuError(
            f"未找到本地 GPU 引擎运行库 {ENGINE_DLL_NAME}"
            f"（请放入 {native_dir}）"
        )
    if not os.path.isfile(os.path.join(native_dir, CUDART_DLL_NAME)):
        raise LocalGpuError(
            f"未找到 CUDA 运行库 {CUDART_DLL_NAME}"
            f"（请放入 {native_dir}）"
        )
    try:
        cookie = os.add_dll_directory(native_dir)
        _DLL_DIR_COOKIES[native_dir] = cookie
    except Exception as exc:  # noqa: BLE001 - 旧系统无此 API 时直接尝试加载
        logger.debug("add_dll_directory(%s) 失败：%s", native_dir, exc)
    try:
        lib = ctypes.CDLL(dll_path)
    except OSError as exc:
        raise LocalGpuError(f"加载 {ENGINE_DLL_NAME} 失败：{exc}") from exc
    _configure_library(lib)
    if getattr(lib, "gpu_engine_probe_device", None) is None:
        raise LocalGpuError(f"{ENGINE_DLL_NAME} 缺少 gpu_engine_probe_device 导出")
    _LOADED_LIBRARIES[native_dir] = lib
    return lib


def probe_local_gpu(force: bool = False) -> dict:
    """Probe local NVIDIA GPU / CUDA runtime availability (TTL cached)."""
    native_dir = resolve_native_dir()
    key = _probe_cache_key()
    now = time.monotonic()
    with _PROBE_LOCK:
        cached = _PROBE_CACHE.get("info")
        if (cached is not None and _PROBE_CACHE.get("path") == key
                and not force and (now - _PROBE_CACHE.get("at", 0.0)) < PROBE_TTL_S):
            return dict(cached)
    info = _probe_local_gpu_uncached(native_dir)
    with _PROBE_LOCK:
        _PROBE_CACHE.update({"at": time.monotonic(), "path": key, "info": dict(info)})
    return info


def _probe_local_gpu_uncached(native_dir: str) -> dict:
    dll_path = engine_dll_path(native_dir)
    if not os.path.isfile(dll_path):
        return _empty_probe(
            f"未找到本地 GPU 引擎运行库 {ENGINE_DLL_NAME}（请放入 {native_dir}）",
            native_dir=native_dir,
        )
    if not os.path.isfile(os.path.join(native_dir, CUDART_DLL_NAME)):
        return _empty_probe(
            f"未找到 CUDA 运行库 {CUDART_DLL_NAME}（请放入 {native_dir}）",
            native_dir=native_dir,
        )
    try:
        lib = _load_library(native_dir)
    except Exception as exc:  # noqa: BLE001
        return _empty_probe(str(exc), native_dir=native_dir)
    try:
        buf = ctypes.create_string_buffer(PROBE_BUF_SIZE)
        rc = lib.gpu_engine_probe_device(ctypes.cast(buf, ctypes.c_void_p), PROBE_BUF_SIZE)
        raw = buf.value.decode("utf-8", errors="replace").strip()
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        available = bool(rc == 1 and data.get("available"))
        reason = data.get("reason")
        if not available and not reason:
            reason = "未检测到可用的 NVIDIA GPU 或 CUDA 运行环境"
        if available and not reason:
            reason = None
        return {
            "available": available,
            "gpu_name": str(data.get("gpu_name") or ""),
            "vram_mb": data.get("vram_mb") if data.get("vram_mb") is not None else None,
            "compute_cap": data.get("compute_cap"),
            "driver_version": data.get("driver_version"),
            "reason": reason,
            "dll_loaded": True,
            "native_dir": native_dir,
        }
    except Exception as exc:  # noqa: BLE001
        return _empty_probe(f"探测本地 GPU 失败：{exc}", dll_loaded=True, native_dir=native_dir)


# ---------------------------------------------------------------------------
# Cross-process GPU memory lock (serialises sessions across processes)
# ---------------------------------------------------------------------------

def _lock_path() -> str:
    override = (os.environ.get("GTAPP_LOCAL_GPU_LOCK") or "").strip()
    if override:
        return os.path.abspath(override)
    data_override = (os.environ.get("GTAPP_DATA_DIR") or "").strip()
    if data_override:
        return os.path.join(os.path.abspath(data_override), "local_gpu.lock")
    try:
        from config import DATA_DIR
        return os.path.join(DATA_DIR, "local_gpu.lock")
    except Exception:  # noqa: BLE001
        return os.path.join(_backend_dir(), "data", "local_gpu.lock")


class LocalGpuFileLock:
    """Cross-process exclusive lock on ``DATA_DIR/local_gpu.lock``."""

    def __init__(self, path: Optional[str] = None, timeout_s: Optional[float] = None):
        self.path = os.path.abspath(path or _lock_path())
        if timeout_s is None:
            raw = (os.environ.get("GTAPP_LOCAL_GPU_LOCK_TIMEOUT") or "").strip()
            try:
                timeout_s = float(raw) if raw else 300.0
            except ValueError:
                timeout_s = 300.0
        self.timeout_s = max(0.0, float(timeout_s))
        self._fh = None
        self._thread_locked = False
        self._file_locked = False

    def acquire(self) -> None:
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        deadline = time.monotonic() + self.timeout_s
        if not _FILE_LOCK_THREAD.acquire(timeout=self.timeout_s if self.timeout_s > 0 else 0.001):
            raise TimeoutError(
                f"等待本地 GPU 锁超时（{self.timeout_s:g}s，{self.path} 正被其他进程占用）"
            )
        self._thread_locked = True
        try:
            fh = open(self.path, "a+b")
            self._fh = fh
            if os.name == "nt":
                import msvcrt
                while True:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        self._file_locked = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(
                                f"等待本地 GPU 锁超时（{self.timeout_s:g}s，{self.path} 正被其他进程占用）"
                            )
                        time.sleep(0.05)
            else:
                import fcntl
                while True:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        self._file_locked = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(
                                f"等待本地 GPU 锁超时（{self.timeout_s:g}s，{self.path} 正被其他进程占用）"
                            )
                        time.sleep(0.05)
        except Exception:
            self.release()
            raise

    def release(self) -> None:
        if self._fh is not None:
            try:
                if self._file_locked:
                    if os.name == "nt":
                        import msvcrt
                        self._fh.seek(0)
                        msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            except Exception as exc:  # noqa: BLE001
                logger.debug("释放本地 GPU 文件锁失败：%s", exc)
            try:
                self._fh.close()
            except Exception:  # noqa: BLE001
                pass
        self._fh = None
        self._file_locked = False
        if self._thread_locked:
            self._thread_locked = False
            _FILE_LOCK_THREAD.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.release()
        return False


# ---------------------------------------------------------------------------
# Geometry export (pure Python OCP port of dump_geometry_cpp.cpp)
# ---------------------------------------------------------------------------

def _fmt(v: float) -> str:
    return f"{float(v):.17g}"


def _expanded_knots(knots, mults) -> list:
    lo, hi = knots.Lower(), knots.Upper()
    mlo = mults.Lower()
    out: list = []
    for k in range(lo, hi + 1):
        n = int(mults.Value(mlo + (k - lo)))
        val = float(knots.Value(k))
        out.extend([val] * max(0, n))
    return out


def _inside_box(x: float, y: float, z: float, bbox: Sequence[float], margin: float) -> bool:
    bx0, by0, bz0, bx1, by1, bz1 = bbox
    return (bx0 - margin <= x <= bx1 + margin
            and by0 - margin <= y <= by1 + margin
            and bz0 - margin <= z <= bz1 + margin)


def _surface_point_xyz(pt) -> tuple:
    return (float(pt.X()), float(pt.Y()), float(pt.Z()))


def _export_edge(edge, face) -> Optional[dict]:
    """Port of export_edge(): pcurve as B-spline or dense sampled degree-1."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.Geom2d import Geom2d_BSplineCurve, Geom2d_Line

    acf = BRepAdaptor_Curve(edge, face)
    t0 = float(acf.FirstParameter())
    t1 = float(acf.LastParameter())
    try:
        c2d = BRep_Tool.CurveOnSurface_s(edge, face, t0, t1)
    except Exception:  # noqa: BLE001
        c2d = None
    if c2d is None:
        return None
    if isinstance(c2d, Geom2d_BSplineCurve):
        try:
            deg = int(c2d.Degree())
            npoles = int(c2d.NbPoles())
            rational = bool(c2d.IsRational())
            knots = _expanded_knots(c2d.Knots(), c2d.Multiplicities())
            if len(knots) != npoles + deg + 1:
                return None
            poles: list = []
            for i in range(1, npoles + 1):
                p = c2d.Pole(i)
                poles.extend([float(p.X()), float(p.Y())])
            weights: list = []
            if rational:
                weights = [float(c2d.Weight(i)) for i in range(1, npoles + 1)]
            return {
                "type": "bspline", "deg": deg, "np": npoles, "rational": rational,
                "t0": t0, "t1": t1, "knots": knots, "poles": poles,
                "weights": weights,
            }
        except Exception:  # noqa: BLE001
            return None
    try:
        is_line = isinstance(c2d, Geom2d_Line)
        npoles = 64 if is_line else 256
        poles = []
        ts = []
        for k in range(npoles):
            t = t0 + (t1 - t0) * k / (npoles - 1)
            ts.append(t)
            p = c2d.Value(t)
            poles.extend([float(p.X()), float(p.Y())])
        if npoles < 2:
            return None
        knots = [ts[0], ts[0]]
        knots.extend(ts[1:-1])
        knots.extend([ts[-1], ts[-1]])
        return {
            "type": "sampled", "deg": 1, "np": npoles, "rational": False,
            "t0": t0, "t1": t1, "knots": knots, "poles": poles, "weights": [],
        }
    except Exception:  # noqa: BLE001
        return None


def _export_plane_face(face, face_id: int, bbox: Sequence[float], margin: float) -> Optional[dict]:
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.Geom import Geom_Plane
    from OCP.TopAbs import TopAbs_REVERSED, TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.gp import gp_Dir, gp_Identity, gp_Pnt

    surf = BRep_Tool.Surface_s(face)
    if not isinstance(surf, Geom_Plane):
        return None
    ad = BRepAdaptor_Surface(face, True)
    axes = surf.Position()
    org = axes.Location()
    xd = axes.XDirection()
    yd = axes.YDirection()
    trsf = face.Location().Transformation()
    apply_loc = trsf.Form() != gp_Identity
    if apply_loc:
        local_in = _inside_box(org.X(), org.Y(), org.Z(), bbox, margin)
        wo = gp_Pnt(org.X(), org.Y(), org.Z())
        wo.Transform(trsf)
        world_in = _inside_box(wo.X(), wo.Y(), wo.Z(), bbox, margin)
        if local_in and not world_in:
            apply_loc = False
    if apply_loc:
        org = gp_Pnt(org.X(), org.Y(), org.Z())
        org.Transform(trsf)
        xd = gp_Dir(xd.X(), xd.Y(), xd.Z())
        xd.Transform(trsf)
        yd = gp_Dir(yd.X(), yd.Y(), yd.Z())
        yd.Transform(trsf)
    wires: list = []
    we = TopExp_Explorer(face, TopAbs_WIRE)
    while we.More():
        wire = TopoDS.Wire_s(we.Current())
        poly: list = []
        try:
            wxp = BRepTools_WireExplorer(wire, face)
        except Exception:  # noqa: BLE001
            wxp = None
        while wxp is not None and wxp.More():
            edge = wxp.Current()
            t0 = t1 = 0.0
            try:
                c2d = BRep_Tool.CurveOnSurface_s(edge, face, t0, t1)
            except Exception:  # noqa: BLE001
                c2d = None
            if c2d is not None:
                reversed_edge = edge.Orientation() == TopAbs_REVERSED
                try:
                    from OCP.BRepAdaptor import BRepAdaptor_Curve
                    acf = BRepAdaptor_Curve(edge, face)
                    f0, f1 = float(acf.FirstParameter()), float(acf.LastParameter())
                except Exception:  # noqa: BLE001
                    f0, f1 = t0, t1
                n = 128
                for k in range(n):
                    s = k / (n - 1)
                    t = (f1 - (f1 - f0) * s) if reversed_edge else (f0 + (f1 - f0) * s)
                    pt = c2d.Value(t)
                    u, v = float(pt.X()), float(pt.Y())
                    if not poly or np.hypot(poly[-1][0] - u, poly[-1][1] - v) > 1e-9:
                        poly.append((u, v))
            wxp.Next()
        if len(poly) > 1 and np.hypot(poly[0][0] - poly[-1][0], poly[0][1] - poly[-1][1]) < 1e-9:
            poly.pop()
        if len(poly) >= 3:
            wires.append(poly)
        we.Next()
    return {
        "type": 1,
        "id": face_id,
        "po": [float(org.X()), float(org.Y()), float(org.Z())],
        "pu": [float(xd.X()), float(xd.Y()), float(xd.Z())],
        "pv": [float(yd.X()), float(yd.Y()), float(yd.Z())],
        "u0": float(ad.FirstUParameter()),
        "u1": float(ad.LastUParameter()),
        "v0": float(ad.FirstVParameter()),
        "v1": float(ad.LastVParameter()),
        "wires": wires,
    }


def _export_bspline_face(face, face_id: int, bbox: Sequence[float], margin: float) -> Optional[dict]:
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.Geom import Geom_BSplineSurface, Geom_RectangularTrimmedSurface
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.gp import gp_Identity, gp_Pnt

    ad = BRepAdaptor_Surface(face, True)
    surf = BRep_Tool.Surface_s(face)
    bs = surf if isinstance(surf, Geom_BSplineSurface) else None
    if bs is None and isinstance(surf, Geom_RectangularTrimmedSurface):
        basis = surf.BasisSurface()
        if isinstance(basis, Geom_BSplineSurface):
            bs = basis
    if bs is None:
        return None
    u0, u1 = float(ad.FirstUParameter()), float(ad.LastUParameter())
    v0, v1 = float(ad.FirstVParameter()), float(ad.LastVParameter())
    p = int(bs.UDegree())
    q = int(bs.VDegree())
    nu = int(bs.NbUPoles())
    nv = int(bs.NbVPoles())
    rational = bool(bs.IsURational() or bs.IsVRational())
    uk = _expanded_knots(bs.UKnots(), bs.UMultiplicities())
    vk = _expanded_knots(bs.VKnots(), bs.VMultiplicities())
    u_periodic = bool(bs.IsUPeriodic())
    v_periodic = bool(bs.IsVPeriodic())
    if len(uk) != nu + p + 1 or len(vk) != nv + q + 1:
        # 周期 / 非 clamped B 样条面：绝不能直接用 max(u0, bu0)/min(u1, bu1) 截断（会削掉整段圆周）。
        # 精确做法：先通过 InsertUKnot/SetUOrigin/SetUNotPeriodic 无损展开，再将节点向量平移回
        # 原周期区间，使展开后节点完整覆盖原始 [u0, u1] × [v0, v1]（实测误差 < 4e-14 mm），
        # 与 faces 的 edges 2D pcurve 保持 1:1 严格对齐。
        try:
            from OCP.TColStd import TColStd_Array1OfReal

            seg = bs.Copy()
            u_period = float(bs.UPeriod()) if u_periodic else 0.0
            v_period = float(bs.VPeriod()) if v_periodic else 0.0

            def _unroll_periodic_axis(axis: str, a0: float, a1: float, period: float) -> None:
                is_u = axis == "u"
                knots0 = seg.UKnots() if is_u else seg.VKnots()
                ba0 = float(knots0.Value(knots0.Lower()))
                ba1 = float(knots0.Value(knots0.Upper()))
                if period <= 0.0:
                    if is_u:
                        seg.SetUNotPeriodic()
                    else:
                        seg.SetVNotPeriodic()
                    return
                k_shift = float(np.floor((a0 - ba0) / period + 1e-12))
                aw = a0 - k_shift * period
                if (a1 - a0) <= period + 1e-6:
                    if abs(aw - ba0) > 1e-7 and abs(aw - ba1) > 1e-7:
                        if is_u:
                            seg.InsertUKnot(float(aw), 1, 1e-9, True)
                        else:
                            seg.InsertVKnot(float(aw), 1, 1e-9, True)
                    knots1 = seg.UKnots() if is_u else seg.VKnots()
                    best_i = min(
                        range(knots1.Lower(), knots1.Upper() + 1),
                        key=lambda i: abs(float(knots1.Value(i)) - aw),
                    )
                    if best_i != knots1.Lower():
                        if is_u:
                            seg.SetUOrigin(best_i)
                        else:
                            seg.SetVOrigin(best_i)
                if is_u:
                    seg.SetUNotPeriodic()
                else:
                    seg.SetVNotPeriodic()
                if abs(k_shift) > 0.0:
                    knots2 = seg.UKnots() if is_u else seg.VKnots()
                    shifted = TColStd_Array1OfReal(knots2.Lower(), knots2.Upper())
                    delta = float(k_shift * period)
                    for i in range(knots2.Lower(), knots2.Upper() + 1):
                        shifted.SetValue(i, float(knots2.Value(i)) + delta)
                    if is_u:
                        seg.SetUKnots(shifted)
                    else:
                        seg.SetVKnots(shifted)

            if u_periodic and seg.IsUPeriodic():
                _unroll_periodic_axis("u", u0, u1, u_period)
            if v_periodic and seg.IsVPeriodic():
                _unroll_periodic_axis("v", v0, v1, v_period)

            buk = seg.UKnots()
            bvk = seg.VKnots()
            bu0, bu1 = float(buk.Value(buk.Lower())), float(buk.Value(buk.Upper()))
            bv0, bv1 = float(bvk.Value(bvk.Lower())), float(bvk.Value(bvk.Upper()))
            su0, su1 = max(u0, bu0), min(u1, bu1)
            sv0, sv1 = max(v0, bv0), min(v1, bv1)
            if su1 <= su0 or sv1 <= sv0:
                return None
            if (
                len(_expanded_knots(seg.UKnots(), seg.UMultiplicities())) != int(seg.NbUPoles()) + int(seg.UDegree()) + 1
                or len(_expanded_knots(seg.VKnots(), seg.VMultiplicities())) != int(seg.NbVPoles()) + int(seg.VDegree()) + 1
            ):
                seg.Segment(su0, su1, sv0, sv1)
            u0, u1, v0, v1 = su0, su1, sv0, sv1
        except Exception:  # noqa: BLE001
            return None
        bs = seg
        p = int(bs.UDegree())
        q = int(bs.VDegree())
        nu = int(bs.NbUPoles())
        nv = int(bs.NbVPoles())
        rational = bool(bs.IsURational() or bs.IsVRational())
        uk = _expanded_knots(bs.UKnots(), bs.UMultiplicities())
        vk = _expanded_knots(bs.VKnots(), bs.VMultiplicities())
        if len(uk) != nu + p + 1 or len(vk) != nv + q + 1:
            return None
    trsf = face.Location().Transformation()
    apply_loc = trsf.Form() != gp_Identity
    if apply_loc:
        lp = bs.Pole(1, 1)
        local_in = _inside_box(lp.X(), lp.Y(), lp.Z(), bbox, margin)
        wp = gp_Pnt(lp.X(), lp.Y(), lp.Z())
        wp.Transform(trsf)
        world_in = _inside_box(wp.X(), wp.Y(), wp.Z(), bbox, margin)
        if local_in and not world_in:
            apply_loc = False
    poles: list = []
    for i in range(1, nu + 1):
        for j in range(1, nv + 1):
            pt = bs.Pole(i, j)
            if apply_loc:
                pt = gp_Pnt(pt.X(), pt.Y(), pt.Z())
                pt.Transform(trsf)
            poles.extend([float(pt.X()), float(pt.Y()), float(pt.Z())])
    weights: list = []
    if rational:
        for i in range(1, nu + 1):
            for j in range(1, nv + 1):
                weights.append(float(bs.Weight(i, j)))
        if len(weights) != nu * nv:
            return None
    edges: list = []
    ee = TopExp_Explorer(face, TopAbs_EDGE)
    while ee.More():
        edge = TopoDS.Edge_s(ee.Current())
        exported = _export_edge(edge, face)
        if exported is None:
            return None
        edges.append(exported)
        ee.Next()
    return {
        "type": 0, "id": face_id, "p": p, "q": q, "nu": nu, "nv": nv,
        "rational": rational, "u0": u0, "u1": u1, "v0": v0, "v1": v1,
        "uk": uk, "vk": vk, "poles": poles, "weights": weights, "edges": edges,
    }


def dump_shape_geometry(shape, out_path: str) -> dict:
    """Export ``shape`` to the ``LIUYU_GEOM`` text format consumed by the DLL.

    Port of ``liuyu-gpu-交付/src/engine/gpu/dump_geometry_cpp.cpp`` using
    in-memory OCP APIs (the shape is already loaded by the caller).
    """
    from OCP.Bnd import Bnd_Box
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepBuilderAPI import BRepBuilderAPI_NurbsConvert
    from OCP.BRepTools import BRepTools_ReShape
    from OCP.Geom import Geom_BSplineSurface
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    work = shape
    reshape = BRepTools_ReShape()
    any_replaced = False
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        face = TopoDS.Face_s(exp.Current())
        ad = BRepAdaptor_Surface(face, True)
        if ad.GetType() == 0:  # GeomAbs_Plane: kept as planar cap
            exp.Next()
            continue
        surf = None
        try:
            from OCP.BRep import BRep_Tool
            surf = BRep_Tool.Surface_s(face)
        except Exception:  # noqa: BLE001
            surf = None
        if isinstance(surf, Geom_BSplineSurface):
            exp.Next()
            continue
        try:
            nc = BRepBuilderAPI_NurbsConvert(face, True)
            if nc.IsDone():
                reshape.Replace(face, nc.Shape())
                any_replaced = True
        except Exception as exc:  # noqa: BLE001
            logger.debug("NurbsConvert 失败（保留原面）：%s", exc)
        exp.Next()
    if any_replaced:
        work = reshape.Apply(shape)

    bbox_obj = Bnd_Box()
    BRepBndLib.AddOptimal_s(work, bbox_obj, False, False)
    bbox = [float(v) for v in bbox_obj.Get()]
    diag = float(np.sqrt((bbox[3] - bbox[0]) ** 2 + (bbox[4] - bbox[1]) ** 2
                         + (bbox[5] - bbox[2]) ** 2))
    margin = max(1.0, diag * 0.01)

    faces: list = []
    fi = 0
    exp = TopExp_Explorer(work, TopAbs_FACE)
    while exp.More():
        face = TopoDS.Face_s(exp.Current())
        ad = BRepAdaptor_Surface(face, True)
        if ad.GetType() == 0:
            fe = _export_plane_face(face, fi, bbox, margin)
            if fe is not None:
                faces.append(fe)
        else:
            fe = _export_bspline_face(face, fi, bbox, margin)
            if fe is not None:
                faces.append(fe)
        fi += 1
        exp.Next()

    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    exported_faces = 0
    exported_edges = 0
    with open(out_path, "w", encoding="ascii", newline="\n") as os_:
        os_.write("LIUYU_GEOM 1\n")
        os_.write(f"NFACES {len(faces)}\n")
        for fe in faces:
            if fe["type"] == 1:
                os_.write(f"PLANEFACE {fe['id']}\n")
                os_.write("PLANE " + " ".join(_fmt(v) for v in fe["po"] + fe["pu"] + fe["pv"]) + "\n")
                os_.write("BOUNDS " + " ".join(
                    _fmt(v) for v in (fe["u0"], fe["u1"], fe["v0"], fe["v1"])) + "\n")
                os_.write(f"NWIRES {len(fe['wires'])}\n")
                for wire in fe["wires"]:
                    parts = [f"WIRE {len(wire)}"]
                    for u, v in wire:
                        parts.append(_fmt(u))
                        parts.append(_fmt(v))
                    os_.write(" ".join(parts) + "\n")
                os_.write("END\n")
                exported_faces += 1
                continue
            os_.write(f"FACE {fe['id']}\n")
            os_.write(
                f"SURF {fe['p']} {fe['q']} {fe['nu']} {fe['nv']} "
                f"{1 if fe['rational'] else 0} "
                f"{_fmt(fe['u0'])} {_fmt(fe['u1'])} {_fmt(fe['v0'])} {_fmt(fe['v1'])}\n"
            )
            os_.write(f"UKNOTS {len(fe['uk'])} " + " ".join(_fmt(v) for v in fe["uk"]) + "\n")
            os_.write(f"VKNOTS {len(fe['vk'])} " + " ".join(_fmt(v) for v in fe["vk"]) + "\n")
            os_.write(f"POLES {len(fe['poles'])} " + " ".join(_fmt(v) for v in fe["poles"]) + "\n")
            if fe["rational"]:
                os_.write(f"WEIGHTS {len(fe['weights'])} "
                          + " ".join(_fmt(v) for v in fe["weights"]) + "\n")
            os_.write(f"NEDGES {len(fe['edges'])}\n")
            for e in fe["edges"]:
                exported_edges += 1
                os_.write(
                    f"EDGE {e['type']} {e['deg']} {e['np']} "
                    f"{1 if e['rational'] else 0} {_fmt(e['t0'])} {_fmt(e['t1'])} "
                    "sampled 1 2 0\n"
                )
                os_.write(f"C2KNOTS {len(e['knots'])} "
                          + " ".join(_fmt(v) for v in e["knots"]) + "\n")
                os_.write(f"C2POLES {len(e['poles'])} "
                          + " ".join(_fmt(v) for v in e["poles"]) + "\n")
                if e["rational"]:
                    os_.write(f"C2WEIGHTS {len(e['weights'])} "
                              + " ".join(_fmt(v) for v in e["weights"]) + "\n")
                os_.write(f"C3KNOTS 4 {_fmt(e['t0'])} {_fmt(e['t0'])} "
                          f"{_fmt(e['t1'])} {_fmt(e['t1'])}\n")
                os_.write("C3POLES 6 0 0 0 0 0 0\n")
            os_.write("END\n")
            exported_faces += 1
    return {"faces": exported_faces, "edges": exported_edges, "path": out_path,
            "bbox": bbox}


def _ascii_temp_dir() -> str:
    """Pick a writable ASCII-only directory for the geometry text file.

    The C++ DLL opens the path with narrow ``std::ifstream`` on Windows, which
    cannot open non-ASCII (e.g. Chinese user profile) paths reliably.
    """
    candidates = []
    public = os.environ.get("PUBLIC")
    if public:
        candidates.append(os.path.join(public, "GiantTubeGpu"))
    candidates.append(r"C:\Users\Public\GiantTubeGpu")
    system_drive = os.environ.get("SystemDrive", "C:")
    candidates.append(os.path.join(system_drive + os.sep, "ProgramData", "GiantTubeGpu"))
    for candidate in candidates:
        try:
            candidate.encode("ascii")
            os.makedirs(candidate, exist_ok=True)
            probe = os.path.join(candidate, f".probe_{os.getpid()}")
            with open(probe, "w", encoding="ascii") as fh:
                fh.write("ok")
            os.remove(probe)
            return candidate
        except Exception:  # noqa: BLE001
            continue
    return tempfile.gettempdir()


def _resample_closed(points: np.ndarray, count: int = 2048) -> np.ndarray:
    """Uniform arc-length resampling matching gpu_runner_methods.inc."""
    pts = np.asarray(points, dtype=float)
    if pts.ndim != 2 or pts.shape[0] < 3:
        raise ValueError("轮廓点数不足")
    q = []
    for p in pts:
        if not q or float(np.hypot(p[0] - q[-1][0], p[1] - q[-1][1])) > 1e-10:
            q.append((float(p[0]), float(p[1])))
    if len(q) >= 2 and float(np.hypot(q[0][0] - q[-1][0], q[0][1] - q[-1][1])) < 1e-10:
        q.pop()
    if len(q) < 8:
        raise ValueError("端部轮廓点数不足")
    arr = np.asarray(q, dtype=float)
    nxt = np.roll(arr, -1, axis=0)
    seg = np.linalg.norm(nxt - arr, axis=1)
    s = np.r_[0.0, np.cumsum(seg)]
    total = float(s[-1])
    if total < 1e-8:
        raise ValueError("端部轮廓长度为 0")
    targets = total * np.arange(count, dtype=float) / float(count)
    idx = np.searchsorted(s, targets, side="right") - 1
    idx = np.clip(idx, 0, len(arr) - 1)
    j2 = (idx + 1) % len(arr)
    span = s[idx + 1] - s[idx]
    t = np.where(span > 1e-30, (targets - s[idx]) / np.where(span > 1e-30, span, 1.0), 0.0)
    out = arr[idx] * (1.0 - t)[:, None] + arr[j2] * t[:, None]
    return out


# ---------------------------------------------------------------------------
# Local GPU section session
# ---------------------------------------------------------------------------

def _plane_matrix(planes) -> np.ndarray:
    """Build the packed ``count*12`` float64 plane array for the C API."""
    arr = np.zeros((len(planes), 12), dtype=np.float64)
    from .geometry import orthonormal_basis
    for i, item in enumerate(planes):
        origin = np.asarray(item[0], dtype=float).reshape(3)
        normal = np.asarray(item[1], dtype=float).reshape(3)
        n_hat, u, v = orthonormal_basis(normal)
        arr[i, 0:3] = origin
        arr[i, 3:6] = n_hat
        arr[i, 6:9] = u
        arr[i, 9:12] = v
    return arr


def _invalid_section(origin, normal, reason: str) -> dict:
    n_hat = np.asarray(normal, dtype=float)
    length = float(np.linalg.norm(n_hat))
    n_hat = n_hat / length if length > 1e-12 else np.array([1.0, 0.0, 0.0])
    return {
        "valid": False,
        "reason": reason,
        "center": np.asarray(origin, dtype=float),
        "normal": n_hat,
        "plane_offset_mm": 0.0,
        "intersection_fuzzy_mm": 0.0,
        "contour_repairs": [],
    }


def _polygon_length_2d(points) -> float:
    arr = np.asarray(points, dtype=float)
    if arr.ndim != 2 or len(arr) < 3:
        return 0.0
    nxt = np.roll(arr, -1, axis=0)
    return float(np.sum(np.linalg.norm(nxt - arr, axis=1)))


def _polygon_area_2d(points) -> float:
    arr = np.asarray(points, dtype=float)
    if arr.ndim != 2 or len(arr) < 3:
        return 0.0
    x = arr[:, 0]
    y = arr[:, 1]
    return float(0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(np.roll(x, -1), y)))


def _convex_hull_2d(points) -> list[tuple[float, float]]:
    """Andrew monotone chain matching gpu_tube_plugin.convert._convex_hull."""
    arr = np.asarray(points, dtype=float)
    if arr.ndim != 2 or arr.shape[1] < 2:
        return []
    mask = np.isfinite(arr[:, 0]) & np.isfinite(arr[:, 1])
    pts = sorted({(round(float(x), 9), round(float(y), 9)) for x, y in arr[mask]})
    if len(pts) <= 2:
        return pts

    def _cross(o, a, b) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    for pt in pts:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], pt) <= 0:
            lower.pop()
        lower.append(pt)
    upper: list[tuple[float, float]] = []
    for pt in reversed(pts):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], pt) <= 0:
            upper.pop()
        upper.append(pt)
    return lower[:-1] + upper[:-1]


def _repair_gpu_contour(points: np.ndarray, expected: float):
    """Replace an over-long flared GPU ring by its convex hull when lengths match."""
    if not np.isfinite(expected) or expected <= 0 or len(points) < 4:
        return None
    current = _polygon_length_2d(points)
    if current <= expected + max(0.2, expected * 0.005):
        return None
    hull = _convex_hull_2d(points)
    if len(hull) < 3:
        return None
    hull_arr = np.asarray(hull, dtype=float)
    hull_len = _polygon_length_2d(hull_arr)
    if abs(hull_len - expected) > max(0.15, expected * 0.003):
        return None
    return hull_arr, float(current), float(hull_len)


def _build_section(origin, normal, outer_xy, inner_xy, meta, *, details: bool,
                   source: str = "local_gpu_exact") -> dict:
    from .brep_sections import contour_thickness
    from .geometry import orthonormal_basis

    origin = np.asarray(origin, dtype=float)
    n_hat, u, v = orthonormal_basis(np.asarray(normal, dtype=float))
    cx, cy = float(meta[4]), float(meta[5])
    center = origin + cx * u + cy * v
    outer_area = float(meta[2])
    inner_area = float(meta[3])
    section = {
        "valid": True,
        "center": center,
        "normal": n_hat,
        "basis_u": u,
        "basis_v": v,
        "perimeter": float(meta[0]),
        "inner_perimeter": float(meta[1]),
        "outer_area": outer_area,
        "inner_area": inner_area,
        "contour_repairs": [],
        "plane_offset_mm": 0.0,
        "intersection_fuzzy_mm": 0.0,
        "measurement_source": source,
    }
    if not details:
        return section
    outer = np.asarray(outer_xy, dtype=float).reshape(-1, 2)
    inner = np.asarray(inner_xy, dtype=float).reshape(-1, 2)
    raw_outer = outer - np.array([cx, cy])
    raw_inner = inner - np.array([cx, cy])
    gpu_repairs = {}
    outer_rep = _repair_gpu_contour(raw_outer, float(meta[0]))
    if outer_rep is not None:
        raw_outer, orig_len, hull_len = outer_rep
        outer_area = _polygon_area_2d(raw_outer)
        gpu_repairs["outer"] = {
            "original_length_mm": round(orig_len, 4),
            "hull_length_mm": round(hull_len, 4),
            "perimeter_mm": round(float(meta[0]), 4),
        }
        section["contour_repairs"].append("gpu_outer_convex_hull_repair")
    inner_rep = _repair_gpu_contour(raw_inner, float(meta[1]))
    if inner_rep is not None:
        raw_inner, orig_len, hull_len = inner_rep
        inner_area = _polygon_area_2d(raw_inner)
        gpu_repairs["inner"] = {
            "original_length_mm": round(orig_len, 4),
            "hull_length_mm": round(hull_len, 4),
            "perimeter_mm": round(float(meta[1]), 4),
        }
        section["contour_repairs"].append("gpu_inner_convex_hull_repair")
    if gpu_repairs:
        section["gpu_contour_repair"] = gpu_repairs
        section["outer_area"] = float(outer_area)
        section["inner_area"] = float(inner_area)
    try:
        outer_2d = _resample_closed(raw_outer, 2048)
        inner_2d = _resample_closed(raw_inner, 2048)
    except Exception:  # noqa: BLE001 - 与 C++ fill_result 一致：退化时保留原始点
        outer_2d, inner_2d = raw_outer, raw_inner
    outline_3d = center + outer_2d[:, :1] * u + outer_2d[:, 1:] * v
    inner_outline_3d = center + inner_2d[:, :1] * u + inner_2d[:, 1:] * v
    thickness = contour_thickness(outer_2d, inner_2d)
    section.update({
        "outer_2d": outer_2d,
        "inner_2d": inner_2d,
        "outline_3d": outline_3d,
        "inner_outline_3d": inner_outline_3d,
        "thickness": {
            "median_mm": float(thickness["median_mm"]),
            "min_mm": float(thickness["min_mm"]),
            "max_mm": float(thickness["max_mm"]),
            "mean_mm": float(thickness["mean_mm"]),
            "sample_count": int(thickness["sample_count"]),
        },
    })
    return section


class LocalGpuSectionSession:
    """Owns one DLL engine (geometry loaded once) + the cross-process GPU lock."""

    def __init__(self, shape, *, geom_path: Optional[str] = None,
                 lock_path: Optional[str] = None,
                 lock_timeout_s: Optional[float] = None,
                 batch_chunk: Optional[int] = None,
                 max_points: int = MAX_POINTS):
        self._shape = shape
        self._geom_path = geom_path
        self._lock = LocalGpuFileLock(lock_path, lock_timeout_s)
        self._engine = None
        self._lib = None
        self._geom_file: Optional[str] = None
        self._max_points = max(4, int(max_points))
        raw_chunk = (os.environ.get("GTAPP_LOCAL_GPU_CHUNK") or "").strip()
        try:
            env_chunk = int(raw_chunk) if raw_chunk else 0
        except ValueError:
            env_chunk = 0
        self._chunk = max(1, int(batch_chunk or env_chunk or BATCH_CHUNK))
        self._closed = True
        self._recovered_planes = 0

    # -- lifecycle ---------------------------------------------------------
    def open(self) -> "LocalGpuSectionSession":
        if not self._closed:
            return self
        self._lock.acquire()
        try:
            info = probe_local_gpu(force=True)
            if not info.get("available"):
                raise LocalGpuError(info.get("reason") or "本地 GPU 不可用")
            self._lib = _load_library()
            temp_dir = _ascii_temp_dir()
            self._geom_file = os.path.join(
                temp_dir, f"geom_{os.getpid()}_{uuid.uuid4().hex[:12]}.txt")
            dump_shape_geometry(self._shape, self._geom_file)
            errbuf = ctypes.create_string_buffer(1024)
            path_bytes = self._geom_file.encode("utf-8")
            engine = self._lib.gpu_engine_create(
                path_bytes, ctypes.cast(errbuf, ctypes.c_void_p), 1024)
            try:
                if os.path.exists(self._geom_file):
                    os.remove(self._geom_file)
            except OSError:
                pass
            self._geom_file = None
            if not engine:
                message = errbuf.value.decode("utf-8", errors="replace").strip()
                raise LocalGpuError(message or "本地 GPU 引擎初始化失败（gpu_engine_create 返回空）")
            self._engine = engine
            self._closed = False
            return self
        except Exception as exc:
            self._cleanup_after_failed_open()
            if isinstance(exc, LocalGpuError):
                raise
            raise LocalGpuError(str(exc)) from exc

    def _cleanup_after_failed_open(self) -> None:
        if self._geom_file and os.path.exists(self._geom_file):
            try:
                os.remove(self._geom_file)
            except OSError:
                pass
        self._geom_file = None
        self._engine = None
        self._closed = True
        self._lock.release()

    def close(self) -> None:
        if self._engine:
            try:
                self._lib.gpu_engine_destroy(self._engine)
            except Exception as exc:  # noqa: BLE001
                logger.debug("gpu_engine_destroy 失败：%s", exc)
            self._engine = None
        self._lib = None
        self._closed = True
        self._lock.release()

    def __enter__(self):
        return self.open()

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    @property
    def recovered_planes(self) -> int:
        return self._recovered_planes

    # -- cutting -----------------------------------------------------------
    def _cut_chunk(self, chunk_planes, details: bool, coarse: bool,
                   recover_invalid: bool) -> list:
        n = len(chunk_planes)
        if n == 0:
            return []
        lib = self._lib
        engine = self._engine
        if not engine or lib is None:
            raise LocalGpuError("本地 GPU 引擎会话未打开")
        planes_arr = np.ascontiguousarray(_plane_matrix(chunk_planes), dtype=np.float64)
        max_points = self._max_points
        outer_xy = np.zeros((n, max_points * 2), dtype=np.float64)
        inner_xy = np.zeros((n, max_points * 2), dtype=np.float64)
        outer_n = np.zeros(n, dtype=np.int32)
        inner_n = np.zeros(n, dtype=np.int32)
        meta = np.zeros((n, 7), dtype=np.float64)
        status = np.zeros(n, dtype=np.int32)
        coarse_arr = np.asarray(
            [1 if (coarse and not details) else 0 for _ in range(n)], dtype=np.int32)
        rc = lib.gpu_engine_sections(
            engine, n,
            planes_arr.ctypes.data_as(ctypes.c_void_p),
            outer_xy.ctypes.data_as(ctypes.c_void_p),
            outer_n.ctypes.data_as(ctypes.c_void_p),
            inner_xy.ctypes.data_as(ctypes.c_void_p),
            inner_n.ctypes.data_as(ctypes.c_void_p),
            meta.ctypes.data_as(ctypes.c_void_p),
            status.ctypes.data_as(ctypes.c_void_p),
            max_points,
            coarse_arr.ctypes.data_as(ctypes.c_void_p),
        )
        if not rc:
            raise LocalGpuError("本地 GPU 批量切面失败（gpu_engine_sections 返回失败）")
        sections: list = []
        for i, (origin, normal) in enumerate(chunk_planes):
            o = np.asarray(origin, dtype=float).reshape(3)
            nv = np.asarray(normal, dtype=float).reshape(3)
            no, ni = int(outer_n[i]), int(inner_n[i])
            if int(status[i]) == 1 and no >= 3 and ni >= 3:
                on = min(no, max_points)
                inn = min(ni, max_points)
                sections.append(_build_section(
                    o, nv, outer_xy[i, :2 * on].reshape(-1, 2),
                    inner_xy[i, :2 * inn].reshape(-1, 2), meta[i], details=details,
                ))
                continue
            # Per-station OCP recovery only, never whole-batch failure.
            if recover_invalid:
                try:
                    from .brep_sections import section_shape
                    recovered = section_shape(
                        self._shape, o, nv, details=details, deflection=0.0005)
                    if recovered.get("valid"):
                        recovered = dict(recovered)
                        recovered["measurement_source"] = "local_ocp_fine_recovery"
                        self._recovered_planes += 1
                        sections.append(recovered)
                        continue
                    reason = recovered.get("reason") or "no_valid_two_ring_section"
                except Exception as exc:  # noqa: BLE001
                    reason = f"local_ocp_recovery_failed: {exc}"
            else:
                reason = "gpu_no_valid_two_ring_section"
            sections.append(_invalid_section(o, nv, reason))
        return sections

    def cut_planes(self, planes, *, details: bool = True, coarse: Optional[bool] = None,
                   recover_invalid: bool = True) -> list:
        """Cut a batch of planes; returns sections in the same order as ``planes``.

        Each item in ``planes`` is ``(origin, normal)``. Raises
        :class:`LocalGpuError` when the whole GPU batch fails (CUDA error,
        geometry/engine failure); per-station misses are either recovered by
        OCP (when ``recover_invalid``) or returned as invalid sections.
        """
        if self._closed or self._engine is None or self._lib is None:
            raise LocalGpuError("本地 GPU 引擎会话未打开")
        plane_list = [
            (np.asarray(item[0], dtype=float).reshape(3),
             np.asarray(item[1], dtype=float).reshape(3))
            for item in planes
        ]
        if not plane_list:
            return []
        if coarse is None:
            coarse = not details
        sections: list = []
        for start in range(0, len(plane_list), self._chunk):
            chunk = plane_list[start:start + self._chunk]
            sections.extend(self._cut_chunk(chunk, details, coarse, recover_invalid))
        return sections

    def probe_device(self) -> dict:
        """Return the device info for this session's DLL (cached probe)."""
        return probe_local_gpu(force=False)


__all__ = [
    "ENGINE_DLL_NAME",
    "CUDART_DLL_NAME",
    "LocalGpuError",
    "LocalGpuFileLock",
    "LocalGpuSectionSession",
    "resolve_native_dir",
    "engine_dll_path",
    "probe_local_gpu",
    "dump_shape_geometry",
]
