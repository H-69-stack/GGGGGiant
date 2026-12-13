"""由原始管件内壁生成芯轴，并与原管件合并导出为「两个实体」的 STEP。

用法::

    python tools/mandrel_combine.py                    # 默认处理 gnt管件/ 下的全部原件
    python tools/mandrel_combine.py --parts 24TK_1442-1
    python tools/mandrel_combine.py --engine <make_mandrel.py 路径>

几何来源：`gnt管件/<件>.stp`（原始管件，单实体空心管）。
芯轴 = 管件内壁 + 两个端盖封闭成的实体，与管壁零重叠。
输出：`gnt管件/芯轴合并/<件>_原管件+芯轴.step`，一个 STEP 里两个独立实体。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import sys

from OCP.BRep import BRep_Builder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepBndLib import BRepBndLib
from OCP.Bnd import Bnd_Box
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.TopAbs import TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Compound

REPO = Path(__file__).resolve().parent.parent
DEFAULT_SRC = REPO / "gnt管件"
DEFAULT_OUT = DEFAULT_SRC / "芯轴合并"
DEFAULT_ENGINE = REPO.parent.parent / "芯轴实体Demo" / "芯轴实体Demo" / "make_mandrel.py"


def subshapes(shape, kind):
    explorer = TopExp_Explorer(shape, kind)
    while explorer.More():
        yield explorer.Current()
        explorer.Next()


def load_engine(path: Path):
    """加载芯轴实体 Demo 的几何引擎（内腔识别 + 端盖封闭 + 核验）。"""
    if not path.is_file():
        raise SystemExit(f"未找到芯轴引擎：{path}")
    spec = importlib.util.spec_from_file_location("make_mandrel", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["make_mandrel"] = module
    spec.loader.exec_module(module)
    return module


def read_solid(engine, path: Path):
    """独立回读一个 STEP，确认是单个有效实体。"""
    solid = engine.read_solid(path.read_bytes())
    return solid


def volume(solid) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(solid, props, 1e-6, True, False)
    return props.Mass()


def bbox(shape):
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    return [round(v, 3) for v in box.Get()]


def build_mandrel(engine, tube_path: Path):
    """从原始管件 STEP 生成芯轴实体。"""
    tube = read_solid(engine, tube_path)
    mandrel, wall_faces, cap_types = engine.extract_bore(tube, lambda _: None)
    return tube, mandrel, {"inner_faces": wall_faces, "cap_types": cap_types}


def check_wall_overlap(tube, mandrel, mandrel_volume: float) -> float:
    common = BRepAlgoAPI_Common(tube, mandrel)
    if not common.IsDone():
        raise RuntimeError("CAD 内核未能完成芯轴与管壁的重叠检查")
    overlap = sum(abs(volume(TopoDS.Solid_s(part)))
                  for part in subshapes(common.Shape(), TopAbs_SOLID))
    if overlap > max(0.005, mandrel_volume * 1e-7):
        raise RuntimeError(f"芯轴侵入原管壁 {overlap:.4f} mm³")
    return overlap


def write_compound(shapes, output: Path) -> None:
    builder = BRep_Builder()
    compound = TopoDS_Compound()
    builder.MakeCompound(compound)
    for shape in shapes:
        builder.Add(compound, shape)
    output.parent.mkdir(parents=True, exist_ok=True)
    writer = STEPControl_Writer()
    if (writer.Transfer(compound, STEPControl_AsIs) != IFSelect_RetDone
            or writer.Write(str(output)) != IFSelect_RetDone):
        raise RuntimeError(f"STEP 写出失败: {output.name}")


def verify(output: Path, expected: list[float]) -> list[float]:
    """回读输出 STEP，核对实体数量、体积与有效性。"""
    reader = STEPControl_Reader()
    if reader.ReadFile(str(output)) != IFSelect_RetDone or not reader.TransferRoots():
        raise RuntimeError(f"回读失败: {output.name}")
    solids = [TopoDS.Solid_s(s) for s in subshapes(reader.OneShape(), TopAbs_SOLID)]
    if len(solids) != len(expected):
        raise RuntimeError(f"{output.name} 回读得到 {len(solids)} 个实体，期望 {len(expected)} 个")
    measured = sorted(volume(s) for s in solids)
    if len(measured) != 2:
        return measured
    for got, want in zip(measured, sorted(expected)):
        if abs(got - want) > max(0.01, abs(want) * 5e-4):
            raise RuntimeError(f"{output.name} 体积不符：{got:.2f} vs {want:.2f} mm³")
    if not all(BRepCheck_Analyzer(s).IsValid() for s in solids):
        raise RuntimeError(f"{output.name} 含无效实体")
    return measured


def solve_one(engine, tube_path: Path, output: Path) -> dict:
    tube, mandrel, info = build_mandrel(engine, tube_path)
    tube_volume, mandrel_volume = volume(tube), volume(mandrel)
    overlap = check_wall_overlap(tube, mandrel, mandrel_volume)
    write_compound([tube, mandrel], output)
    measured = verify(output, [tube_volume, mandrel_volume])
    return {
        "part": tube_path.stem,
        "output": str(output.relative_to(REPO)),
        "kb": int(max(1, output.stat().st_size // 1024)),
        "bodies": len(measured),
        "tube_volume_mm3": round(tube_volume, 1),
        "mandrel_volume_mm3": round(mandrel_volume, 1),
        "wall_overlap_mm3": round(overlap, 6),
        "inner_faces": info["inner_faces"],
        "cap_types": info["cap_types"],
        "bbox": bbox(tube),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="由原始管件内壁生成芯轴并合并为双实体 STEP")
    parser.add_argument("--src", type=Path, default=DEFAULT_SRC, help="原始管件目录")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="输出目录")
    parser.add_argument("--engine", type=Path, default=DEFAULT_ENGINE, help="make_mandrel.py 路径")
    parser.add_argument("--parts", nargs="*", help="只处理指定管件名（默认全部）")
    args = parser.parse_args()

    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    engine = load_engine(args.engine)
    tubes = sorted(args.src.glob("*.stp")) + sorted(args.src.glob("*.step"))
    if args.parts:
        wanted = set(args.parts)
        tubes = [t for t in tubes if t.stem in wanted]
    if not tubes:
        raise SystemExit(f"{args.src} 下没有找到管件 STEP")

    failures = 0
    for tube in tubes:
        output = args.out / f"{tube.stem}_原管件+芯轴.step"
        try:
            result = solve_one(engine, tube, output)
            print(json.dumps(result, ensure_ascii=False), flush=True)
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(json.dumps({"part": tube.stem, "error": str(exc)}, ensure_ascii=False), flush=True)

    print(f"\n完成 {len(tubes) - failures}/{len(tubes)}，输出目录：{args.out}", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
