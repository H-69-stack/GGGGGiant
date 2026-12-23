# -*- coding: utf-8 -*-
"""三态计算后端（local_ocp / local_gpu / cloud_gpu）测试。

覆盖：
- 配置优先级、旧 enabled 格式迁移、API 形态（gpu-status/gpu-mode/gpu-toggle）；
- local_gpu：探测/缺 DLL 回退、几何导出格式、mock DLL 会话、故障注入、跨进程锁；
- 算法 A（型线）/ B（固定 X）/ C（中心线）在 local_gpu 不可用时安全回退 local_ocp，绝不转云端；
- 几何导出结构（LIUYU_GEOM）与 dump_geometry_cpp.cpp 契约逐段对齐。
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import tempfile
from pathlib import Path

import numpy as np
import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins"))
from brep_fixtures import elbow, tube, write_step  # noqa: E402
from core.pp import tube as tube_mod  # noqa: E402
from core.pp.tube import backend_state  # noqa: E402


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    state_file = tmp_path / "gpu_tube_runtime.json"
    monkeypatch.setenv("GTAPP_GPU_TUBE_STATE_FILE", str(state_file))
    for key in ("GTAPP_GPU_TUBE", "GTAPP_GPU_TUBE_URL", "GTAPP_COMPUTE_BACKEND",
                "GTAPP_LOCAL_GPU_DIR", "GTAPP_LOCAL_GPU_ENGINE_PATH",
                "GTAPP_STRAIGHT_PROBES", "GTAPP_STRAIGHT_FILL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GTAPP_LOCAL_GPU_DIR", str(tmp_path / "native"))
    monkeypatch.setenv("GTAPP_LOCAL_GPU_LOCK", str(tmp_path / "local_gpu.lock"))
    return state_file


# ---------------------------------------------------------------------------
# Backend state resolution / migration / API
# ---------------------------------------------------------------------------

def test_backend_priority_and_legacy_migration(isolated_state, monkeypatch):
    # 无配置：自动探测 local_gpu（本机无 DLL -> 不可用）=> local_ocp
    backend, source = backend_state.resolve_compute_backend()
    assert backend == "local_ocp"
    assert source == "default"

    # 环境变量 GTAPP_COMPUTE_BACKEND
    monkeypatch.setenv("GTAPP_COMPUTE_BACKEND", "cloud_gpu")
    assert backend_state.resolve_compute_backend() == ("cloud_gpu", "env")
    monkeypatch.setenv("GTAPP_COMPUTE_BACKEND", "local_gpu")
    assert backend_state.resolve_compute_backend() == ("local_gpu", "env")
    monkeypatch.delenv("GTAPP_COMPUTE_BACKEND")

    # 旧环境变量 GTAPP_GPU_TUBE=0/1
    monkeypatch.setenv("GTAPP_GPU_TUBE", "0")
    assert backend_state.resolve_compute_backend() == ("local_ocp", "env")
    monkeypatch.setenv("GTAPP_GPU_TUBE", "1")
    assert backend_state.resolve_compute_backend() == ("cloud_gpu", "env")
    monkeypatch.delenv("GTAPP_GPU_TUBE")

    # 旧格式运行时文件（仅 enabled 布尔）迁移写回新结构
    isolated_state.write_text(json.dumps({"enabled": True, "updated_at": "2026-01-01 00:00:00"}),
                              encoding="utf-8")
    assert backend_state.resolve_compute_backend() == ("cloud_gpu", "runtime")
    migrated = json.loads(isolated_state.read_text(encoding="utf-8"))
    assert migrated["backend"] == "cloud_gpu"
    assert migrated["enabled"] is True
    assert migrated["updated_at"] == "2026-01-01 00:00:00"
    assert "strict_fallback" in migrated

    isolated_state.write_text(json.dumps({"enabled": False}), encoding="utf-8")
    assert backend_state.resolve_compute_backend() == ("local_ocp", "runtime")
    assert json.loads(isolated_state.read_text(encoding="utf-8"))["backend"] == "local_ocp"

    # 运行时文件优先于环境变量
    backend_state.write_runtime_state("local_gpu")
    monkeypatch.setenv("GTAPP_COMPUTE_BACKEND", "cloud_gpu")
    assert backend_state.resolve_compute_backend() == ("local_gpu", "runtime")

    # 单次调用显式传参优先级最高
    assert backend_state.resolve_compute_backend("local_ocp") == ("local_ocp", "request")
    assert backend_state.resolve_compute_backend(use_gpu=True) == ("cloud_gpu", "request")
    assert backend_state.resolve_compute_backend(None, False) == ("local_ocp", "request")
    with pytest.raises(ValueError):
        backend_state.resolve_compute_backend("bogus")


def test_gpu_mode_api_and_status_contract(isolated_state, monkeypatch):
    import api.pp as pp_api

    app = Flask(__name__)
    app.register_blueprint(pp_api.pp_bp, url_prefix="/api/pp")
    client = app.test_client()

    # 非法 backend -> 400
    r = client.post("/api/pp/gpu-mode", json={"backend": "bogus"})
    assert r.status_code == 400 and r.json["success"] is False
    r = client.post("/api/pp/gpu-mode", json={})
    assert r.status_code == 400

    # 切 local_ocp
    r = client.post("/api/pp/gpu-mode", json={"backend": "local_ocp", "probe": False})
    assert r.status_code == 200 and r.json["success"] is True
    assert r.json["active_backend"] == "local_ocp"
    gpu = r.json["gpu"]
    for key in ("installed", "enabled", "source", "active_backend", "configured_backend",
                "local_ocp", "local_gpu", "cloud_gpu"):
        assert key in gpu
    assert gpu["local_ocp"]["available"] is True
    assert isinstance(gpu["local_ocp"]["workers"], int) and gpu["local_ocp"]["workers"] >= 1
    assert set(gpu["local_gpu"]) >= {"available", "gpu_name", "vram_mb", "compute_cap",
                                     "driver_version", "dll_loaded", "native_dir", "reason"}
    assert set(gpu["cloud_gpu"]) >= {"installed", "url", "reachable", "service_version",
                                     "capabilities", "slots", "health_error"}
    try:
        import gpu_tube_plugin as _plugin
        token_value = str((_plugin.load_config() or {}).get("token") or "")
    except Exception:
        token_value = ""
    if token_value:
        assert token_value not in json.dumps(gpu, ensure_ascii=False)

    # 切 local_gpu：本机无 DLL -> 保存偏好但 active 回落 local_ocp 并带原因
    r = client.post("/api/pp/gpu-mode", json={"backend": "local_gpu", "probe": False})
    assert r.status_code == 200
    assert r.json["gpu"]["configured_backend"] == "local_gpu"
    assert r.json["gpu"]["active_backend"] == "local_ocp"
    assert r.json["gpu"]["active_fallback_reason"]
    assert "实际使用本地 OCP" in r.json["message"]

    # 状态查询返回一致契约
    g = client.get("/api/pp/gpu-status?probe=0").json["gpu"]
    assert g["configured_backend"] == "local_gpu"
    assert g["source"] == "runtime"

    # 切 cloud_gpu（不 probe 网络）
    r = client.post("/api/pp/gpu-mode", json={"backend": "cloud_gpu", "probe": False})
    assert r.status_code == 200
    assert r.json["gpu"]["configured_backend"] == "cloud_gpu"
    assert r.json["gpu"]["installed"] is True
    assert r.json["active_backend"] == r.json["gpu"]["active_backend"]

    # 旧 gpu-toggle 兼容：false -> local_ocp，true -> cloud_gpu
    r = client.post("/api/pp/gpu-toggle", json={"enabled": False, "probe": False})
    assert r.json["gpu"]["configured_backend"] == "local_ocp"
    r = client.post("/api/pp/gpu-toggle", json={"enabled": True, "probe": False})
    assert r.json["gpu"]["configured_backend"] == "cloud_gpu"


# ---------------------------------------------------------------------------
# Local GPU probe / fallback
# ---------------------------------------------------------------------------

def test_local_gpu_probe_without_dll_reports_reason(isolated_state):
    from core.pp.tube.local_gpu_engine import probe_local_gpu
    info = probe_local_gpu(force=True)
    assert info["available"] is False
    assert info["dll_loaded"] is False
    assert "liuyu_gpu_engine.dll" in info["reason"]
    assert info["native_dir"] == os.environ["GTAPP_LOCAL_GPU_DIR"]


def test_local_gpu_fallback_never_crosses_to_cloud(tmp_path, isolated_state, monkeypatch):
    cloud_calls = {"n": 0}

    class CloudPlugin:
        def available(self):
            return True

        def fallback_enabled(self):
            return True

        def analyze_stp(self, *args, **kwargs):
            cloud_calls["n"] += 1
            return {"analysis_quality": {"backend": "gpu_service", "warnings": []}}

        def section_planes_stp(self, *args, **kwargs):
            cloud_calls["n"] += 1
            return {"custom_plane_results": []}

    monkeypatch.setattr(tube_mod, "_import_gpu_plugin", lambda: CloudPlugin())

    # 算法 C（中心线法向）：local_gpu 失败 -> local_ocp（绝不打云端）
    p = tmp_path / "tube.stp"
    write_step(tube(14., 12., 60.), p)
    res = tube_mod.analyze_tube(str(p), "stp", algorithm="C",
                                compute_backend="local_gpu",
                                trim_large_straight=False, preprocess_canonical=False)
    assert "error" not in res
    quality = res["analysis_quality"]
    assert quality["backend"] != "local_gpu_exact"
    assert quality["backend"] == "local_ocp"
    assert "本地 GPU" in quality["gpu_fallback_reason"]
    assert cloud_calls["n"] == 0

    # 算法 B：measure_custom_planes local_gpu -> OCP 回退
    from core.pp.tube.brep_sections import read_shape
    from core.pp.tube.fixed_x_engine import measure_custom_planes
    planes = [(np.array([0., 0., 30.]), np.array([0., 0., 1.]))]
    results, reason, recovered, used_gpu = measure_custom_planes(
        str(p), read_shape(str(p)), planes, compute_backend="local_gpu")
    assert results[0]["valid"] is True
    assert used_gpu is False
    assert "本地 GPU" in reason
    assert cloud_calls["n"] == 0

    # 算法 A（型线法向）：弯管（elbow 夹具）local_gpu 缺 DLL -> local_ocp_profile_c
    p_c = tmp_path / "elbow.stp"
    write_step(elbow(60., 14., 12., 35.), p_c)
    res_a = tube_mod.analyze_tube(str(p_c), "stp", algorithm="A",
                                  compute_backend="local_gpu",
                                  trim_large_straight=False, profile_reference="shorter")
    assert "error" not in res_a, res_a
    assert res_a["algorithm"] == "A"
    assert res_a["analysis_quality"]["backend"] == "local_ocp_profile_c"
    assert "本地 GPU" in res_a["analysis_quality"]["gpu_fallback_reason"]
    assert cloud_calls["n"] == 0


# ---------------------------------------------------------------------------
# Geometry export + mock DLL session
# ---------------------------------------------------------------------------

def test_dump_shape_geometry_format(tmp_path):
    from core.pp.tube.brep_sections import read_shape
    from core.pp.tube.local_gpu_engine import dump_shape_geometry

    p = tmp_path / "elbow.stp"
    write_step(elbow(60., 14., 12., 35.), p)
    shape = read_shape(str(p))
    out = tmp_path / "geom.txt"
    info = dump_shape_geometry(shape, str(out))
    tokens = out.read_text(encoding="ascii").split()
    assert tokens[0] == "LIUYU_GEOM" and tokens[1] == "1"
    assert tokens[2] == "NFACES" and int(tokens[3]) == info["faces"]
    # 结构可被按 gpu_engine.cu 的词法顺序重新扫描
    i = 4
    faces = int(tokens[3])
    for _ in range(faces):
        if tokens[i] == "PLANEFACE":
            i += 2
            assert tokens[i] == "PLANE"
            i += 10
            assert tokens[i] == "BOUNDS"
            i += 5
            assert tokens[i] == "NWIRES"
            nw = int(tokens[i + 1]); i += 2
            for _w in range(nw):
                assert tokens[i] == "WIRE"
                n = int(tokens[i + 1]); i += 2 + 2 * n
            assert tokens[i] == "END"; i += 1
        else:
            assert tokens[i] == "FACE"
            i += 2
            assert tokens[i] == "SURF"
            pdeg, qdeg, nu, nv, rat = (int(v) for v in tokens[i + 1:i + 6])
            i += 6 + 4
            assert tokens[i] == "UKNOTS"
            nuk = int(tokens[i + 1]); i += 2 + nuk
            assert tokens[i] == "VKNOTS"
            nvk = int(tokens[i + 1]); i += 2 + nvk
            assert tokens[i] == "POLES"
            npoles = int(tokens[i + 1]); i += 2 + npoles
            assert nuk == nu + pdeg + 1 and nvk == nv + qdeg + 1
            assert npoles == nu * nv * 3
            if rat:
                assert tokens[i] == "WEIGHTS"
                nw = int(tokens[i + 1]); i += 2 + nw
                assert nw == nu * nv
            assert tokens[i] == "NEDGES"
            nedges = int(tokens[i + 1]); i += 2
            for _e in range(nedges):
                assert tokens[i] == "EDGE"
                i += 7  # EDGE type deg np rat t0 t1
                assert tokens[i] == "sampled"; i += 4  # sampled deg np rat
                assert tokens[i] == "C2KNOTS"
                nk = int(tokens[i + 1]); i += 2 + nk
                assert tokens[i] == "C2POLES"
                npl = int(tokens[i + 1]); i += 2 + npl
                if tokens[i] == "C2WEIGHTS":
                    nw = int(tokens[i + 1]); i += 2 + nw
                assert tokens[i] == "C3KNOTS"; i += 6
                assert tokens[i] == "C3POLES"; i += 8
            assert tokens[i] == "END"; i += 1
    assert i == len(tokens)


def test_mock_dll_session_and_per_station_recovery(tmp_path, isolated_state, monkeypatch):
    from core.pp.tube import local_gpu_engine as lge
    from core.pp.tube.brep_sections import read_shape

    p = tmp_path / "tube.stp"
    write_step(tube(14., 12., 20.), p)
    shape = read_shape(str(p))

    calls = {"create": 0, "destroy": 0, "sections": 0}

    class FakeLib:
        @staticmethod
        def gpu_engine_probe_device(buf, buflen):
            data = {"available": True, "gpu_name": "Mock RTX", "vram_mb": 6144,
                    "compute_cap": "8.6", "driver_version": "12.6", "reason": None}
            raw = json.dumps(data).encode("utf-8")
            ctypes.memmove(buf, raw, min(len(raw), buflen - 1))
            return 1

        @staticmethod
        def gpu_engine_create(path, err, errlen):
            calls["create"] += 1
            assert os.path.isfile(path.decode("utf-8"))
            return 1234

        @staticmethod
        def gpu_engine_destroy(engine):
            calls["destroy"] += 1

        @staticmethod
        def gpu_engine_sections(engine, count, planes, outer_xy, outer_n, inner_xy,
                                inner_n, meta, status, max_points, coarse):
            calls["sections"] += 1
            arr = np.ctypeslib.as_array(ctypes.cast(planes, ctypes.POINTER(ctypes.c_double)),
                                        shape=(count * 12,))
            on = np.ctypeslib.as_array(ctypes.cast(outer_n, ctypes.POINTER(ctypes.c_int)), shape=(count,))
            inn = np.ctypeslib.as_array(ctypes.cast(inner_n, ctypes.POINTER(ctypes.c_int)), shape=(count,))
            st = np.ctypeslib.as_array(ctypes.cast(status, ctypes.POINTER(ctypes.c_int)), shape=(count,))
            m = np.ctypeslib.as_array(ctypes.cast(meta, ctypes.POINTER(ctypes.c_double)),
                                      shape=(count, 7))
            oxy = np.ctypeslib.as_array(ctypes.cast(outer_xy, ctypes.POINTER(ctypes.c_double)),
                                        shape=(count, max_points * 2))
            ixy = np.ctypeslib.as_array(ctypes.cast(inner_xy, ctypes.POINTER(ctypes.c_double)),
                                        shape=(count, max_points * 2))
            for k in range(count):
                # 第 1 个站位模拟 GPU 失败（status=-2），其余返回整圆双闭环
                if k == 1:
                    st[k] = -2
                    continue
                t = np.linspace(0, 2 * np.pi, 256, endpoint=False)
                oxy[k, 0:512:2] = 14.0 * np.cos(t)
                oxy[k, 1:512:2] = 14.0 * np.sin(t)
                ixy[k, 0:512:2] = 12.0 * np.cos(t)
                ixy[k, 1:512:2] = 12.0 * np.sin(t)
                on[k] = 256
                inn[k] = 256
                m[k, 0] = float(2 * np.pi * 14.0)
                m[k, 1] = float(2 * np.pi * 12.0)
                m[k, 2] = float(np.pi * 14.0 ** 2)
                m[k, 3] = float(np.pi * 12.0 ** 2)
                m[k, 4] = 0.0
                m[k, 5] = 0.0
                st[k] = 1
            return 1

    fake = FakeLib()
    monkeypatch.setattr(lge, "_load_library", lambda native_dir=None: fake)
    # 创建假 native 目录，使 probe 看到 DLL 文件
    native = Path(os.environ["GTAPP_LOCAL_GPU_DIR"])
    native.mkdir(parents=True, exist_ok=True)
    (native / lge.ENGINE_DLL_NAME).write_bytes(b"MZ")
    (native / lge.CUDART_DLL_NAME).write_bytes(b"MZ")
    lge._PROBE_CACHE["info"] = None

    info = lge.probe_local_gpu(force=True)
    assert info["available"] is True and info["gpu_name"] == "Mock RTX"

    lock_file = tmp_path / "local_gpu.lock"
    with lge.LocalGpuSectionSession(shape, lock_path=str(lock_file)) as session:
        origin = np.array([0., 0., 10.])
        normal = np.array([0., 0., 1.])
        secs = session.cut_planes([(origin, normal), (origin, normal)], details=True)
        assert len(secs) == 2
        assert secs[0]["valid"] is True
        assert secs[0]["measurement_source"] == "local_gpu_exact"
        assert abs(secs[0]["perimeter"] - 2 * np.pi * 14.0) < 1e-6
        assert abs(secs[0]["thickness"]["median_mm"] - 2.0) < 0.05
        assert len(secs[0]["outer_2d"]) == 2048
        # 第二个站位 GPU 失败 -> 会话内单个站位 OCP 0.0005 回退
        assert secs[1]["valid"] is True
        assert secs[1]["measurement_source"] == "local_ocp_fine_recovery"
        assert session.recovered_planes == 1
    assert calls == {"create": 1, "destroy": 1, "sections": 1}
    # 锁已释放：再次进入立即可用
    with lge.LocalGpuFileLock(str(lock_file), timeout_s=0.5):
        pass


def test_local_gpu_lock_timeout(tmp_path):
    from core.pp.tube.local_gpu_engine import LocalGpuFileLock

    path = tmp_path / "local_gpu.lock"
    holder = LocalGpuFileLock(str(path), timeout_s=1.0)
    holder.acquire()
    try:
        with pytest.raises(TimeoutError):
            LocalGpuFileLock(str(path), timeout_s=0.2).acquire()
    finally:
        holder.release()


def test_build_section_repairs_chorded_flare_contour_via_convex_hull():
    from core.pp.tube.local_gpu_engine import _build_section, _polygon_length_2d

    th = np.linspace(0, 2 * np.pi, 180, endpoint=False)
    circle = np.column_stack([15.0 * np.cos(th), 15.0 * np.sin(th)])
    # 模拟喇叭口串弦：向外环插入向圆心来回折返的弦段，使原始折线周长远超 2*pi*15
    chorded = np.vstack([circle[:20], np.array([[0.0, 0.0], [15.0, 0.0], [0.0, 0.0]]), circle[20:]])
    inner = np.column_stack([13.0 * np.cos(th), 13.0 * np.sin(th)])
    expected_outer = float(2 * np.pi * 15.0)
    expected_inner = float(2 * np.pi * 13.0)
    meta = np.array([
        expected_outer, expected_inner,
        float(np.pi * 15.0 ** 2), float(np.pi * 13.0 ** 2),
        0.0, 0.0, 2.0,
    ], dtype=float)
    assert _polygon_length_2d(chorded) > expected_outer + 20.0

    sec = _build_section(
        np.array([0.0, 0.0, 0.0]),
        np.array([1.0, 0.0, 0.0]),
        chorded, inner, meta, details=True,
    )
    assert "gpu_outer_convex_hull_repair" in sec["contour_repairs"]
    assert sec["gpu_contour_repair"]["outer"]["hull_length_mm"] == pytest.approx(expected_outer, abs=0.1)
    assert _polygon_length_2d(sec["outer_2d"]) == pytest.approx(expected_outer, abs=0.1)
    assert sec["thickness"]["median_mm"] == pytest.approx(2.0, abs=0.05)

    # 真实非凸截面：凸包长度与期望周长差较大，不得误修
    star_r = np.where(np.arange(180) % 2 == 0, 15.0, 10.0)
    concave = np.column_stack([star_r * np.cos(th), star_r * np.sin(th)])
    concave_len = _polygon_length_2d(concave)
    meta_concave = meta.copy()
    meta_concave[0] = concave_len * 0.8  # 人为制造过长，但凸包周长 != expected
    sec_concave = _build_section(
        np.array([0.0, 0.0, 0.0]),
        np.array([1.0, 0.0, 0.0]),
        concave, inner, meta_concave, details=True,
    )
    assert "gpu_contour_repair" not in sec_concave
    assert "gpu_outer_convex_hull_repair" not in sec_concave["contour_repairs"]
