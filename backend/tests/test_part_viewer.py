"""管件测量与站位三维复原离线可视化工具测试。"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pytest

ROOT_DIR = Path(__file__).resolve().parents[2]
TOOLS_DIR = ROOT_DIR / "tools" / "part_viewer"
VIEWER_DIR = ROOT_DIR / "part_viewer_out" / "viewer"

if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from make_viewer import compute_signed_deviation  # noqa: E402


def test_signed_deviation_sign_and_x_mask():
    """验证有符号偏差符号约定（+外偏 / -内偏）及规范 X 轴掩码过滤。"""
    import trimesh

    # 构建沿 X 轴放置的空心圆管（X ∈ [0, 60], 外半径=10, 内半径=8）
    # trimesh cylinder 默认沿 Z，旋转到 X 轴
    rot = trimesh.transformations.rotation_matrix(np.pi / 2.0, [0, 1, 0])
    trans = trimesh.transformations.translation_matrix([30.0, 0.0, 0.0])
    outer = trimesh.creation.cylinder(radius=10.0, height=60.0, sections=64)
    inner = trimesh.creation.cylinder(radius=8.0, height=64.0, sections=64)
    tube = outer.difference(inner)
    tube.apply_transform(trans @ rot)

    cav_verts = np.array(
        [
            [20.0, 10.25, 0.0],   # 主体区外偏 +0.25
            [30.0, 9.80, 0.0],    # 主体区内偏 -0.20
            [-5.0, 10.0, 0.0],    # X < 0 端面外伸点（应被 X 掩码过滤）
            [65.0, 10.0, 0.0],    # X > 60 端面外伸点（应被 X 掩码过滤）
        ],
        dtype=float,
    )
    # 加入 > 50 个主体有效点以激活掩码
    filler = np.column_stack(
        [np.linspace(5.0, 55.0, 60), np.full(60, 10.0), np.zeros(60)]
    )
    pts = np.vstack([cav_verts, filler])

    devs, stat = compute_signed_deviation(tube, (0.0, 60.0), pts)
    assert devs is not None and stat is not None
    assert devs[0] > 0.20, f"外偏点应为正值，实际={devs[0]}"
    assert devs[1] < -0.15, f"内偏点应为负值，实际={devs[1]}"
    assert stat["overhang"] >= 9.9
    # 主体范围 tp95 不受两端 +/-5mm 外伸点污染
    assert stat["tp95"] < 0.35
    assert stat["tn"] == 62  # 2 个主体测试点 + 60 个填充点


@pytest.mark.parametrize("part_name", ["H0A3Z2-DT", "24TK_2052-2", "24TK_1324-1"])
def test_generated_viewer_outputs_complete(part_name: str):
    """验收 3 个代表件生成页面、JS 语法、A/B/C 复原网格与 STEP 导出完整有效。"""
    html_path = VIEWER_DIR / f"{part_name}.html"
    if not html_path.is_file():
        pytest.skip(f"尚未生成可视化页面 {html_path}（请先运行 measure_all.py 与 make_viewer.py）")

    assert (VIEWER_DIR / "index.html").is_file()
    assert (VIEWER_DIR / "assets" / "three_bundle.min.js").is_file()
    assert (VIEWER_DIR / "open_viewer.py").is_file()
    assert (VIEWER_DIR / "open_viewer.cmd").is_file()

    text = html_path.read_text(encoding="utf-8")
    m = re.search(r"const PAYLOAD = (\{.*?\});\s*\n\s*const PART", text, re.S)
    assert m is not None, f"{part_name}.html 中未找到内嵌 PAYLOAD JSON"
    payload = json.loads(m.group(1))

    # 校验前端脚本 JS 语法无错误（把大 JSON 替换为 {} 后做 node --check）
    scripts = re.findall(r"<script>([\s\S]*?)</script>", text)
    assert scripts, "未找到内嵌主脚本"
    main_js = scripts[-1].replace(m.group(1), "{}")
    fd, tmp_js = tempfile.mkstemp(suffix=".js")
    os.close(fd)
    try:
        Path(tmp_js).write_text(main_js, encoding="utf-8")
        subprocess.run(["node", "--check", tmp_js], check=True)
    finally:
        if os.path.exists(tmp_js):
            os.remove(tmp_js)

    part = payload["part"]
    assert part["name"] == part_name
    assert len(part["orig_mesh"]["v"]) > 300
    assert len(part["orig_mesh"]["t"]) > 300

    for alg in ("A", "B", "C"):
        assert alg in part["algorithms"], f"{part_name} 缺少算法 {alg}"
        a_obj = part["algorithms"][alg]
        assert len(a_obj["stations"]) >= 50
        cm = a_obj["cav_mesh"]
        assert cm["vn"] > 100 and cm["fn"] > 100
        assert len(cm["d"]) == cm["vn"]
        tri_end = cm["tri_end"]
        assert len(tri_end) == len(a_obj["stations"])
        assert tri_end == sorted(tri_end)
        assert tri_end[-1] == len(cm["t"])

        ds = a_obj["dev_stat"]
        assert ds is not None
        assert ds["tp95"] < 0.8, f"{part_name}[{alg}] 主体偏差 tp95 过高: {ds['tp95']}"

        if part_name in ("H0A3Z2-DT", "24TK_2052-2"):
            assert a_obj["skeleton"]["straight_end"]["large_end"]["trimmed"] is True
            assert a_obj["zones_count"]["straight"] > 0

        if alg == "C":
            pl = a_obj["skeleton"]["profile_lines"]
            assert pl is not None
            assert pl["reference_side"] in ("upper", "lower")
            assert len(pl["upper"]["pts"]) >= 10
            assert len(pl["lower"]["pts"]) >= 10

        # 验证 STEP 文件存在且非空
        cav_step = VIEWER_DIR / a_obj["step_cav"]["file"]
        comb_step = VIEWER_DIR / a_obj["step_comb"]["file"]
        assert cav_step.is_file() and cav_step.stat().st_size > 10_000
        assert comb_step.is_file() and comb_step.stat().st_size > 10_000
