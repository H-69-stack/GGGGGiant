"""按件 × 算法批量导出工艺实体 STEP。

覆盖用户指定四组：
  1. 扩口：扩口腔体 + 扩口芯轴（2）
  2. 压扁：K = 0.5 / 0.75 / 1.3（3）
  3. 压弯：无压扁 20/70/100/120%（4）；有压扁 K=0.5/0.75/1.0 × 弯度 20/100%（6）
  4. 成型：外径型腔（4 面）、芯轴（3 面）、型腔+芯轴+原管件 配合（3）—— 每件一次

输出：entity_batch_out/<件号>/<算法>/…（第 4 组落在 <件号>/_成型/）
清单：entity_batch_out/清单.json + manifest.jsonl

用法::

    python tools/batch_entity_models.py                 # 全部
    python tools/batch_entity_models.py --parts 24TK_1442-1
    python tools/batch_entity_models.py --skip-shaping  # 只跑 1~3 组
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
import traceback
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "backend"))

CACHE = REPO / "part_viewer_out_v2" / "_cache"
SRC = REPO / "gnt管件"
OUT = REPO / "entity_batch_out"

# 1324-2 的算法 A 端部外推 24 站、全长与其他算法不可比，按约定跳过
SKIP = {("24TK_1324-2", "A")}

K_FLAT = (0.5, 0.75, 1.3)
BEND_NO_FLAT = (20, 70, 100, 120)
BEND_FLAT = tuple((k, pct) for k in (0.5, 0.75, 1.0) for pct in (20, 100))


def log(msg: str) -> None:
    print(msg, flush=True)


def load_measured(part: str, alg: str) -> dict:
    path = CACHE / f"{part}_alg{alg}_measured.json"
    if not path.is_file():
        raise FileNotFoundError(f"缺少测量数据：{path.name}")
    return json.loads(path.read_text(encoding="utf-8"))


def make_ctx(part: str, alg: str):
    """构造 (rows, sections, length)：与页面 RFM 交付給处理器的同形数据。"""
    from core.entity import giant_adapter

    data = load_measured(part, alg)
    sections = data.get("sections_full") or []
    if len(sections) < 3:
        raise ValueError("截面数据不足")
    rows = giant_adapter.build_rows(sections)
    if not all(r.get("x_length") and r.get("y_length") for r in rows):
        rows = giant_adapter.perimeter_matched_axes(rows)
    length = float(rows[-1]["中心线长度(mm)"])
    if length <= 0:
        raise ValueError("工艺长度为 0")
    return rows, sections, length


def _common_flat(proc, length: float) -> None:
    from core.rfm.processors import FlatteningProcessor  # noqa: F401

    proc.flattening_length = min(200.0, length)
    proc.transition_length = min(150.0, max(0.0, length - proc.flattening_length))
    proc.total_length = length
    proc.press_axis = "y"
    proc.canonical_align = True


def _belling_to_canonical(shape, length: float):
    """把扩口回转体（沿 +Z、大径端在 z=0、长 min(200,L)）搬到标准坐标系。

    标准系约定：小径端在原点、大径端朝 +X、关于 xOy 面对称。扩口段本身贴着大径端，
    所以绕 Y 轴转 -90°（Z→-X）再沿 +X 平移 L，使其 z=0 端落在 x=L。
    """
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec

    trsf = gp_Trsf()
    trsf.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 1, 0)), -math.pi / 2)
    move = gp_Trsf()
    move.SetTranslation(gp_Vec(float(length), 0.0, 0.0))
    return BRepBuilderAPI_Transform(shape, move.Multiplied(trsf), True).Shape()


def _smooth_mandrel_solid(stations, radii):
    """把 (轴向站, 半径) 轮廓放样成「1 张光滑侧面 + 2 个平面端盖」= 3 面实体。

    与 ``revolve_profile`` 的折线轮廓不同：折线每段各成一个圆柱/圆锥面，芯轴因此有
    205 面。这里每个站位画一个整圆，再用 ``loft(smooth=True)`` 串成 1 张 B 样条侧面
    —— 与既有「31_成型_芯轴_3面」的实体结构完全一致（1 BSplineSurface + 2 Plane）。

    不用「插值曲线 + 旋转」的原因：旋转面在 STEP 写出时会被转成 B 样条逼近，回读体积
    系统性偏小 0.19%（radius 约 −0.024 mm）；放样面直接写出，回读偏差仅 0.013%。
    """
    from core.common.solid_geometry import ellipse_wire, loft, valid_solid

    z = np.asarray(stations, float)
    r = np.asarray(radii, float)
    keep = np.r_[True, np.hypot(np.diff(z), np.diff(r)) > 1e-8]
    z, r = z[keep], r[keep]
    if len(z) < 2:
        raise ValueError("回转轮廓点数不足")
    if not np.all(np.isfinite(r)) or np.any(r <= 0):
        raise ValueError("回转轮廓半径必须为有限正数")

    # 站位轮廓在「扩口段末端 → 全长末端」之间常常只有一个点（空档可达数百 mm，
    # 如 H0A3Z2-DT 为 200 → 630.46 mm）。二次 B 样条在这种超长空档上会明显鼓起
    # （实测 24TK_1442-1 +0.53%~+1.26%、H0A3Z2-DT +2.73% 体积），因此先按 1 mm
    # 线性加密：加密点共线，放样面严格贴合 π∫r²dz（实测偏差 <0.001%）。
    dense_z = [float(z[0])]
    dense_r = [float(r[0])]
    for zi, ri, zj, rj in zip(z[:-1], r[:-1], z[1:], r[1:]):
        steps = int(np.ceil((zj - zi) / 1.0))
        for k in range(1, steps + 1):
            t = k / float(steps)
            dense_z.append(float(zi + (zj - zi) * t))
            dense_r.append(float(ri + (rj - ri) * t))
    z = np.asarray(dense_z, float)
    r = np.asarray(dense_r, float)

    wires = [
        ellipse_wire((0.0, 0.0, float(zi)), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), float(ri), float(ri))
        for zi, ri in zip(z, r)
    ]
    return valid_solid(loft(wires, smooth=True, max_sections=2000))


def build_belling(rows, sections, length: float):
    """返回 {'腔体': shape, '芯轴': shape}，已搬到标准坐标系。扩口段贴在管件大径端。

    口径（与网页 RFM 页面一致）：
      * 腔体 → 4 面实体（2 张光滑侧面 + 2 个平面端盖），直接复用网页的实体化流水线
        ``core.entity.rfm_bridge.convert_shape``（pipe 不可用时自动走 121 保形）；
      * 芯轴 → 3 面实体（1 张连续回转侧面 + 2 个平面端盖），与「成型_芯轴 3 面」对齐。
    """
    from core.entity import rfm_bridge
    from core.rfm.processors import get_processor

    proc = get_processor("belling")
    proc.set_session_data(None, rows)
    proc.set_sections(sections)
    proc.belling_length = min(200.0, length)
    proc.wall_thickness = 2.0
    proc.wall_thickness_source = "data"
    proc.match_cavity_length = True
    proc.generate_mandrel()
    profile = proc.mandrel_profile or {}
    mandrel_shape = _smooth_mandrel_solid(
        profile.get("stations_mm") or [],
        [float(d) / 2.0 for d in (profile.get("diameters_mm") or [])],
    )
    proc.generate_cavity_model()
    conversion = rfm_bridge.convert_shape(
        proc.cavity_shape, "belling", kind="cavity", entity_route="121", log=log
    )
    log(f"    扩口腔体实体化：{rfm_bridge.describe(conversion['info'])}")
    return {
        "腔体": _belling_to_canonical(conversion["shape"], length),
        "芯轴": _belling_to_canonical(mandrel_shape, length),
    }


def build_flatten(rows, sections, length: float, k: float):
    from core.rfm.processors import get_processor

    proc = get_processor("flattening")
    proc.set_session_data(None, rows)
    proc.set_sections(sections)
    _common_flat(proc, length)
    proc.flattening_ratio = float(k)
    proc.generate_model()
    return {"模型": proc.shape}


def build_bend(rows, sections, length: float, pct: int, k: float | None):
    from core.rfm.processors import get_processor

    proc = get_processor("bending")
    proc.set_session_data(None, rows)
    proc.set_sections(sections)
    _common_flat(proc, length)
    proc.bend_percent = int(pct)
    proc.flattening_executed = k is not None
    proc.flattening_ratio = None if k is None else float(k)
    proc.generate_model()
    return {"模型": proc.shape}


def shaping_one(part: str):
    """外径型腔（4 面）+ 芯轴（3 面）+ 配合（3 实体）。"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopoDS import TopoDS

    from core.rfm.mandrel import build_mandrel_solid
    from core.rfm.mandrel.engine import read_solid, subshapes, volume, write_step
    from core.rfm.outer_envelope import build_outer_cavity, compute_tube_alignment

    path = SRC / f"{part}.stp"
    if not path.is_file():
        raise FileNotFoundError(f"缺少原始 STEP：{path.name}")

    log(f"    · 外径型腔（4 面）…")
    cav = build_outer_cavity(str(path), parting="ab", angle=45.0,
                             parting_topology="four", coordinates="aligned",
                             include_preview=False)
    log(f"    · 芯轴（3 面）…")
    trsf, align = compute_tube_alignment(str(path))
    mand = build_mandrel_solid(str(path), coordinates="aligned",
                               alignment_trsf=trsf, alignment_info=align,
                               include_preview=False)
    log(f"    · 配合（型腔+芯轴+原管件）…")
    tube_solid = read_solid(path.read_bytes())
    tube_aligned = BRepBuilderAPI_Transform(tube_solid, trsf, True).Shape()
    solids = list(subshapes(tube_aligned, TopAbs_SOLID))
    if len(solids) != 1:
        raise RuntimeError(f"原管件对齐后实体数为 {len(solids)}")
    tube_aligned = TopoDS.Solid_s(solids[0])
    return cav, mand, tube_aligned, trsf, align


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--parts", nargs="*", default=None)
    parser.add_argument("--algs", nargs="*", default=None)
    parser.add_argument("--skip-shaping", action="store_true")
    parser.add_argument("--only-shaping", action="store_true")
    parser.add_argument("--only-belling", action="store_true", help="只重跑扩口（腔体 4 面 + 芯轴 3 面）")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()

    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

    from core.common.solid_geometry import step_bytes
    sys.path.insert(0, str(REPO / "tools"))
    from compound_io import verify_compound, write_compound  # noqa: E402

    parts = sorted({p.name.split("_alg")[0] for p in CACHE.glob("*_alg*_measured.json")})
    if args.parts:
        parts = [p for p in parts if p in set(args.parts)]

    manifest_path = args.out / "manifest.jsonl"
    args.out.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text("", encoding="utf-8")

    t_all = time.time()
    records, failures = [], []

    for part in parts:
        algs = sorted({p.name.split("_alg")[1].split("_")[0]
                       for p in CACHE.glob(f"{part}_alg*_measured.json")})
        algs = [a for a in algs if (part, a) not in SKIP]
        if args.algs:
            algs = [a for a in algs if a in set(args.algs)]
        log(f"\n=== {part}  算法 {algs} ===")

        for alg in algs:
            outdir = args.out / part / f"算法{alg}"
            outdir.mkdir(parents=True, exist_ok=True)
            try:
                rows, sections, length = make_ctx(part, alg)
            except Exception as exc:  # noqa: BLE001
                failures.append({"part": part, "alg": alg, "stage": "load", "error": str(exc)})
                log(f"  [{part}/{alg}] 载入失败：{exc}")
                continue
            log(f"  [{part}/{alg}] 工艺长度 {length:.2f} mm，站位 {len(sections)}")

            jobs = []
            if args.only_belling:
                jobs.append(("01_扩口_扩口腔体+芯轴", ("belling", None)))
            elif not args.only_shaping:
                jobs.append(("01_扩口_扩口腔体+芯轴", ("belling", None)))
                for k in K_FLAT:
                    jobs.append((f"10_压扁_K{k:.2f}", ("flat", k)))
                for pct in BEND_NO_FLAT:
                    jobs.append((f"20_压弯_无压扁_{pct}", ("bend", (pct, None))))
                for k, pct in BEND_FLAT:
                    jobs.append((f"21_压弯_压扁_K{k:.2f}_弯{pct}", ("bend", (pct, k))))

            for name, spec in jobs:
                t0 = time.time()
                try:
                    kind, arg = spec
                    if kind == "belling":
                        shapes = build_belling(rows, sections, length)
                        for sub, shape in shapes.items():
                            data = step_bytes(shape)
                            target = outdir / f"0{'12'[list(shapes).index(sub)]}_扩口_{sub}.step"
                            target.write_bytes(data)
                            rec = {"part": part, "alg": alg, "model": target.stem,
                                   "file": str(target.relative_to(REPO)),
                                   "kb": len(data) // 1024,
                                   "seconds": round(time.time() - t0, 2)}
                            records.append(rec)
                            with manifest_path.open("a", encoding="utf-8") as fh:
                                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                            log(f"    ✓ {target.stem}  {rec['kb']} KB")
                        continue
                    if kind == "flat":
                        shape = build_flatten(rows, sections, length, arg)["模型"]
                    else:
                        pct, k = arg
                        shape = build_bend(rows, sections, length, pct, k)["模型"]
                    data = step_bytes(shape)
                    target = outdir / f"{name}.step"
                    target.write_bytes(data)
                    rec = {"part": part, "alg": alg, "model": name,
                           "file": str(target.relative_to(REPO)), "kb": len(data) // 1024,
                           "seconds": round(time.time() - t0, 2)}
                    records.append(rec)
                    with manifest_path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    log(f"    ✓ {name}  {rec['kb']} KB  {rec['seconds']}s")
                except Exception as exc:  # noqa: BLE001
                    failures.append({"part": part, "alg": alg, "model": name,
                                     "error": f"{type(exc).__name__}: {exc}",
                                     "trace": traceback.format_exc(limit=3)})
                    log(f"    ✗ {name}  {type(exc).__name__}: {exc}")

        if args.skip_shaping or args.only_belling:
            continue
        sh_dir = args.out / part / "_成型"
        sh_dir.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        try:
            cav, mand, tube_aligned, trsf, align = shaping_one(part)
            (sh_dir / "30_成型_外径型腔_4面.step").write_bytes(cav.step_bytes)
            (sh_dir / "31_成型_芯轴_3面.step").write_bytes(mand.step_bytes)
            fit_path = sh_dir / "32_配合_型腔+芯轴+原管件.step"
            write_compound([cav.shape, mand.shape, tube_aligned], fit_path)
            measured = verify_compound(fit_path, [
                cav.output_volume_mm3, mand.volume_mm3, _solid_volume(tube_aligned)])
            rec = {"part": part, "alg": "_成型", "model": "30_31_32_成型与配合",
                   "dir": str(sh_dir.relative_to(REPO)),
                   "cavity_faces": cav.output_faces, "cavity_volume_mm3": round(cav.output_volume_mm3, 1),
                   "mandrel_faces": mand.faces, "mandrel_volume_mm3": round(mand.volume_mm3, 1),
                   "fit_bodies": len(measured), "fit_volumes_mm3": [round(v, 1) for v in sorted(measured)],
                   "seconds": round(time.time() - t0, 2)}
            records.append(rec)
            with manifest_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            log(f"  ✓ 成型 3 件（型腔 {cav.output_faces} 面 / 芯轴 {mand.faces} 面 / 配合 {len(measured)} 实体）"
                f"  {rec['seconds']}s")
        except Exception as exc:  # noqa: BLE001
            failures.append({"part": part, "alg": "_成型", "error": f"{type(exc).__name__}: {exc}",
                             "trace": traceback.format_exc(limit=3)})
            log(f"  ✗ 成型  {type(exc).__name__}: {exc}")

    summary = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "parts": parts,
        "ok": len(records),
        "failed": len(failures),
        "seconds": round(time.time() - t_all, 1),
        "records": records,
        "failures": failures,
    }
    (args.out / "清单.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"\n完成：成功 {len(records)}，失败 {len(failures)}，用时 {summary['seconds']}s")
    log(f"清单：{args.out / '清单.json'}")
    return 0 if not failures else 1


def _solid_volume(solid) -> float:
    from core.rfm.mandrel.engine import volume
    return volume(solid)


if __name__ == "__main__":
    raise SystemExit(main())
