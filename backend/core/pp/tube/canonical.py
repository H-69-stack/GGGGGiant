"""管件导入坐标系预处理与刚体变换工具。

统一将导入的 STEP / STL 管件摆正到与硬模成型一致的规范坐标系：
1. 识别小径端（两端 5 mm 窗口等效直径中位数比较；等径管差值 <= 0.5 mm 时以起点端为准）；
2. 小径端面中心平移至原点 ``(0, 0, 0)``；
3. 小径端环形平面端面朝向管内的法向量作为 ``+X``（无平面端面或 STL 时取小径端前约 5 mm 切向）；
4. 弯管主平面落入 ``xOy`` 平面（``z = 0``）且弯曲拱起统一朝向 ``+Y``，整体关于 ``xOy`` 对称。

说明：
- 预处理采用「粗截面快速预定位 + 刚体变换实体」策略：先切少量粗截面定出真实中心线与大小头，
  再对原始 STEP / STL 实体施加严格正交刚体变换（det(R) = +1，不缩放、不镜像）并写出到独立
  规范化副本，绝不覆盖原始上传文件。
- 仅改变实体空间摆放，不改变下游测量表「大周长端为 cumulative_length = 0」的工艺起点约定。
"""
from __future__ import annotations

import copy
import logging
import os
import shutil
import tempfile
from typing import Callable, Optional

import numpy as np

logger = logging.getLogger(__name__)

def _progress(cb: Optional[Callable[[int, str], None]], pct: int, msg: str) -> None:
    if cb is None:
        return
    try:
        cb(int(pct), str(msg))
    except Exception:  # noqa: BLE001
        pass


def _orthonormalize_rotation(R: np.ndarray) -> np.ndarray:
    """极分解正交化旋转矩阵，确保 OCCT gp_Trsf.SetValues 满足机器精度正交性且 det=+1。"""
    u, _, vt = np.linalg.svd(np.asarray(R, dtype=float))
    orth = u @ vt
    if float(np.linalg.det(orth)) < 0.0:
        u[:, -1] *= -1.0
        orth = u @ vt
    return orth


def identify_small_end_side(
    s: np.ndarray,
    perimeters: np.ndarray,
    *,
    window_mm: float = 5.0,
    size_delta_mm: float = 0.5,
) -> str:
    """识别小径端位于起点 ('start') 还是终点 ('end')，与硬模成型口径严格一致。"""
    s_arr = np.asarray(s, dtype=float)
    p_arr = np.asarray(perimeters, dtype=float)
    if s_arr.size < 2 or p_arr.size != s_arr.size:
        return "start"
    d = p_arr / np.pi
    start_mask = s_arr <= (float(s_arr[0]) + float(window_mm) + 1e-12)
    end_mask = s_arr >= (float(s_arr[-1]) - float(window_mm) + 1e-12)
    d_start = float(np.median(d[start_mask])) if np.any(start_mask) else float(d[0])
    d_end = float(np.median(d[end_mask])) if np.any(end_mask) else float(d[-1])
    if abs(d_start - d_end) <= float(size_delta_mm):
        return "start"
    return "start" if d_start < d_end else "end"


