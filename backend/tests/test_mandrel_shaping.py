"""芯轴实体Demo 接入硬模成型（成型）与一体化流水线自动化测试。"""
from __future__ import annotations

import io
import os
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
PARTS_DIR = REPO_ROOT / "gnt管件"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("GTAPP_LICENSE_GATE", "0")
os.environ.setdefault("GTAPP_DEV_TOOLS", "1")


@pytest.fixture(scope="module")
def app_client():
    from app import create_app

    app = create_app()
    app.config.update(TESTING=True)
    client = app.test_client()
    res = client.post("/api/auth/login", json={"id": "admin", "password": "Admin@2027"})
    assert res.status_code == 200
    token = res.get_json()["token"]
    return client, {"X-Auth-Token": token}


@pytest.mark.parametrize("part_name", ["24TK_1324-1", "H0A3Z2-DT"])
def test_build_mandrel_solid_aligned_three_faces(part_name: str):
    from core.rfm.mandrel import build_mandrel_solid
    from core.rfm.outer_envelope import build_outer_cavity

    stp = PARTS_DIR / f"{part_name}.stp"
    if not stp.is_file():
        pytest.skip(f"缺少测试 STEP：{stp}")

    outer = build_outer_cavity(
        stp,
        parting="ab",
        parting_topology="four",
        coordinates="aligned",
        include_preview=False,
    )
    mandrel = build_mandrel_solid(
        stp,
        coordinates="aligned",
        alignment_trsf=outer.alignment_trsf,
        alignment_info=outer.alignment,
        include_preview=True,
    )

    assert mandrel.faces == 3
    assert mandrel.side_faces == 1
    assert mandrel.volume_mm3 > 0
    assert len(mandrel.step_bytes) > 1000
    if mandrel.fit_max_mm is not None:
        assert mandrel.fit_max_mm < 0.1
    assert abs(mandrel.bbox[0]) < 2.0
    assert mandrel.bbox[3] > 200.0
    # 同轴套合校验：芯轴横向范围（Y/Z）应严格处于外径型腔之内
    assert mandrel.bbox[1] > outer.bbox[1] and mandrel.bbox[4] < outer.bbox[4]
    assert mandrel.bbox[2] > outer.bbox[2] and mandrel.bbox[5] < outer.bbox[5]

    pv = mandrel.preview_data
    assert pv is not None
    assert pv["kind"] == "mandrel"
    assert pv["faces"] == 3
    assert [p["kind"] for p in pv["parts"]] == ["mandrel_wall", "mandrel_caps"]
    assert all(len(p["v"]) > 10 and len(p["t"]) > 10 for p in pv["parts"])


def test_mandrel_standalone_alignment_matches_outer_cavity():
    from core.rfm.mandrel import build_mandrel_solid
    from core.rfm.outer_envelope import build_outer_cavity

    stp = PARTS_DIR / "H0A3Z2-DT.stp"
    if not stp.is_file():
        pytest.skip("缺少 H0A3Z2-DT.stp")

    outer = build_outer_cavity(stp, parting="ab", parting_topology="four", coordinates="aligned", include_preview=False)
    passed = build_mandrel_solid(
        stp,
        coordinates="aligned",
        alignment_trsf=outer.alignment_trsf,
        alignment_info=outer.alignment,
        include_preview=False,
    )
    standalone = build_mandrel_solid(stp, coordinates="aligned", include_preview=False)

    assert standalone.faces == 3
    assert standalone.volume_mm3 == pytest.approx(passed.volume_mm3, rel=1e-4)
    for idx in range(6):
        assert standalone.bbox[idx] == pytest.approx(passed.bbox[idx], abs=0.05)


