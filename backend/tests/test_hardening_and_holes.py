"""针对跨周期曲面导出、云端 GPU 算法 C 缺口本地补切、销孔 ≤30 mm 补齐、
直异形管滚转防抖、对称半环端面合并、倒角端簇剔除与斜切端口 ARC 判定的专项测试。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
ROOT_DIR = BACKEND_DIR.parent
GNT_DIR = ROOT_DIR / "gnt管件"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core.pp.tube import analyze_tube
from core.pp.tube.canonical import (
    canonicalize_step_file,
    compute_canonical_transform,
    shape_bounding_box,
    write_step_shape,
)
from core.pp.tube.end_treatment import _group_coplanar_end_patches
from core.pp.tube.hole_bridge import (
    HOLE_GAP_MAX_MM,
    bridge_small_hole_gaps,
    recover_cloud_gpu_gaps,
)
from core.pp.tube.local_gpu_engine import _export_bspline_face
from core.pp.tube.measurement_alarms import (
    CODE_WALL_JUMP,
    attach_measurement_alarms,
    detect_wall_thickness_jumps,
)


def _hollow_straight_tube(length=120.0, r_out=16.0, r_in=14.5):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    ax = gp_Ax2(gp_Pnt(0.0, 0.0, 0.0), gp_Dir(1.0, 0.0, 0.0))
    outer = BRepPrimAPI_MakeCylinder(ax, r_out, length).Shape()
    inner = BRepPrimAPI_MakeCylinder(ax, r_in, length).Shape()
    return BRepAlgoAPI_Cut(outer, inner).Shape()


def _drill_pin_hole(tube_shape, x_pos=60.0, radius=4.0):
    """在管件上壁 (+Y, z=0) 钻一个直径 2*radius 的销孔（穿过对称线）。"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    ax = gp_Ax2(gp_Pnt(float(x_pos), 0.0, 0.0), gp_Dir(0.0, 1.0, 0.0))
    drill = BRepPrimAPI_MakeCylinder(ax, float(radius), 40.0).Shape()
    return BRepAlgoAPI_Cut(tube_shape, drill).Shape()


def _mock_section(s: float, wall: float = 1.0, *, source: str = "measured", status: str = "measured"):
    theta = np.linspace(0.0, 2.0 * np.pi, 32, endpoint=False)
    r_out = 20.0
    r_in = r_out - wall
    outer = np.column_stack([r_out * np.cos(theta), r_out * np.sin(theta)])
    inner = np.column_stack([r_in * np.cos(theta), r_in * np.sin(theta)])
    pos = np.array([float(s), 0.0, 0.0])
    u = np.array([0.0, 1.0, 0.0])
    v = np.array([0.0, 0.0, 1.0])
    return {
        "index": 0,
        "cumulative_length": float(s),
        "position": pos.tolist(),
        "normal": [1.0, 0.0, 0.0],
        "basis_u": u.tolist(),
        "basis_v": v.tolist(),
        "perimeter": float(2.0 * np.pi * r_out),
        "inner_perimeter": float(2.0 * np.pi * r_in),
        "equivalent_diameter": float(2.0 * r_out),
        "wall_thickness": float(wall),
        "wall_thickness_min": float(wall),
        "wall_thickness_max": float(wall),
        "wall_thickness_mean": float(wall),
        "wall_area": float(np.pi * (r_out**2 - r_in**2)),
        "centroid_residual_mm": 0.0,
        "normal_deviation_deg": 0.0,
        "measurement_status": status,
        "station_source": source,
        "thickness_sample_count": 32,
        "contour_repairs": [],
        "plane_offset_mm": 0.0,
        "intersection_fuzzy_mm": 0.0,
        "outer_2d": outer.tolist(),
        "inner_2d": inner.tolist(),
        "outline_3d": (pos + outer @ np.vstack([u, v])).tolist(),
        "inner_outline_3d": (pos + inner @ np.vstack([u, v])).tolist(),
    }


