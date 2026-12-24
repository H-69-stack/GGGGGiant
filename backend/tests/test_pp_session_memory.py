"""PP sessions must not stack complete mesh-backed analyses in memory."""
from __future__ import annotations

import os
import sys

_BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

os.environ.setdefault("GTAPP_LICENSE_GATE", "0")


def test_retain_only_one_session_and_detach_mesh(monkeypatch, tmp_path):
    import api.pp as pp

    monkeypatch.setattr(pp, "PP_MESH_CACHE_DIR", str(tmp_path))
    with pp._session_lock:
        pp._pp_sessions.clear()
        pp._pp_sessions["old"] = {
            "results": {"mesh_data": {"vertices": [0, 0, 0], "faces": [0, 0, 0]}},
        }
        pp._pp_sessions["keep"] = {
            "results": {"mesh_data": {"vertices": [1, 1, 1], "faces": [0, 0, 0]}},
            "progress": {"done": True},
        }

    pp.detach_session_mesh("keep", pp._pp_sessions["keep"]["results"])
    pp.retain_pp_session("keep")

    assert list(pp._pp_sessions) == ["keep"]
    assert pp._pp_sessions["keep"]["results"]["mesh_data"] is None
    cached = pp._read_mesh_cache("keep")
    assert cached["vertices"] == [1, 1, 1]
    assert pp._read_mesh_cache("old") is None


def test_session_info_omits_mesh_payload(monkeypatch, tmp_path):
    from flask import Flask
    import api.pp as pp

    monkeypatch.setattr(pp, "PP_MESH_CACHE_DIR", str(tmp_path))
    sid = "mesh-session"
    with pp._session_lock:
        pp._pp_sessions.clear()
        pp._pp_sessions[sid] = {
            "original_filename": "fixture.stp",
            "results": {
                "mesh_data": {"vertices": [0, 0, 0, 1, 0, 0, 0, 1, 0], "faces": [0, 1, 2]},
                "sections_full": [],
                "center_line": {"points": [], "total_length": 0},
            },
        }

    app = Flask(__name__)
    app.register_blueprint(pp.pp_bp, url_prefix="/api/pp")
    client = app.test_client()
    info = client.get("/api/pp/session-info", query_string={"id": sid}).json
    assert info["success"] is True
    assert info["mesh_data"] is None
    assert pp._pp_sessions[sid]["results"]["mesh_data"] is None
    cached = pp._read_mesh_cache(sid)
    assert cached["faces"] == [0, 1, 2]


def test_session_info_omits_contours_and_geometry_file_keeps_them(monkeypatch, tmp_path):
    import gzip
    from flask import Flask
    import api.pp as pp

    monkeypatch.setattr(pp, "PP_MESH_CACHE_DIR", str(tmp_path))
    sid = "geom-session"
    section = {
        "cumulative_length": 1.0,
        "perimeter": 10.0,
        "wall_thickness": 1.2,
        "measurement_status": "measured",
        "outer_2d": [[0.0, 1.0], [1.0, 0.0], [0.0, -1.0]],
        "inner_2d": [[0.0, 0.5], [0.5, 0.0], [0.0, -0.5]],
        "outline_3d": [[0.0, 1.0, 0.0], [1.0, 0.0, 0.0], [0.0, -1.0, 0.0]],
        "inner_outline_3d": [[0.0, 0.5, 0.0], [0.5, 0.0, 0.0], [0.0, -0.5, 0.0]],
    }
    with pp._session_lock:
        pp._pp_sessions.clear()
        pp._pp_sessions[sid] = {
            "original_filename": "fixture.stp",
            "results": {
                "mesh_data": None,
                "sections_full": [section],
                "center_line": {"points": [], "total_length": 0},
            },
        }
    pp._write_session_geometry(sid, [section])

    app = Flask(__name__)
    app.register_blueprint(pp.pp_bp, url_prefix="/api/pp")
    client = app.test_client()
    info = client.get("/api/pp/session-info", query_string={"id": sid}).json
    assert info["success"] is True
    assert info["sections_full"][0]["measurement_status"] == "measured"
    assert "outer_2d" not in info["sections_full"][0]
    assert "outline_3d" not in info["sections_full"][0]

    geometry = client.get(f"/api/pp/session-geometry/{sid}")
    assert geometry.status_code == 200
    payload = gzip.decompress(geometry.data)
    loaded = __import__("json").loads(payload)
    assert loaded["sections_full"][0]["outer_2d"] == section["outer_2d"]
    assert loaded["sections_full"][0]["outline_3d"] == section["outline_3d"]
