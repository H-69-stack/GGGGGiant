"""GPU 切管加速插件融合测试：动态开关、直线段回退、故障回退与前后端控制 API。"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins"))
from core.pp import tube as tube_mod  # noqa: E402


@pytest.fixture
def isolated_switch(tmp_path, monkeypatch):
    state_file = tmp_path / "gpu_tube_runtime.json"
    monkeypatch.setenv("GTAPP_GPU_TUBE_STATE_FILE", str(state_file))
    # 强制“本机无本地 GPU 引擎”，让默认后端断言不受仓库里已编译的
    # backend/native DLL 影响（有 DLL 时默认合法地选 local_gpu）。
    monkeypatch.setenv("GTAPP_LOCAL_GPU_DIR", str(tmp_path / "no_native"))
    monkeypatch.delenv("GTAPP_GPU_TUBE", raising=False)
    monkeypatch.delenv("GTAPP_GPU_TUBE_URL", raising=False)
    monkeypatch.delenv("GTAPP_COMPUTE_BACKEND", raising=False)
    monkeypatch.delenv("GTAPP_LOCAL_GPU_ENGINE_PATH", raising=False)
    monkeypatch.delenv("GTAPP_STRAIGHT_PROBES", raising=False)
    monkeypatch.delenv("GTAPP_STRAIGHT_FILL", raising=False)
    return state_file


def test_runtime_switch_toggle_and_status_hides_token(isolated_switch, monkeypatch):
    # 无历史配置时自动默认：探测 local_gpu，不可用则 local_ocp（不自动选云端）
    assert tube_mod.gpu_tube_enabled() is False
    st = tube_mod.get_gpu_tube_status(probe=False)
    assert st["installed"] is True
    assert st["enabled"] is False
    assert st["active_backend"] in ("local_ocp", "local_gpu")
    assert st["configured_backend"] == st["active_backend"]
    assert st["source"] == "default"
    assert {"local_ocp", "local_gpu", "cloud_gpu"} <= set(st)
    assert "token" not in st
    assert isinstance(st["has_token"], bool)

    # 动态关闭并持久化到运行时开关文件
    off = tube_mod.set_gpu_tube_enabled(False, probe=False)
    assert off["enabled"] is False
    assert off["source"] == "runtime"
    assert off["configured_backend"] == "local_ocp"
    assert isolated_switch.is_file()
    assert tube_mod.gpu_tube_enabled() is False

    # 旧开关语义：开启 -> cloud_gpu
    on = tube_mod.set_gpu_tube_enabled(True, probe=False)
    assert on["enabled"] is True
    assert on["source"] == "runtime"
    assert on["configured_backend"] == "cloud_gpu"
    assert on["active_backend"] in ("cloud_gpu", "local_ocp")
    assert tube_mod.gpu_tube_enabled() is True


def test_analyze_tube_gpu_dispatch_straight_skip_and_fallback(isolated_switch, monkeypatch):
    calls = {"gpu": 0, "ocp": 0}

    def fake_ocp(file_path, **kwargs):
        calls["ocp"] += 1
        return {"source_format": "stp", "analysis_quality": {"warnings": []}, "kwargs": kwargs}

    class FakePlugin:
        __version__ = "1.0.0"

        def __init__(self, *, ok=True, fail=False, fallback=True):
            self._ok = ok
            self._fail = fail
            self._fallback = fallback

        def available(self):
            return self._ok

        def fallback_enabled(self):
            return self._fallback

        def load_config(self):
            return {"url": "http://mock-gpu:5888", "token": "mock", "fallback": self._fallback}

        def analyze_stp(self, file_path, **kwargs):
            calls["gpu"] += 1
            if self._fail:
                raise RuntimeError("mock cloud timeout")
            return {
                "algorithm": "A",  # 旧云端协议把中心线法向称为 A
                "source_format": "stp",
                "analysis_quality": {"backend": "gpu_service", "warnings": []},
            }

    monkeypatch.setattr(tube_mod, "analyze_stp_tube", fake_ocp)

    # 1) 显式 cloud_gpu + 服务正常 -> 走云端 GPU
    monkeypatch.setattr(tube_mod, "_import_gpu_plugin", lambda: FakePlugin(ok=True))
    res = tube_mod.analyze_tube("dummy.stp", "stp", algorithm="C", compute_backend="cloud_gpu")
    assert res["algorithm"] == "C"
    assert res["analysis_quality"]["backend"] == "gpu_service"
    assert calls["gpu"] == 1 and calls["ocp"] == 0

    # 2) 动态关闭开关 -> 走原生 OCP
    tube_mod.set_gpu_tube_enabled(False, probe=False)
    res_off = tube_mod.analyze_tube("dummy.stp", "stp", algorithm="C")
    assert res_off["analysis_quality"]["backend"] == "local_ocp"
    assert "gpu_fallback_reason" not in res_off["analysis_quality"]
    assert calls["ocp"] == 1

    # 3) 开启开关，但显式启用直线段预测量 -> 自动回退原生 OCP 并记录原因
    tube_mod.set_gpu_tube_enabled(True, probe=False)
    res_straight = tube_mod.analyze_tube("dummy.stp", "stp", algorithm="C", straight_probes=5, straight_fill="const")
    assert res_straight["analysis_quality"]["backend"] == "local_ocp"
    assert "直线段预测量" in res_straight["analysis_quality"]["gpu_fallback_reason"]
    assert res_straight["kwargs"]["straight_probes"] == 5

    # 4) GPU 服务不可达 + fallback=True -> 自动回退原生 OCP
    monkeypatch.setattr(tube_mod, "_import_gpu_plugin", lambda: FakePlugin(ok=False, fallback=True))
    res_down = tube_mod.analyze_tube("dummy.stp", "stp", algorithm="C")
    assert res_down["analysis_quality"]["backend"] == "local_ocp"
    assert "不可达" in res_down["analysis_quality"]["gpu_fallback_reason"]

    # 5) GPU 运行报错 + fallback=True -> 自动回退原生 OCP
    monkeypatch.setattr(tube_mod, "_import_gpu_plugin", lambda: FakePlugin(ok=True, fail=True, fallback=True))
    res_err = tube_mod.analyze_tube("dummy.stp", "stp", algorithm="C")
    assert res_err["analysis_quality"]["backend"] == "local_ocp"
    assert "mock cloud timeout" in res_err["analysis_quality"]["gpu_fallback_reason"]

    # 6) fallback=False 时直接抛错
    monkeypatch.setattr(tube_mod, "_import_gpu_plugin", lambda: FakePlugin(ok=False, fallback=False))
    with pytest.raises(RuntimeError, match="禁用回退"):
        tube_mod.analyze_tube("dummy.stp", "stp", algorithm="C")


def test_pp_gpu_toggle_apis_manage_state(isolated_switch, monkeypatch):
    import api.pp as pp_api

    # 避免单测访问真实网络
    fake_plugin = SimpleNamespace(
        __version__="1.0.0",
        load_config=lambda: {"url": "http://mock-gpu:5888", "token": "secret-token-xyz", "fallback": True},
        fallback_enabled=lambda: True,
        get_client=lambda: SimpleNamespace(health=lambda timeout=2.5: {"ok": True, "version": "1.0.0", "slots": [{"gpu": "0,1"}]}),
    )
    monkeypatch.setattr(tube_mod, "_import_gpu_plugin", lambda: fake_plugin)

    app = Flask(__name__)
    app.register_blueprint(pp_api.pp_bp, url_prefix="/api/pp")
    client = app.test_client()

    # PP 端点查询（含探测）且不泄露 token
    r1 = client.get("/api/pp/gpu-status?probe=1")
    assert r1.status_code == 200
    assert r1.json["success"] is True
    assert r1.json["gpu"]["reachable"] is True
    assert r1.json["gpu"]["has_token"] is True
    assert r1.json["gpu"]["active_backend"] in ("local_ocp", "local_gpu")
    assert r1.json["gpu"]["cloud_gpu"]["reachable"] is True
    assert "secret-token-xyz" not in r1.get_data(as_text=True)

    # 非布尔值 / 缺参返回 400
    assert client.post("/api/pp/gpu-toggle", json={"enabled": "yes"}).status_code == 400
    assert client.post("/api/pp/gpu-toggle", json={}).status_code == 400

    # 在 PP 页关闭并核对状态
    r2 = client.post("/api/pp/gpu-toggle", json={"enabled": False})
    assert r2.status_code == 200
    assert r2.json["gpu"]["enabled"] is False
    r3 = client.get("/api/pp/gpu-status?probe=0")
    assert r3.status_code == 200
    assert r3.json["gpu"]["enabled"] is False

    # 重新开启（含探测）并核对状态
    r4 = client.post("/api/pp/gpu-toggle", json={"enabled": True, "probe": True})
    assert r4.status_code == 200
    assert r4.json["gpu"]["enabled"] is True
    assert r4.json["gpu"]["reachable"] is True
    assert r4.json["gpu"]["configured_backend"] == "cloud_gpu"
    r5 = client.get("/api/pp/gpu-status?probe=0")
    assert r5.json["gpu"]["enabled"] is True
    assert r5.json["gpu"]["configured_backend"] == "cloud_gpu"


def _gpu_section(*, index, s):
    outer = [[14., 0.], [0., 14.], [-14., 0.], [0., -14.]]
    inner = [[12., 0.], [0., 12.], [-12., 0.], [0., -12.]]
    section = {
        "index": index, "valid": True, "cumulative_length": s,
        "position": [0., 0., 0.], "normal": [1., 0., 0.],
        "basis_u": [0., 1., 0.], "basis_v": [0., 0., 1.],
        "perimeter": 88., "inner_perimeter": 76., "wall_thickness": 2.,
        "wall_thickness_min": 2., "wall_thickness_max": 2., "wall_thickness_mean": 2.,
        "wall_area": 100., "equivalent_diameter": 28., "outer_2d": outer, "inner_2d": inner,
        "outline_3d": [[p[0], p[1], 0.] for p in outer],
        "inner_outline_3d": [[p[0], p[1], 0.] for p in inner],
        "measurement_status": "measured", "measurement_source": "gpu_exact_v1",
    }
    return section


def test_plugin_custom_planes_rebuilds_3d_and_skip_start_option(tmp_path, monkeypatch):
    import gpu_tube_plugin as plugin

    stp = tmp_path / "input.stp"
    stp.write_text("STEP mock", encoding="utf-8")
    observed = []

    class FakeClient:
        def measure_file(self, file_path, **kwargs):
            observed.append(kwargs["options"])
            if "planes" in kwargs["options"]:
                section = _gpu_section(index=0, s=12.5)
                section.pop("outline_3d")
                return {
                    "mode": "custom_planes",
                    "algorithm": "C",
                    "sections": [section],
                    "center_line_length": 12.5,
                    "bounding_box": [0., 0., 0., 1., 1., 1.],
                    "volume": 10.,
                    "analysis_quality": {"engine": "custom_planes_cpp"},
                }, {"job_id": "mock"}
            return {"sections_full": [_gpu_section(index=0, s=0.)], "analysis_quality": {}}, {}

    monkeypatch.setattr(plugin, "get_client", lambda: FakeClient())
    plugin.analyze_stp(str(stp), skip_start_end_treatment=True)
    assert observed[0]["skip_start_end_treatment"] is True

    planes = [{
        "index": 0, "s": 12.5, "origin": [0., 0., 0.], "normal": [1., 0., 0.],
        "details": True,
    }]
    result = plugin.section_planes_stp(str(stp), planes)
    assert observed[1]["planes"] == planes
    row = result["custom_plane_results"][0]
    assert row["valid"] is True
    assert row["index"] == 0
    assert len(row["outline_3d"]) == len(row["outer_2d"])
    assert result["sections_full"][0]["cumulative_length"] == 12.5


def test_plugin_custom_planes_old_service_400_and_501_are_unsupported(tmp_path, monkeypatch):
    import gpu_tube_plugin as plugin
    from gpu_tube_plugin import GpuTubeError, GpuTubeUnsupported

    stp = tmp_path / "input.stp"
    stp.write_text("STEP mock", encoding="utf-8")
    planes = [{"index": 0, "s": 0., "origin": [0., 0., 0.], "normal": [1., 0., 0.]}]

    for status in (400, 501):
        class OldClient:
            def measure_file(self, *args, **kwargs):
                raise GpuTubeError("unknown option planes", status=status)

        monkeypatch.setattr(plugin, "get_client", lambda: OldClient())
        with pytest.raises(GpuTubeUnsupported):
            plugin.section_planes_stp(str(stp), planes)


def test_host_trimmed_body_sends_skip_start_to_gpu(monkeypatch):
    captured = {}

    class Plugin:
        def available(self):
            return True

        def analyze_stp(self, file_path, **kwargs):
            captured.update(kwargs)
            return {"algorithm": "A", "analysis_quality": {"backend": "gpu_service", "warnings": []}}

    monkeypatch.setattr(tube_mod, "_import_gpu_plugin", lambda: Plugin())
    result, reason = tube_mod._analyze_stp_with_gpu(
        "body.stp", algorithm="C", sparse_step_mm=25., progress_callback=None,
        end_treatment=None, use_gpu=True, straight_probes=None, straight_fill=None,
        straight_end_mm=None, straight_span_mm=None, skip_start_end_treatment=True,
    )
    assert result is not None and reason is None
    assert captured["algorithm"] == "A"
    assert result["algorithm"] == "C"
    assert captured["skip_start_end_treatment"] is True


def test_host_gpu_adapter_rejects_non_c_without_calling_plugin(monkeypatch):
    called = {"n": 0}

    class Plugin:
        def available(self):
            called["n"] += 1
            return True

        def analyze_stp(self, *args, **kwargs):
            called["n"] += 1
            return {}

    monkeypatch.setattr(tube_mod, "_import_gpu_plugin", lambda: Plugin())
    with pytest.raises(ValueError, match="算法 C"):
        tube_mod._analyze_stp_with_gpu(
            "body.stp", algorithm="A", sparse_step_mm=25., progress_callback=None,
            end_treatment=None, use_gpu=True, straight_probes=None, straight_fill=None,
            straight_end_mm=None, straight_span_mm=None,
        )
    assert called["n"] == 0


def test_plugin_capability_gate_blocks_v1_0_before_submitting_job(tmp_path, monkeypatch):
    import gpu_tube_plugin as plugin
    from gpu_tube_plugin import GpuTubeUnsupported

    stp = tmp_path / "input.stp"
    stp.write_text("STEP mock", encoding="utf-8")
    planes = [{"index": 0, "s": 0., "origin": [0., 0., 0.], "normal": [1., 0., 0.]}]
    calls = {"measure": 0}

    class V10Client:
        def health(self, timeout=None):
            return {"ok": True, "version": "1.0.0"}

        def measure_file(self, *args, **kwargs):
            calls["measure"] += 1
            return {"sections_full": [_gpu_section(index=0, s=0.)], "analysis_quality": {}}, {}

    monkeypatch.setattr(plugin, "get_client", lambda: V10Client())
    with pytest.raises(GpuTubeUnsupported) as exc_skip:
        plugin.analyze_stp(str(stp), skip_start_end_treatment=True)
    assert exc_skip.value.status == 501
    with pytest.raises(GpuTubeUnsupported) as exc_planes:
        plugin.section_planes_stp(str(stp), planes)
    assert exc_planes.value.status == 501
    assert calls["measure"] == 0

    # 插件旧协议 algorithm='A'（中心线法向，不跳过大径端）仍兼容旧版 v1.0.0 服务
    res_a = plugin.analyze_stp(str(stp), skip_start_end_treatment=False)
    assert res_a["sections_full"][0]["cumulative_length"] == 0.0
    assert calls["measure"] == 1

    class V11Client:
        def health(self, timeout=None):
            return {
                "ok": True,
                "version": "1.1.0",
                "capabilities": ["algorithm_a", "custom_planes", "skip_start_end_treatment"],
            }

        def measure_file(self, file_path, **kwargs):
            calls["measure"] += 1
            if "planes" in kwargs["options"]:
                return {
                    "mode": "custom_planes",
                    "algorithm": "B",
                    "sections": [_gpu_section(index=0, s=0.)],
                    "center_line_length": 0.0,
                    "bounding_box": [0., 0., 0., 1., 1., 1.],
                    "volume": 10.,
                    "analysis_quality": {"engine": "custom_planes_cpp_v1"},
                }, {"job_id": "v11"}
            return {"sections_full": [_gpu_section(index=0, s=0.)], "analysis_quality": {}}, {"job_id": "v11"}

    monkeypatch.setattr(plugin, "get_client", lambda: V11Client())
    res_skip = plugin.analyze_stp(str(stp), skip_start_end_treatment=True)
    res_planes = plugin.section_planes_stp(str(stp), planes)
    assert res_skip["sections_full"][0]["cumulative_length"] == 0.0
    assert res_planes["custom_plane_results"][0]["valid"] is True
    assert calls["measure"] == 3