def compute_canonical_transform(
    points: np.ndarray,
    perimeters: Optional[np.ndarray] = None,
    *,
    window_mm: float = 5.0,
    size_delta_mm: float = 0.5,
    small_end_normal: Optional[np.ndarray] = None,
    surface_points: Optional[np.ndarray] = None,
) -> dict:
    """求取「小径端原点、小径端内法向 +X、弯管在 xOy 拱向 +Y」刚体变换。

    变换约定：对任意世界坐标点 ``p``，规范坐标为 ``p' = R @ p + t = (p - origin) @ R.T``。
    """
    pts = np.asarray(points, dtype=float)
    if pts.ndim != 2 or pts.shape[1] != 3 or len(pts) < 2 or not np.all(np.isfinite(pts)):
        raise ValueError("中心线点集无效，无法计算规范坐标系变换")

    arc = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))]
    small_end = "start"
    if perimeters is not None:
        perim_arr = np.asarray(perimeters, dtype=float)
        if perim_arr.size == len(pts) and np.all(np.isfinite(perim_arr)):
            small_end = identify_small_end_side(
                arc, perim_arr, window_mm=window_mm, size_delta_mm=size_delta_mm
            )

    ordered = pts[::-1].copy() if small_end == "end" else pts.copy()
    p_small = ordered[0].copy()
    p_large = ordered[-1].copy()

    rel = ordered - p_small
    chord = p_large - p_small
    chord_len = float(np.linalg.norm(chord))
    if chord_len < 1e-9:
        raise ValueError("管件首尾端面中心重合，无法确定 +X 方向")

    target_s = min(5.0, float(arc[-1]))
    tangent_point = np.array([
        np.interp(target_s, arc, pts[:, axis]) for axis in range(3)
    ]) if small_end == "start" else np.array([
        np.interp(float(arc[-1]) - target_s, arc, pts[:, axis]) for axis in range(3)
    ])
    tangent = tangent_point - p_small
    if small_end_normal is not None:
        ex = np.asarray(small_end_normal, dtype=float).reshape(3).copy()
        if np.linalg.norm(ex) < 1e-12 or not np.all(np.isfinite(ex)):
            raise ValueError("小径端面法向无效，无法确定 +X 方向")
        ex /= np.linalg.norm(ex)
        if float(np.dot(ex, tangent)) < 0.0:
            ex = -ex
    else:
        if float(np.linalg.norm(tangent)) < 1e-9:
            raise ValueError("小径端前 5 mm 中心线退化，无法确定 +X 方向")
        ex = tangent / np.linalg.norm(tangent)

    # 在垂直于首尾弦线的方向计算真实弯曲矢高（避免小端 5 mm 切向采样噪声在长管远端被线性放大成伪偏距）。
    # 提高有效弯管阈值（≥ max(0.001*chord_len, 0.5 mm)），避免直异形管因 0.02 mm 粗截面噪声乱转滚转角。
    chord_dir = chord / chord_len
    chord_lat = rel - (rel @ chord_dir)[:, None] * chord_dir[None, :]
    chord_lat_norms = np.linalg.norm(chord_lat, axis=1)
    max_lat = float(np.max(chord_lat_norms)) if len(chord_lat_norms) else 0.0
    is_bent = bool(max_lat > max(1e-3 * chord_len, 0.5))

    ey = None
    if is_bent:
        _, _, vt = np.linalg.svd(chord_lat, full_matrices=False)
        cand = vt[0] - float(np.dot(vt[0], ex)) * ex
        cand_norm = float(np.linalg.norm(cand))
        if cand_norm > 1e-9:
            ey = cand / cand_norm
    elif surface_points is not None:
        # 直管/微弯异形管：按垂直于 +X 的截面轮廓主轴（长轴）对齐到 Y 轴，确保关于 xOy 对称
        sp = np.asarray(surface_points, dtype=float)
        if sp.ndim == 2 and sp.shape[1] == 3 and len(sp) >= 6:
            sp_rel = sp - p_small
            sp_lat = sp_rel - (sp_rel @ ex)[:, None] * ex[None, :]
            sp_lat = sp_lat - sp_lat.mean(axis=0)
            _, svals, vt = np.linalg.svd(sp_lat, full_matrices=False)
            if len(svals) >= 2 and svals[1] > 1e-6 and svals[0] > 1.02 * svals[1]:
                cand = vt[0] - float(np.dot(vt[0], ex)) * ex
                cand_norm = float(np.linalg.norm(cand))
                if cand_norm > 1e-9:
                    ey = cand / cand_norm
                    # 保证方向确定性：选世界 Y 分量（或 Z 分量）为正的一侧
                    ref_axis = np.array([0.0, 1.0, 0.0]) if abs(float(ey[1])) >= abs(float(ey[2])) else np.array([0.0, 0.0, 1.0])
                    if float(np.dot(ey, ref_axis)) < 0.0:
                        ey = -ey

    if ey is None:
        ref = np.array([0.0, 1.0, 0.0]) if abs(float(ex[1])) <= 0.9 else np.array([0.0, 0.0, 1.0])
        ey = ref - float(np.dot(ref, ex)) * ex
        ey /= np.linalg.norm(ey)
    else:
        if is_bent:
            # 判定 +Y 拱起正负号仍以相对小端切向 ex 的横向偏移为准（单调弯管/J形弯管大端必落在 +Y 侧）
            ex_lat = rel - (rel @ ex)[:, None] * ex[None, :]
            signed = ex_lat @ ey
            mean_signed = float(np.mean(signed))
            ref_scale = max(float(np.max(np.abs(signed))), 1e-12)
            if abs(mean_signed) > 1e-6 * ref_scale:
                if mean_signed < 0.0:
                    ey = -ey
            else:
                peak = float(signed[int(np.argmax(np.abs(signed)))])
                if peak < 0.0:
                    ey = -ey

    ez = np.cross(ex, ey)
    ez /= np.linalg.norm(ez)

    # 行向量为新坐标轴 (ex, ey, ez)：p' = R @ (p - p_small) = R @ p + t
    R = _orthonormalize_rotation(np.vstack((ex, ey, ez)))
    t = -(R @ p_small)

    already_canonical = bool(
        float(np.linalg.norm(p_small)) < 1e-3
        and float(np.linalg.norm(R - np.eye(3))) < 1e-4
    )

    return {
        "R": R,
        "t": t,
        "origin": p_small,
        "small_end_side": small_end,
        "small_end_inward_normal": ex.tolist(),
        "small_end_axis_source": "annular_planar_end_face" if small_end_normal is not None else "small_end_first_5mm_tangent",
        "small_end_orig": p_small.tolist(),
        "large_end_orig": p_large.tolist(),
        "chord_length_mm": chord_len,
        "max_lateral_mm": max_lat,
        "is_bent": is_bent,
        "already_canonical": already_canonical,
    }