def test_local_gpu_periodic_bspline_no_truncation():
    """跨接缝周期 BSpline 导出不得再用 max(u0,0)/min(u1,1) 硬截断，且须与原裁剪参数域 1:1 对齐。"""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.Geom import Geom_BSplineSurface, Geom_RectangularTrimmedSurface
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    cases = [
        ("5329911- MY26 CP ALR DT.stp", 160),
        ("24TK_1442-1.stp", 30),
    ]
    checked = 0
    for fn, min_poles in cases:
        fp = GNT_DIR / fn
        if not fp.is_file():
            continue
        canon = canonicalize_step_file(str(fp))
        try:
            shape = canon["_aligned_shape"]
            bbox = shape_bounding_box(shape)
            exp = TopExp_Explorer(shape, TopAbs_FACE)
            fid = 0
            while exp.More():
                fid += 1
                face = TopoDS.Face_s(exp.Current())
                surf = BRep_Tool.Surface_s(face)
                bs = surf if isinstance(surf, Geom_BSplineSurface) else (
                    surf.BasisSurface() if isinstance(surf, Geom_RectangularTrimmedSurface) else None
                )
                if isinstance(bs, Geom_BSplineSurface) and (bs.IsUPeriodic() or bs.IsVPeriodic()):
                    ad = BRepAdaptor_Surface(face, True)
                    ad_u0, ad_u1 = float(ad.FirstUParameter()), float(ad.LastUParameter())
                    exported = _export_bspline_face(face, fid, bbox, 10.0)
                    assert exported is not None
                    # 必须保留原始 UV 裁剪域 [ad_u0, ad_u1] 且展开节点完整覆盖它
                    assert exported["u0"] == pytest.approx(ad_u0, abs=1e-6)
                    assert exported["u1"] == pytest.approx(ad_u1, abs=1e-6)
                    assert exported["uk"][0] <= exported["u0"] + 1e-7
                    assert exported["uk"][-1] >= exported["u1"] - 1e-7
                    assert (exported["u1"] - exported["u0"]) >= 0.99
                    assert exported["nu"] >= min_poles
                    checked += 1
                exp.Next()
        finally:
            if canon.get("created_temp") and os.path.exists(canon["canonical_path"]):
                os.remove(canon["canonical_path"])
    assert checked >= 1


@pytest.mark.skipif(
    not (GNT_DIR / "5329911- MY26 CP ALR DT.stp").is_file(),
    reason="缺少真实样件 5329911- MY26 CP ALR DT.stp",
)
def test_recover_cloud_gpu_gaps_on_5329911_eliminates_false_wall_jump():
    """模拟云端 GPU 对 5329911 丢掉 s=561.81..619.81 mm（57 站），本地 OCP 补切后应 0 报警。"""
    fp = str(GNT_DIR / "5329911- MY26 CP ALR DT.stp")
    full = analyze_tube(fp, "stp", algorithm="C", use_gpu=False)
    assert "error" not in full
    orig_sections = full["sections_full"]
    canon = canonicalize_step_file(fp)
    try:
        # 挖掉模拟云端 GPU 截断区间（561.81 < s < 619.81）
        gapped = [
            r for r in orig_sections
            if not (561.85 < float(r["cumulative_length"]) < 619.75)
        ]
        assert len(orig_sections) - len(gapped) >= 50
        fake_cloud = dict(full)
        fake_cloud["sections_full"] = gapped
        fake_cloud["analysis_quality"] = dict(full["analysis_quality"])
        fake_cloud["analysis_quality"].pop("alarms", None)
        fake_cloud["analysis_quality"]["warnings"] = []
        fake_cloud["analysis_quality"]["requires_review"] = False

        # 修复前必触发假壁厚突变报警
        before_alarms = detect_wall_thickness_jumps(gapped)
        assert any(a["code"] == CODE_WALL_JUMP for a in before_alarms)

        # 执行云端缺口本地 OCP 补切 + 报警审计
        fixed = recover_cloud_gpu_gaps(
            fake_cloud, canon["canonical_path"], shape=canon["_aligned_shape"]
        )
        fixed = attach_measurement_alarms(fixed)
        assert fixed["analysis_quality"].get("cloud_gpu_local_ocp_recovered_count", 0) >= 50
        assert len(fixed["sections_full"]) >= len(orig_sections) - 2
        assert fixed["analysis_quality"]["alarms"] == []
        assert fixed["analysis_quality"]["requires_review"] is False
    finally:
        if canon.get("created_temp") and os.path.exists(canon["canonical_path"]):
            os.remove(canon["canonical_path"])


