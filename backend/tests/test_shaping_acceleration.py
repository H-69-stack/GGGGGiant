"""硬模成型多进程加速、持久化缓存、双哈希别名与自适应预生成调度测试。"""
from __future__ import annotations

import os
import shutil
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
PARTS_DIR = REPO_ROOT / "gnt管件"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("GTAPP_LICENSE_GATE", "0")
os.environ.setdefault("GTAPP_DEV_TOOLS", "1")


@pytest.fixture
def isolated_cache(tmp_path, monkeypatch):
    cache_dir = tmp_path / "shaping_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("GTAPP_SHAPING_CACHE_DIR", str(cache_dir))
    from core.rfm import shaping_pregen

    with shaping_pregen._COND:
        shaping_pregen._TASKS_BY_KEY.clear()
        shaping_pregen._QUEUE.clear()
        shaping_pregen._CPU_MEASURE_COUNT = 0
    yield cache_dir
    with shaping_pregen._COND:
        shaping_pregen._TASKS_BY_KEY.clear()
        shaping_pregen._QUEUE.clear()
        shaping_pregen._CPU_MEASURE_COUNT = 0


def test_parallel_vs_serial_numerical_equivalence_and_speedup(isolated_cache):
    from core.rfm.shaping_parallel import build_shaping_pair

    stp = PARTS_DIR / "24TK_2052-2.stp"
    if not stp.is_file():
        pytest.skip(f"缺少测试 STEP：{stp}")

    t0 = time.perf_counter()
    serial = build_shaping_pair(str(stp), parting_mode="ab", parting_topology="three", workers=1)
    t_serial = time.perf_counter() - t0

    t1 = time.perf_counter()
    parallel = build_shaping_pair(str(stp), parting_mode="ab", parting_topology="three")
    t_parallel = time.perf_counter() - t1

    print(f"\n[BENCH 24TK_2052-2] serial={t_serial:.2f}s, parallel({parallel['workers_used']}w)={t_parallel:.2f}s, speedup={t_serial/max(t_parallel,0.01):.2f}x")

    assert parallel["outer_entity"]["faces"] == 3
    assert serial["outer_entity"]["faces"] == 3
    assert parallel["outer_entity"]["volume_after"] == pytest.approx(serial["outer_entity"]["volume_after"], rel=1e-5)
    assert parallel["outer_entity"]["parting_measurements"]["isocline_max_angle_deg"] < 1e-5
    assert parallel["outer_entity"]["parting_measurements"]["surface_deviation_mm"] == pytest.approx(
        serial["outer_entity"]["parting_measurements"]["surface_deviation_mm"], abs=1e-4
    )
    assert parallel["has_mandrel"] is True
    assert serial["has_mandrel"] is True
    assert parallel["mandrel_entity"]["faces"] == 3
    assert parallel["mandrel_entity"]["volume_after"] == pytest.approx(serial["mandrel_entity"]["volume_after"], rel=1e-5)
    assert parallel["mandrel_entity"]["fit_max_mm"] == pytest.approx(serial["mandrel_entity"]["fit_max_mm"], abs=1e-4)
    assert len(parallel["outer_stl"]) > 1000
    assert len(parallel["mandrel_stl"]) > 1000
    assert t_parallel < t_serial


def test_cache_alias_hit_force_refresh_and_mold_reuse(isolated_cache, tmp_path):
    from core.rfm import shaping_cache, shaping_pregen

    stp = PARTS_DIR / "24TK_2052-2.stp"
    if not stp.is_file():
        pytest.skip(f"缺少测试 STEP：{stp}")

    # 模拟原始文件与 canonical 副本（加一行无害注释制造不同 SHA-256）
    raw_copy = tmp_path / "raw_upload.stp"
    canonical_copy = tmp_path / "canonical_upload.stp"
    shutil.copy2(stp, raw_copy)
    content = stp.read_bytes()
    canonical_copy.write_bytes(content + b"\n/* canonical alias test */\n")
    assert shaping_cache.sha256_file(str(raw_copy)) != shaping_cache.sha256_file(str(canonical_copy))

    # 第一次计算并落盘
    res1, hit1 = shaping_pregen.acquire_shaping_result(str(raw_copy), part_label="24TK_2052-2")
    assert hit1 is False
    assert res1["outer_entity"]["faces"] == 3

    # 绑定 canonical 别名后，通过 canonical 路径查询与获取必须直接命中缓存
    shaping_pregen.bind_canonical_step(str(raw_copy), str(canonical_copy))
    st = shaping_pregen.get_status_for_step(str(canonical_copy))
    assert st["status"] == "ready"

    t0 = time.perf_counter()
    res2, hit2 = shaping_pregen.acquire_shaping_result(str(canonical_copy), part_label="24TK_2052-2")
    dt_hit = time.perf_counter() - t0
    assert hit2 is True
    assert dt_hit < 2.0
    assert res2["outer_entity"]["volume_after"] == res1["outer_entity"]["volume_after"]
    assert res2["has_mandrel"] is True

    # force=True 跳过缓存强制重算
    res3, hit3 = shaping_pregen.acquire_shaping_result(str(canonical_copy), force=True, part_label="24TK_2052-2")
    assert hit3 is False
    assert res3["outer_entity"]["volume_after"] == pytest.approx(res1["outer_entity"]["volume_after"], rel=1e-5)


