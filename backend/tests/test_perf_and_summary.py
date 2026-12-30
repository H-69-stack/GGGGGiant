"""云端 GPU 测量预处理提速、summary_payload 摘要回填与 RFM 会话瘦身测试。"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import numpy as np
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
PARTS_DIR = REPO_ROOT / "gnt管件"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("GTAPP_LICENSE_GATE", "0")
os.environ.setdefault("GTAPP_DEV_TOOLS", "1")


@pytest.mark.parametrize("filename", ["24TK_2052-2.stp", "24TK_1324-2.stp"])
def test_canonicalize_step_lightweight_and_aligned_shape_reuse(tmp_path, filename):
    from core.pp.tube.canonical import canonicalize_step_file

    stp = PARTS_DIR / filename
    if not stp.is_file():
        pytest.skip(f"缺少样本 STEP：{stp}")

    out_canon = tmp_path / f"canon_{filename}"
    t0 = time.perf_counter()
    info = canonicalize_step_file(str(stp), output_path=str(out_canon))
    dt = time.perf_counter() - t0
    print(f"\n[CANON {filename}] elapsed={dt:.2f}s bbox={info['bounding_box']}")

    assert info["applied"] is True
    assert info.get("_aligned_shape") is not None
    bbox = info["bounding_box"]
    assert abs(bbox[0]) < 1.0, f"小端未对齐至原点附近：{bbox}"
    assert bbox[3] > 200.0, f"大端未朝向 +X：{bbox}"
    R = np.asarray(info["rotation_matrix"], dtype=float)
    assert np.allclose(R @ R.T, np.eye(3), atol=1e-6)
    assert np.linalg.det(R) == pytest.approx(1.0, abs=1e-6)
    assert dt < 35.0


def test_summary_payload_write_backfill_and_flattening_equivalence(tmp_path):
    from core.pp.thickness_db import (
        compact_sections_for_summary,
        get_full_analysis,
        get_summary_analysis,
        init_database,
        save_full_analysis,
    )
    from core.rfm.processors import flattening_defaults_for_rows

    db_path = str(tmp_path / "test_tube.db")
    init_database(db_path).close()

    # 构造带大体积 2D/3D 点云的假测量数据（30 站，每站 200 点）
    theta = np.linspace(0, 2 * np.pi, 200, endpoint=False)
    sections = []
    wt_rows = []
    for i in range(30):
        s = float(i * 10.0)
        rx = 25.0 - 0.1 * i
        ry = 20.0 - 0.08 * i
        outer_2d = np.column_stack([rx * np.cos(theta), ry * np.sin(theta)]).tolist()
        inner_2d = np.column_stack([(rx - 1.5) * np.cos(theta), (ry - 1.5) * np.sin(theta)]).tolist()
        outline_3d = [[s, p[0], p[1]] for p in outer_2d]
        sections.append({
            "index": i,
            "cumulative_length": s,
            "position": [s, 0.0, 0.0],
            "normal": [1.0, 0.0, 0.0],
            "basis_u": [0.0, 1.0, 0.0],
            "basis_v": [0.0, 0.0, 1.0],
            "perimeter": float(np.pi * (rx + ry)),
            "wall_thickness": 1.5,
            "outer_2d": outer_2d,
            "inner_2d": inner_2d,
            "outline_3d": outline_3d,
            "inner_outline_3d": outline_3d,
        })
        wt_rows.append({"中心线长度(mm)": s, "外径周长(mm)": float(np.pi * (rx + ry)), "壁厚(mm)": 1.5})

    payload = {
        "algorithm": "A",
        "centerline_length": 290.0,
        "center_line": {"points": [s["position"] for s in sections], "total_length": 290.0},
        "sections_full": sections,
        "wall_thickness_data": wt_rows,
        "centerline_perimeter_data": wt_rows,
        "volume": 1000.0,
    }
    tid, err = save_full_analysis("demo.stp", "demo", "", "stp", "hash1", payload, db_path=db_path)
    assert err is None and tid > 0

    full = get_full_analysis(tid, db_path=db_path)
    summary = get_summary_analysis(tid, db_path=db_path)
    assert summary is not None
    assert summary["results"].get("is_summary_payload") is True

    # 校验精简前后压扁默认长轴与默认 K 完全一致
    d_full = flattening_defaults_for_rows(full["results"]["sections_full"], wt_rows, 2.0, smooth_perimeter=False)
    d_sum = flattening_defaults_for_rows(summary["results"]["sections_full"], wt_rows, 2.0, smooth_perimeter=False)
    assert d_sum["valid"] is True
    assert d_sum["major_axis"] == d_full["major_axis"]
    assert d_sum["fixed_major_axis_mm"] == pytest.approx(d_full["fixed_major_axis_mm"], abs=1e-6)
    assert d_sum["default_k"] == pytest.approx(d_full["default_k"], abs=1e-6)

    # 模拟历史老记录 summary_payload = NULL -> 首次读取自动回填
    conn = init_database(db_path)
    conn.execute("UPDATE tube_analysis SET summary_payload = NULL WHERE id = ?", (tid,))
    conn.commit()
    conn.close()
    rehydrated = get_summary_analysis(tid, db_path=db_path)
    assert rehydrated is not None and rehydrated["results"].get("is_summary_payload") is True
    conn = init_database(db_path)
    row = conn.execute("SELECT summary_payload FROM tube_analysis WHERE id = ?", (tid,)).fetchone()
    conn.close()
    assert row[0] is not None

    # 验证 keep_max_outer_2d=0 时彻底剥离 outer_2d
    no_2d = compact_sections_for_summary(sections, keep_max_outer_2d=0)
    assert all("outer_2d" not in r and "outline_3d" not in r for r in no_2d)