def test_hole_bridge_threshold_30mm_and_alarm_behavior():
    """≤30 mm 内部销孔缺口自动补齐且不误报壁厚突变；>30 mm 缺口必须保留报警。"""
    # 1) 25 mm 缺口（<= 30 mm）：即使两侧壁厚差 0.08 mm（渐变斜坡），补齐后也不误报
    secs_small = [_mock_section(float(s), 0.90) for s in range(0, 41)]
    secs_small += [_mock_section(float(s), 0.98) for s in range(65, 101)]
    bridged, gaps = bridge_small_hole_gaps(secs_small, step_mm=1.0, max_gap_mm=HOLE_GAP_MAX_MM)
    assert len(gaps) == 1 and gaps[0]["gap_mm"] == 25.0
    assert any(r.get("hole_interpolated") for r in bridged)
    assert detect_wall_thickness_jumps(bridged) == []

    # 2) 45 mm 缺口（> 30 mm）：不得静默插值掩盖，必须正常触发壁厚突变报警
    secs_big = [_mock_section(float(s), 0.90) for s in range(0, 41)]
    secs_big += [_mock_section(float(s), 1.06) for s in range(85, 121)]
    not_bridged, gaps_big = bridge_small_hole_gaps(secs_big, step_mm=1.0, max_gap_mm=HOLE_GAP_MAX_MM)
    assert gaps_big == []
    assert len(not_bridged) == len(secs_big)
    alarms = detect_wall_thickness_jumps(not_bridged)
    assert any(a["code"] == CODE_WALL_JUMP for a in alarms)


def test_canonical_straight_oval_tube_no_noise_roll():
    """直异形管存在 0.03 mm 噪声时不得误判为弯管乱转滚转角，并应把椭圆长轴对齐到 Y。"""
    rng = np.random.default_rng(42)
    xs = np.linspace(0.0, 700.0, 25)
    pts = np.column_stack([
        xs,
        rng.normal(0.0, 0.02, len(xs)),
        rng.normal(0.0, 0.02, len(xs)),
    ])
    # 构造截面长轴沿 Z（椭圆 25 × 12）的表面点云
    theta = np.linspace(0.0, 2.0 * np.pi, 48, endpoint=False)
    surf = np.vstack([
        np.column_stack([np.full_like(theta, x), 12.0 * np.cos(theta), 25.0 * np.sin(theta)])
        for x in (0.0, 350.0, 700.0)
    ])
    tf = compute_canonical_transform(pts, surface_points=surf)
    assert tf["is_bent"] is False
    # 长轴原在 Z 方向，旋转后应与新坐标 Y 轴平行（|R @ [0,0,1]| 在 Y 分量 ≈ 1）
    mapped_major = tf["R"] @ np.array([0.0, 0.0, 1.0])
    assert abs(float(mapped_major[1])) > 0.99


def test_coplanar_split_ring_end_faces_merged():
    """对称拼合导致平端面分成左右两个 wires==1 的半圆环时，应合并识别为环形平面端面。"""
    patches = [
        {"point": [0.0, 10.0, 5.0], "normal": [-1.0, 0.0, 0.0], "area_mm2": 45.0, "wires": 1},
        {"point": [0.0, 10.0, -5.0], "normal": [-1.0, 0.0, 0.0], "area_mm2": 45.0, "wires": 1},
        {"point": [500.0, 0.0, 0.0], "normal": [1.0, 0.0, 0.0], "area_mm2": 120.0, "wires": 2},
    ]
    merged = _group_coplanar_end_patches(patches)
    assert len(merged) == 2
    assert any(m["split_ring_merged"] is True and m["area_mm2"] == pytest.approx(90.0) for m in merged)
    assert any(m["split_ring_merged"] is False and m["area_mm2"] == pytest.approx(120.0) for m in merged)