def apply_rigid_transform_points(
    points: np.ndarray,
    R: np.ndarray,
    t: Optional[np.ndarray] = None,
) -> np.ndarray:
    """对 (N, 3) 点集施加刚体变换 p' = R @ p + t。"""
    arr = np.asarray(points, dtype=float)
    if arr.size == 0:
        return arr.copy()
    out = arr @ np.asarray(R, dtype=float).T
    if t is not None:
        out = out + np.asarray(t, dtype=float)
    return out


def transform_ocp_shape(shape, R: np.ndarray, t: Optional[np.ndarray] = None):
    """对 OCP TopoDS_Shape 施加严格刚体变换（不修改原 shape 的 Location）。"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Trsf

    R_orth = _orthonormalize_rotation(R)
    tv = np.zeros(3, dtype=float) if t is None else np.asarray(t, dtype=float)
    trsf = gp_Trsf()
    trsf.SetValues(
        float(R_orth[0, 0]), float(R_orth[0, 1]), float(R_orth[0, 2]), float(tv[0]),
        float(R_orth[1, 0]), float(R_orth[1, 1]), float(R_orth[1, 2]), float(tv[1]),
        float(R_orth[2, 0]), float(R_orth[2, 1]), float(R_orth[2, 2]), float(tv[2]),
    )
    # 矩阵已通过 _orthonormalize_rotation 保证严格正交且 det=+1（纯刚体变换，无缩放/镜像）。
    # copy=False 通过 TopLoc_Location 施加无损刚体变换而不重算底层 BSplineSurface/SurfaceOfExtrusion 几何，
    # 避免 Siemens NX 等导出的周期闭合曲面在 copy=True 深拷贝变换时出现参数域/PCurve 畸变；原 shape 不被修改。
    builder = BRepBuilderAPI_Transform(shape, trsf, False)
    builder.Build()
    if not builder.IsDone():
        raise ValueError("STEP 实体刚体变换失败")
    return builder.Shape()


def shape_bounding_box(shape) -> list[float]:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    bbox = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, bbox)
    return [float(v) for v in bbox.Get()]


def write_step_shape(shape, output_path: str) -> str:
    """将 TopoDS_Shape 原子写出为 STEP 文件，兼容 Windows 中文路径。"""
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    target = os.path.abspath(output_path)
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)

    fd, tmp_path = tempfile.mkstemp(prefix="step_canon_", suffix=".stp", dir=parent or None)
    os.close(fd)
    try:
        writer = STEPControl_Writer()
        writer.Transfer(shape, STEPControl_AsIs)
        status = writer.Write(tmp_path)
        if status != IFSelect_RetDone or not os.path.isfile(tmp_path) or os.path.getsize(tmp_path) == 0:
            # 兜底：若当前目录含非 ASCII 路径导致 OCCT 写入失败，经临时文件再搬移
            fd2, ascii_tmp = tempfile.mkstemp(prefix="step_canon_", suffix=".stp")
            os.close(fd2)
            try:
                writer2 = STEPControl_Writer()
                writer2.Transfer(shape, STEPControl_AsIs)
                if writer2.Write(ascii_tmp) != IFSelect_RetDone:
                    raise ValueError(f"STEP 规范化文件写出失败：{target}")
                shutil.copy2(ascii_tmp, tmp_path)
            finally:
                if os.path.exists(ascii_tmp):
                    os.remove(ascii_tmp)
        os.replace(tmp_path, target)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    return target


def _intersect_ray_plane(point: np.ndarray, direction: np.ndarray, plane: dict, max_dist: float = 60.0) -> Optional[np.ndarray]:
    """求过 point 沿 direction 的射线与 plane 的交点；距离越界或近平行返回 None。"""
    p0 = np.asarray(point, dtype=float)
    d = np.asarray(direction, dtype=float)
    d_norm = float(np.linalg.norm(d))
    if d_norm < 1e-12:
        return None
    d = d / d_norm
    pn = np.asarray(plane["normal"], dtype=float)
    pn_norm = float(np.linalg.norm(pn))
    if pn_norm < 1e-12:
        return None
    pn = pn / pn_norm
    denom = float(np.dot(d, pn))
    if abs(denom) < 0.25:
        return None
    pp = np.asarray(plane["point"], dtype=float)
    dist = float(np.dot(pp - p0, pn) / denom)
    if abs(dist) > max_dist:
        return None
    return p0 + dist * d


def _coarse_step_centerline(shape, progress_callback=None) -> tuple[np.ndarray, np.ndarray, Optional[list[dict]]]:
    """STEP 粗截面快速预定位：少量粗切片 + 1 轮法向校正 + 端面/5mm 窗口补采样。"""
    from .brep_engine import _fit
    from .brep_sections import section_shape, shape_points
    from .end_treatment import planar_end_faces
    from .geometry import pca_long_axis

    pts = shape_points(shape)
    origin_pts = pts.mean(axis=0)
    axis = pca_long_axis(pts)
    if axis[int(np.argmax(np.abs(axis)))] < 0:
        axis = -axis
    proj = (pts - origin_pts) @ axis
    lo, hi = float(proj.min()), float(proj.max())
    span = hi - lo
    if span < 5.0:
        raise ValueError("模型轴向范围不足 5 mm，无法执行坐标系预处理")

    def _sample_coarse(n_stations: int):
        grid = np.linspace(lo + 0.05, hi - 0.05, n_stations)
        valid_t, valid_c, valid_p = [], [], []
        for t in grid:
            sec = section_shape(shape, origin_pts + float(t) * axis, axis, details=False, deflection=0.02)
            if sec["valid"]:
                valid_t.append(float(t))
                valid_c.append(np.asarray(sec["center"], dtype=float))
                valid_p.append(float(sec["perimeter"]))
        return valid_t, valid_c, valid_p

    n_coarse = int(np.clip(np.ceil(span / 35.0) + 1, 10, 20))
    valid_t, valid_c, valid_p = _sample_coarse(n_coarse)
    if len(valid_c) < 4:
        valid_t, valid_c, valid_p = _sample_coarse(48)
    if len(valid_c) < 4:
        raise ValueError("预处理粗定位找不到足够的双闭环截面；请检查管件是否中空封闭")

    spline, ts = _fit(np.asarray(valid_c, dtype=float), axis, origin_pts)

    # 1 轮法向校正，消除斜切弯管带来的质心偏置与周长放大
    corr_t, corr_c, corr_p = [], [], []
    for t in valid_t:
        sec = section_shape(shape, spline(t), spline(t, 1), details=False, deflection=0.02)
        if sec["valid"]:
            corr_t.append(float(t))
            corr_c.append(np.asarray(sec["center"], dtype=float))
            corr_p.append(float(sec["perimeter"]))
    if len(corr_c) >= 4:
        valid_t, valid_c, valid_p = corr_t, corr_c, corr_p
        spline, ts = _fit(np.asarray(valid_c, dtype=float), axis, origin_pts)

    # 精确端面中心与两端 5 mm 窗口内周长采样（保证原点精确落在小径端面且大小头判别无误）
    planes = planar_end_faces(shape, axis)
    start_t, end_t = float(ts[0]), float(ts[-1])

    records = list(zip(valid_t, valid_c, valid_p))
    has_two_planes = planes is not None and len(planes) == 2

    if not has_two_planes:
        # 仅非平面端面才向首尾端做 1 mm 步进探测贴近真实端面；平面端面直接用面积质心，省去最多 80 次切面
        def _probe_side(boundary_t: float, limit_t: float, side: int):
            best_t = boundary_t
            best_c = None
            best_p = None
            cursor = boundary_t + side * 1.0
            steps = 0
            while (cursor - limit_t) * side > 0 and steps < 40:
                sec = section_shape(shape, spline(cursor), spline(cursor, 1), details=False, deflection=0.02)
                if not sec["valid"]:
                    break
                best_t = float(cursor)
                best_c = np.asarray(sec["center"], dtype=float)
                best_p = float(sec["perimeter"])
                cursor += side * 1.0
                steps += 1
            return best_t, best_c, best_p

        s_t, s_c, s_p = _probe_side(start_t, lo, -1)
        e_t, e_c, e_p = _probe_side(end_t, hi, 1)

        if s_c is not None:
            records.insert(0, (s_t, s_c, s_p))
            start_t = s_t
        if e_c is not None:
            records.append((e_t, e_c, e_p))
            end_t = e_t
    else:
        # 直接按两环形端面在主轴上的投影范围确定两端 2 / 4.5 mm 窗口参考点
        proj_head = float(np.dot(np.asarray(planes[0]["point"], dtype=float) - origin_pts, axis))
        proj_tail = float(np.dot(np.asarray(planes[-1]["point"], dtype=float) - origin_pts, axis))
        start_t = min(proj_head, proj_tail)
        end_t = max(proj_head, proj_tail)

    # 补充两端 2 mm / 4.5 mm 窗口截面用于可靠识别大小头
    for probe_t in (start_t + 2.0, start_t + 4.5, end_t - 4.5, end_t - 2.0):
        if start_t + 0.3 < probe_t < end_t - 0.3:
            if all(abs(probe_t - rt) > 0.8 for rt, _, _ in records):
                sec = section_shape(shape, spline(probe_t), spline(probe_t, 1), details=False, deflection=0.02)
                if sec["valid"]:
                    records.append((float(probe_t), np.asarray(sec["center"], dtype=float), float(sec["perimeter"])))

    records.sort(key=lambda item: item[0])
    centers = [item[1] for item in records]
    perims = [item[2] for item in records]

    # 环形平面端面的面积质心就是端口面中心，不能再用粗样条的近似交点替代。
    if planes is not None and len(planes) == 2:
        p_head = np.asarray(planes[0]["point"], dtype=float)
        if float(np.linalg.norm(p_head - centers[0])) > 1e-4:
            centers.insert(0, p_head)
            perims.insert(0, perims[0])
        else:
            centers[0] = p_head
        p_tail = np.asarray(planes[-1]["point"], dtype=float)
        if float(np.linalg.norm(p_tail - centers[-1])) > 1e-4:
            centers.append(p_tail)
            perims.append(perims[-1])
        else:
            centers[-1] = p_tail
    else:
        # 非平面端面：用轴向支撑面补齐端心
        head_plane = {"point": (origin_pts + lo * axis).tolist(), "normal": axis.tolist()}
        tail_plane = {"point": (origin_pts + hi * axis).tolist(), "normal": axis.tolist()}
        p_head = _intersect_ray_plane(centers[0], spline(records[0][0], 1), head_plane)
        if p_head is not None and float(np.linalg.norm(p_head - centers[0])) > 1e-4:
            centers.insert(0, p_head)
            perims.insert(0, perims[0])
        p_tail = _intersect_ray_plane(centers[-1], spline(records[-1][0], 1), tail_plane)
        if p_tail is not None and float(np.linalg.norm(p_tail - centers[-1])) > 1e-4:
            centers.append(p_tail)
            perims.append(perims[-1])

    return np.asarray(centers, dtype=float), np.asarray(perims, dtype=float), planes


def canonicalize_step_file(
    step_path: str,
    output_path: Optional[str] = None,
    *,
    progress_callback: Optional[Callable[[int, str], None]] = None,
) -> dict:
    """对 STEP 文件执行粗截面快速预定位 + 刚体变换并写出独立规范化副本。"""
    from .brep_sections import read_shape, shape_points

    src = os.path.abspath(step_path)
    _progress(progress_callback, 1, "坐标系预处理：粗截面快速定位...")
    shape = read_shape(src)
    centers, perims, end_planes = _coarse_step_centerline(shape, progress_callback=progress_callback)
    small_side = identify_small_end_side(
        np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(centers, axis=0), axis=1))], perims
    )
    small_normal = None
    if end_planes is not None and len(end_planes) == 2:
        small_normal = end_planes[-1 if small_side == "end" else 0]["normal"]
    surf_pts = None
    try:
        surf_pts = shape_points(shape)
    except Exception:  # noqa: BLE001
        surf_pts = None
    tf = compute_canonical_transform(
        centers, perims, small_end_normal=small_normal, surface_points=surf_pts
    )

    created_temp = False
    if output_path:
        dst = os.path.abspath(output_path)
    elif tf["already_canonical"]:
        dst = src
    else:
        fd, dst = tempfile.mkstemp(prefix="canonical_", suffix=".stp")
        os.close(fd)
        created_temp = True

    if tf["already_canonical"]:
        if dst != src:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
        aligned_shape = shape
        bbox = shape_bounding_box(shape)
    else:
        _progress(progress_callback, 2, "坐标系预处理：刚体变换实体至规范坐标系...")
        aligned_shape = transform_ocp_shape(shape, tf["R"], tf["t"])
        write_step_shape(aligned_shape, dst)
        # 往返落盘后重新读回，可将 TopLoc_Location 归零并规范化周期闭合面参数域，
        # 确保内存 _aligned_shape 与 canonical_*.stp、多进程 worker 及 GPU 插件读取到的实体一致。
        aligned_shape = read_shape(dst)
        bbox = shape_bounding_box(aligned_shape)

    canon_centers = apply_rigid_transform_points(centers, tf["R"], tf["t"])
    if tf["small_end_side"] == "end":
        canon_centers = canon_centers[::-1].copy()

    return {
        "applied": True,
        "already_canonical": bool(tf["already_canonical"]),
        "canonical_path": dst,
        "created_temp": created_temp,
        "rotation_matrix": tf["R"].tolist(),
        "translation": tf["t"].tolist(),
        "small_end_orig": tf["small_end_orig"],
        "large_end_orig": tf["large_end_orig"],
        "small_end_side": tf["small_end_side"],
        "chord_length_mm": round(float(tf["chord_length_mm"]), 4),
        "max_lateral_mm": round(float(tf["max_lateral_mm"]), 4),
        "is_bent": bool(tf["is_bent"]),
        "bounding_box": bbox,
        "coarse_centerline": canon_centers.tolist(),
        "method": "coarse_sections_xoy",
        "convention": "small_end_yoz_origin_inward_normal_pos_x_bend_xoy_pos_y",
        "_aligned_shape": aligned_shape,
    }


def _coarse_stl_centerline(mesh) -> tuple[np.ndarray, np.ndarray]:
    """STL 粗截面快速预定位：临时 PCA 对齐 +Z 切少量粗截面，再逆变换回原坐标。"""
    import trimesh

    from .geometry import pca_long_axis, rotation_between_vectors
    from .workers import stl_slice_z_chunk

    vertices = np.asarray(mesh.vertices, dtype=float)
    center = vertices.mean(axis=0)
    long_axis = pca_long_axis(vertices)
    if long_axis[int(np.argmax(np.abs(long_axis)))] < 0:
        long_axis = -long_axis
    rot = rotation_between_vectors(long_axis, np.array([0.0, 0.0, 1.0]))
    rot_verts = (rot @ (vertices - center).T).T
    work_mesh = trimesh.Trimesh(vertices=rot_verts, faces=mesh.faces, process=False)

    z_lo = float(work_mesh.bounds[0][2]) + 0.2
    z_hi = float(work_mesh.bounds[1][2]) - 0.2
    span = z_hi - z_lo
    if span < 5.0:
        raise ValueError(f"STL 模型轴向范围不足 5 mm：{span:.2f} mm")

    n_coarse = int(np.clip(np.ceil(span / 15.0) + 1, 14, 36))
    z_grid = np.linspace(z_lo, z_hi, n_coarse)
    # 补充两端 2 mm / 4.5 mm 窗口站位以便可靠区分大小头
    extra = [z_lo + 2.0, z_lo + 4.5, z_hi - 4.5, z_hi - 2.0]
    z_all = np.unique(np.concatenate([z_grid, [z for z in extra if z_lo < z < z_hi]]))
    mesh_bytes = work_mesh.export(file_type="stl")
    slices = stl_slice_z_chunk((mesh_bytes, z_all.tolist()))
    if len(slices) < 4:
        raise ValueError(f"STL 预处理粗切片有效截面不足：{len(slices)}")

    slices.sort(key=lambda item: item["z"])
    # 过滤极端异常周长端（端面斜切碎片）
    perims_all = np.array([s["perimeter"] for s in slices], dtype=float)
    med_p = float(np.median(perims_all))
    if med_p > 0:
        filtered = [s for s in slices if s["perimeter"] <= med_p * 1.4]
        if len(filtered) >= 4:
            slices = filtered

    pts_work = np.array([[s["centroid_2d"][0], s["centroid_2d"][1], s["z"]] for s in slices], dtype=float)
    perims = np.array([s["perimeter"] for s in slices], dtype=float)

    # 端心延拓至 z_lo / z_hi
    if len(pts_work) >= 2:
        if pts_work[0, 2] - (z_lo - 0.2) > 0.05:
            d0 = pts_work[1] - pts_work[0]
            if abs(d0[2]) > 1e-6:
                p_head = pts_work[0] + ((z_lo - 0.2 - pts_work[0, 2]) / d0[2]) * d0
                pts_work = np.vstack([p_head, pts_work])
                perims = np.r_[perims[0], perims]
        if (z_hi + 0.2) - pts_work[-1, 2] > 0.05:
            d1 = pts_work[-1] - pts_work[-2]
            if abs(d1[2]) > 1e-6:
                p_tail = pts_work[-1] + ((z_hi + 0.2 - pts_work[-1, 2]) / d1[2]) * d1
                pts_work = np.vstack([pts_work, p_tail])
                perims = np.r_[perims, perims[-1]]

    pts_world = (rot.T @ pts_work.T).T + center
    return pts_world, perims


def canonicalize_stl_file(
    stl_path: str,
    output_path: Optional[str] = None,
    *,
    progress_callback: Optional[Callable[[int, str], None]] = None,
) -> dict:
    """对 STL 文件执行粗截面快速预定位 + 刚体变换并写出独立规范化副本。"""
    import trimesh

    from .stl_engine import _load_mesh

    src = os.path.abspath(stl_path)
    _progress(progress_callback, 1, "坐标系预处理：STL 粗截面定位...")
    mesh = _load_mesh(src)
    centers, perims = _coarse_stl_centerline(mesh)
    tf = compute_canonical_transform(centers, perims)

    created_temp = False
    if output_path:
        dst = os.path.abspath(output_path)
    elif tf["already_canonical"]:
        dst = src
    else:
        fd, dst = tempfile.mkstemp(prefix="canonical_", suffix=".stl")
        os.close(fd)
        created_temp = True

    if tf["already_canonical"]:
        if dst != src:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
        bounds = mesh.bounds
    else:
        _progress(progress_callback, 2, "坐标系预处理：刚体变换网格至规范坐标系...")
        new_verts = apply_rigid_transform_points(mesh.vertices, tf["R"], tf["t"])
        aligned = trimesh.Trimesh(vertices=new_verts, faces=mesh.faces, process=False)
        parent = os.path.dirname(dst)
        if parent:
            os.makedirs(parent, exist_ok=True)
        aligned.export(dst, file_type="stl")
        bounds = aligned.bounds

    bbox = [
        float(bounds[0][0]), float(bounds[0][1]), float(bounds[0][2]),
        float(bounds[1][0]), float(bounds[1][1]), float(bounds[1][2]),
    ]
    canon_centers = apply_rigid_transform_points(centers, tf["R"], tf["t"])
    if tf["small_end_side"] == "end":
        canon_centers = canon_centers[::-1].copy()

    return {
        "applied": True,
        "already_canonical": bool(tf["already_canonical"]),
        "canonical_path": dst,
        "created_temp": created_temp,
        "rotation_matrix": tf["R"].tolist(),
        "translation": tf["t"].tolist(),
        "small_end_orig": tf["small_end_orig"],
        "large_end_orig": tf["large_end_orig"],
        "small_end_side": tf["small_end_side"],
        "chord_length_mm": round(float(tf["chord_length_mm"]), 4),
        "max_lateral_mm": round(float(tf["max_lateral_mm"]), 4),
        "is_bent": bool(tf["is_bent"]),
        "bounding_box": bbox,
        "coarse_centerline": canon_centers.tolist(),
        "method": "coarse_sections_xoy",
        "convention": "small_end_yoz_origin_inward_normal_pos_x_bend_xoy_pos_y",
    }


def canonicalize_tube_file(
    file_path: str,
    file_type: str,
    output_path: Optional[str] = None,
    *,
    progress_callback: Optional[Callable[[int, str], None]] = None,
) -> dict:
    """统一入口：按文件类型对 STEP 或 STL 管件执行导入坐标系预处理。"""
    ft = (file_type or "").strip().lower().lstrip(".")
    if ft in ("stp", "step"):
        return canonicalize_step_file(file_path, output_path=output_path, progress_callback=progress_callback)
    if ft == "stl":
        return canonicalize_stl_file(file_path, output_path=output_path, progress_callback=progress_callback)
    raise ValueError(f"不支持的文件类型：{file_type}")


def transform_analysis_payload(
    payload: dict,
    R: np.ndarray,
    t: Optional[np.ndarray] = None,
    *,
    bounding_box: Optional[list[float]] = None,
) -> dict:
    """对测量结果 payload 中全部 3D 坐标与方向向量施加刚体变换 p' = R @ p + t, v' = R @ v。

    局部二维轮廓 ``outer_2d`` / ``inner_2d`` 定义在 ``(basis_u, basis_v)`` 局部基中，
    随局部基一起刚体旋转而严格不变。
    """
    R_arr = _orthonormalize_rotation(R)
    t_arr = np.zeros(3, dtype=float) if t is None else np.asarray(t, dtype=float)

    def _pt(v) -> list[float]:
        arr = np.asarray(v, dtype=float)
        return (R_arr @ arr + t_arr).tolist()

    def _vec(v) -> list[float]:
        arr = np.asarray(v, dtype=float)
        return (R_arr @ arr).tolist()

    def _pts(seq) -> list[list[float]]:
        arr = np.asarray(seq, dtype=float)
        if arr.ndim != 2 or arr.shape[1] != 3 or len(arr) == 0:
            return []
        return (arr @ R_arr.T + t_arr).tolist()

    out = copy.deepcopy(payload)

    if isinstance(out.get("center_line_points"), list) and out["center_line_points"]:
        out["center_line_points"] = _pts(out["center_line_points"])

    for key in ("sections_full", "sections_dense"):
        rows = out.get(key)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            if row.get("position") is not None:
                row["position"] = _pt(row["position"])
            for vkey in ("normal", "basis_u", "basis_v"):
                if row.get(vkey) is not None:
                    row[vkey] = _vec(row[vkey])
            for pkey in ("outline_3d", "inner_outline_3d"):
                if row.get(pkey):
                    row[pkey] = _pts(row[pkey])

    sparse = out.get("sections")
    if isinstance(sparse, list):
        for row in sparse:
            if not isinstance(row, dict):
                continue
            if row.get("position") is not None:
                row["position"] = _pt(row["position"])
            if row.get("outline"):
                row["outline"] = _pts(row["outline"])

    quality = out.get("analysis_quality")
    if isinstance(quality, dict):
        for rkey in ("rejected_sections", "excluded_end_rejections"):
            items = quality.get(rkey)
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get("position") is not None:
                    item["position"] = _pt(item["position"])
                if item.get("normal") is not None:
                    item["normal"] = _vec(item["normal"])

    if bounding_box is not None and len(bounding_box) == 6:
        out["bounding_box"] = [float(v) for v in bounding_box]
    else:
        sample_pts = []
        for row in (out.get("sections_full") or []):
            if isinstance(row, dict) and row.get("outline_3d"):
                sample_pts.extend(row["outline_3d"])
        if not sample_pts and out.get("center_line_points"):
            sample_pts = out["center_line_points"]
        if sample_pts:
            arr = np.asarray(sample_pts, dtype=float)
            lo = arr.min(axis=0)
            hi = arr.max(axis=0)
            out["bounding_box"] = [
                float(lo[0]), float(lo[1]), float(lo[2]),
                float(hi[0]), float(hi[1]), float(hi[2]),
            ]

    return out