def test_rfm_shaping_generates_outer_cavity_and_mandrel(app_client, tmp_path):
    from core.rfm.mandrel.engine import read_solid

    client, headers = app_client
    stp = PARTS_DIR / "H0A3Z2-DT.stp"
    if not stp.is_file():
        pytest.skip("缺少 H0A3Z2-DT.stp")

    from api import rfm as rfm_api

    sid = "rfm_test_mandrel_shaping"
    rfm_api._save_sess(
        sid,
        {
            "operation": "shaping",
            "config": {
                "parting_mode": "ab",
                "parting_topology": "four",
                "parting_angle": 45.0,
                "mold_enabled": False,
            },
            "source_file_path": str(stp),
            "source_file_name": "H0A3Z2-DT.stp",
            "part_label": "H0A3Z2-DT",
        },
    )

    proc_res = client.post(
        "/api/rfm/process",
        headers=headers,
        json={
            "session_id": sid,
            "config": {
                "parting_mode": "ab",
                "parting_topology": "four",
                "parting_angle": 45.0,
                "mold_enabled": False,
            },
        },
    )
    assert proc_res.status_code == 200

    gen_res = client.post("/api/rfm/generate", headers=headers, json={"session_id": sid})
    assert gen_res.status_code == 200, gen_res.get_data(as_text=True)
    body = gen_res.get_json()
    assert body["success"] is True
    assert body["has_mandrel"] is True
    assert body["mandrel_entity"]["applied"] is True
    assert body["mandrel_entity"]["faces"] == 3
    assert body["mandrel_preview"]["kind"] == "mandrel"
    assert body["mandrel_error"] is None

    dl_outer = client.get(f"/api/rfm/download/{sid}", headers=headers)
    assert dl_outer.status_code == 200
    assert len(dl_outer.data) > 1000

    dl_mandrel = client.get(f"/api/rfm/download-mandrel/{sid}", headers=headers)
    assert dl_mandrel.status_code == 200
    mandrel_solid = read_solid(dl_mandrel.data)
    assert mandrel_solid is not None

    pv_res = client.get(f"/api/rfm/shaping-mandrel-preview/{sid}", headers=headers)
    assert pv_res.status_code == 200
    assert pv_res.get_json()["preview"]["kind"] == "mandrel"

    # 开启反切模具：仅反切外径型腔，芯轴照常完整输出并按 件号_成型_芯轴.step 命名
    mold_proc = client.post(
        "/api/rfm/process",
        headers=headers,
        json={
            "session_id": sid,
            "config": {
                "parting_mode": "ab",
                "parting_topology": "four",
                "parting_angle": 45.0,
                "mold_enabled": True,
                "mold_auto_size": True,
                "mold_margin": 15,
            },
        },
    )
    assert mold_proc.status_code == 200
    mold_gen = client.post("/api/rfm/generate", headers=headers, json={"session_id": sid})
    assert mold_gen.status_code == 200
    mold_body = mold_gen.get_json()
    assert mold_body["model_kind"] == "mold"
    assert mold_body["has_mandrel"] is True
    assert mold_body["mandrel_download_name"] == "H0A3Z2-DT_成型_芯轴.step"
    dl_mandrel_mold = client.get(f"/api/rfm/download-mandrel/{sid}", headers=headers)
    assert dl_mandrel_mold.status_code == 200
    assert "H0A3Z2-DT_成型_芯轴.step" in (
        dl_mandrel_mold.headers.get("Content-Disposition", "")
        + dl_mandrel_mold.headers.get("Content-Disposition", "")
    ) or "filename*" in dl_mandrel_mold.headers.get("Content-Disposition", "")


def test_entity_pipeline_mandrel_route_and_checks(tmp_path):
    from core.entity import checks, contracts, orchestrator
    from core.entity.routes import mandrel as mandrel_route

    stp = PARTS_DIR / "H0A3Z2-DT.stp"
    if not stp.is_file():
        pytest.skip("缺少 H0A3Z2-DT.stp")

    assert mandrel_route.available() is True
    assert orchestrator.c1_impl("H0A3Z2-DT", "成型_芯轴") == "整面芯轴(3面)"

    part_dir = tmp_path / "H0A3Z2-DT"
    spec = contracts.ModelSpec(
        part="H0A3Z2-DT",
        key="成型_芯轴",
        step=str(part_dir / "00_models" / "成型_芯轴.stp"),
        end_treatment="c1",
        out_dir=str(part_dir),
    )
    ctx = contracts.PipelineContext(
        src_dir=str(PARTS_DIR),
        out_root=str(tmp_path),
        parts=["H0A3Z2-DT"],
        routes=("c1",),
        models=("成型_芯轴",),
    )

    res = mandrel_route.run(spec, ctx)
    assert res.status == "ok", res.error
    assert res.rule == "mandrel"
    assert res.faces == 3
    assert os.path.isfile(res.step)

    rec = checks.inspect_step(res.step)
    checks.merge_check(res, rec)
    assert checks.hard_issues(res) == []


def test_build_mandrel_2052_2_no_surface_fold_and_low_error():
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_BSplineSurface
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS
    from core.rfm.mandrel import build_mandrel_solid
    from core.rfm.mandrel.continuous_wall import _check_surface_regularity
    from core.rfm.mandrel.engine import subshapes

    stp = PARTS_DIR / "24TK_2052-2.stp"
    if not stp.is_file():
        pytest.skip(f"缺少测试 STEP：{stp}")

    res = build_mandrel_solid(stp, coordinates="aligned", include_preview=False)
    assert res.faces == 3
    assert res.side_faces == 1
    assert res.volume_mm3 > 0
    assert res.fit_max_mm is not None and res.fit_max_mm < 0.02
    assert res.fit_unmatched_rays <= 2

    bspline = None
    for shape in subshapes(res.shape, TopAbs_FACE):
        surf = BRepAdaptor_Surface(TopoDS.Face_s(shape))
        if surf.GetType() == GeomAbs_BSplineSurface:
            bspline = surf.BSpline()
            break
    assert bspline is not None
    reg = _check_surface_regularity(bspline)
    assert reg["ok"] is True, reg
    assert reg["min_dot_v"] > 0.5, reg
    assert reg["min_dot_u"] > 0.5, reg