def test_adaptive_cpu_guard_dedup_and_attach_wait(isolated_cache, tmp_path):
    from core.rfm import shaping_pregen

    fake_stp = tmp_path / "demo.stp"
    fake_stp.write_bytes(b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n")

    started = threading.Event()
    release = threading.Event()
    calls = []

    def fake_build(step_path, **kwargs):
        calls.append(step_path)
        started.set()
        release.wait(timeout=5.0)
        return {
            "outer_step": b"STEP_OUTER",
            "outer_stl": b"STL_OUTER",
            "outer_preview": {"parts": []},
            "outer_entity": {"applied": True, "faces": 3, "volume_after": 123.4},
            "outer_vertices": 10,
            "outer_faces": 5,
            "quality": {"status": "ok", "max_lateral_seam_deg": 0.0, "min_face_area_mm2": 10.0, "warnings": []},
            "section_summary": {"source": "mock"},
            "has_mandrel": True,
            "mandrel_step": b"STEP_M",
            "mandrel_stl": b"STL_M",
            "mandrel_preview": {"parts": []},
            "mandrel_entity": {"applied": True, "faces": 3, "volume_after": 56.7},
            "mandrel_vertices": 8,
            "mandrel_faces": 4,
            "mandrel_error": None,
            "elapsed_seconds": 0.1,
            "workers_used": 2,
        }

    with mock.patch.object(shaping_pregen, "build_shaping_pair", side_effect=fake_build):
        # 1) 模拟本地 CPU 测量占核期间提交 3 次（模拟批测选 A/B/C 三算法）
        shaping_pregen.begin_cpu_measurement()
        st1 = shaping_pregen.submit_pregen(str(fake_stp), part_label="demo", trigger="batch")
        st2 = shaping_pregen.submit_pregen(str(fake_stp), part_label="demo", trigger="batch")
        st3 = shaping_pregen.submit_pregen(str(fake_stp), part_label="demo", trigger="batch")
        assert st1["status"] == "queued"
        assert st2["status"] == "queued"
        assert st3["status"] == "queued"
        assert not started.wait(timeout=0.3), "CPU 测量未结束前后台预生成不应启动"

        # 2) 释放 CPU 测量门禁后应立即唤醒并只启动 1 次（去重）
        shaping_pregen.end_cpu_measurement()
        assert started.wait(timeout=2.0), "CPU 测量结束后后台预生成应立即启动"

        # 3) 前台同时调用 acquire_shaping_result 应附着等待同一任务，绝不重复计算
        holder = {}

        def front_fetch():
            holder["out"] = shaping_pregen.acquire_shaping_result(str(fake_stp), part_label="demo")

        t = threading.Thread(target=front_fetch)
        t.start()
        time.sleep(0.2)
        release.set()
        t.join(timeout=5.0)
        assert not t.is_alive()
        res, hit = holder["out"]
        assert hit is True
        assert res["outer_entity"]["volume_after"] == 123.4
        assert len(calls) == 1, f"去重+附着等待后只应调用 1 次，实际 {len(calls)} 次"

        # 4) GPU 模式（无 CPU 门禁）应立刻并发运行
        fake_stp2 = tmp_path / "demo_gpu.stp"
        fake_stp2.write_bytes(b"ISO-10303-21;\nHEADER;\n/*gpu*/\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n")
        started.clear()
        shaping_pregen.submit_pregen(str(fake_stp2), part_label="demo_gpu", trigger="upload")
        assert started.wait(timeout=2.0), "无 CPU 测量门禁时（GPU 模式）应立即启动预生成"
        assert len(calls) == 2


def test_shaping_cache_status_endpoint(isolated_cache, tmp_path):
    from app import create_app

    stp = PARTS_DIR / "24TK_2052-2.stp"
    if not stp.is_file():
        pytest.skip(f"缺少测试 STEP：{stp}")

    app = create_app()
    app.config.update(TESTING=True)
    client = app.test_client()
    login = client.post("/api/auth/login", json={"id": "admin", "password": "Admin@2027"})
    assert login.status_code == 200
    headers = {"X-Auth-Token": login.get_json()["token"]}

    with open(stp, "rb") as fh:
        up = client.post(
            "/api/rfm/shaping/upload-step",
            headers=headers,
            data={"file": (fh, "24TK_2052-2.stp")},
            content_type="multipart/form-data",
        )
    assert up.status_code == 200
    up_body = up.get_json()
    assert up_body["cache_status"]["status"] == "none"

    st_res = client.get(f"/api/rfm/shaping/cache-status?upload_id={up_body['upload_id']}", headers=headers)
    assert st_res.status_code == 200
    assert st_res.get_json()["status"] == "none"
    assert st_res.get_json()["source_step_available"] is True

    # 生成一次后应写入缓存；再次请求应 cache_hit=True 且 seconds < 2
    sid = up_body["session_id"]
    g1 = client.post("/api/rfm/generate", headers=headers, json={"session_id": sid})
    assert g1.status_code == 200, g1.get_data(as_text=True)
    assert g1.get_json()["cache_hit"] is False

    st_ready = client.get(f"/api/rfm/shaping/cache-status?upload_id={up_body['upload_id']}", headers=headers)
    assert st_ready.get_json()["status"] == "ready"

    g2 = client.post("/api/rfm/generate", headers=headers, json={"session_id": sid})
    assert g2.status_code == 200
    g2_body = g2.get_json()
    assert g2_body["cache_hit"] is True
    assert g2_body["elapsed_seconds"] < 2.0
    assert g2_body["has_mandrel"] is True

    # 开启反切模具仍复用缓存的外径与芯轴
    p_mold = client.post(
        "/api/rfm/process",
        headers=headers,
        json={"session_id": sid, "config": {"mold_enabled": True, "mold_auto_size": True, "mold_margin": 15}},
    )
    assert p_mold.status_code == 200
    g_mold = client.post("/api/rfm/generate", headers=headers, json={"session_id": sid})
    assert g_mold.status_code == 200
    gm_body = g_mold.get_json()
    assert gm_body["cache_hit"] is True
    assert gm_body["model_kind"] == "mold"
    assert gm_body["has_mandrel"] is True