def test_algorithm_a_pin_hole_c1_profile_and_section_bridge(tmp_path):
    """管身 z=0 对称线上开 Ø8 mm 销孔：算法 A 在 shorter/upper/lower 基准下均应跨孔 C1 补齐型线并补齐截面缺口，0 报警。"""
    hole_tube = _drill_pin_hole(_hollow_straight_tube(length=120.0, r_out=16.0, r_in=14.5), x_pos=60.0, radius=4.0)
    stp = tmp_path / "tube_with_pin_hole.stp"
    write_step_shape(hole_tube, str(stp))
    # 关闭 preprocess_canonical 确保销孔严格落在 z=0 对称线上，强制覆盖跨孔 C1 样条补齐分支
    for ref in ("shorter", "upper", "lower"):
        res = analyze_tube(
            str(stp),
            "stp",
            algorithm="A",
            use_gpu=False,
            preprocess_canonical=False,
            trim_large_straight=False,
            profile_reference=ref,
        )
        assert "error" not in res, (ref, res)
        aq = res["analysis_quality"]
        assert aq.get("profile_hole_bridged_gaps") is not None, f"ref={ref} 缺少型线跨孔补齐记录"
        assert aq.get("hole_bridged_gaps"), f"ref={ref} 缺少截面销孔补齐记录"
        assert aq["rejected_sections"] == []
        assert aq["alarms"] == []
        assert aq["requires_review"] is False
        assert 118.0 <= res["center_line_length"] <= 121.0


def test_algorithm_a_chamfered_end_cap_cluster_excluded(tmp_path):
    """端口外缘带 1.0 mm × 45° 倒角环的空心管：算法 A 应成组剔除倒角短边簇，首尾法向与壁厚无异常。"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeRevol
    from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt

    # 旋转轴 +X，构造两端外缘带 1 mm × 45° 倒角的 100 mm 空心管截面（OD=32, t=2.0）
    poly = BRepBuilderAPI_MakePolygon()
    for x, y in (
        (0.0, 14.0),
        (0.0, 15.0),
        (1.0, 16.0),
        (99.0, 16.0),
        (100.0, 15.0),
        (100.0, 14.0),
    ):
        poly.Add(gp_Pnt(x, y, 0.0))
    poly.Close()
    prof_face = BRepBuilderAPI_MakeFace(poly.Wire(), True).Face()
    ax = gp_Ax1(gp_Pnt(0.0, 0.0, 0.0), gp_Dir(1.0, 0.0, 0.0))
    chamfered = BRepPrimAPI_MakeRevol(prof_face, ax).Shape()
    stp = tmp_path / "tube_with_chamfer.stp"
    write_step_shape(chamfered, str(stp))

    res = analyze_tube(str(stp), "stp", algorithm="A", use_gpu=False, trim_large_straight=False)
    assert "error" not in res, res
    aq = res["analysis_quality"]
    assert aq["rejected_sections"] == []
    assert aq["alarms"] == []
    assert aq["requires_review"] is False
    # 型线不应混入 45° 倒角斜边造成明显拐弯，端站法向应与 +X/-X 基本平行
    for sec in (res["sections_full"][0], res["sections_full"][-1]):
        assert abs(float(sec["normal"][0])) > 0.99
    assert 97.5 <= res["center_line_length"] <= 101.0


@pytest.mark.skipif(
    not (GNT_DIR / "24TK_2052-2.stp").is_file(),
    reason="缺少真实样件 24TK_2052-2.stp",
)
def test_real_2052_algorithm_a_no_false_oblique_rejection(monkeypatch):
    """24TK_2052-2 斜切端口在算法 A 下不应再把 s=10.1 mm 越界站误报为管身内部缺测。"""
    monkeypatch.setenv("GTAPP_STATION_MM", "10")
    res = analyze_tube(
        str(GNT_DIR / "24TK_2052-2.stp"),
        "stp",
        algorithm="A",
        use_gpu=False,
        trim_large_straight=True,
    )
    assert "error" not in res, res
    aq = res["analysis_quality"]
    assert aq["rejected_sections"] == []
    assert aq["requires_review"] is False
    assert aq["alarms"] == []
