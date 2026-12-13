"""把多个实体写进同一个 STEP（compound），并回读核验实体数与体积。"""

from __future__ import annotations

from pathlib import Path

from OCP.BRep import BRep_Builder
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.TopAbs import TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Compound


def subshapes(shape, kind):
    explorer = TopExp_Explorer(shape, kind)
    while explorer.More():
        yield explorer.Current()
        explorer.Next()


def solid_volume(shape) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props, 1e-6, True, False)
    return props.Mass()


def write_compound(shapes, output: Path) -> Path:
    builder = BRep_Builder()
    compound = TopoDS_Compound()
    builder.MakeCompound(compound)
    for shape in shapes:
        builder.Add(compound, shape)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    writer = STEPControl_Writer()
    if (writer.Transfer(compound, STEPControl_AsIs) != IFSelect_RetDone
            or writer.Write(str(output)) != IFSelect_RetDone):
        raise RuntimeError(f"STEP 写出失败: {output.name}")
    return output


def verify_compound(output: Path, expected: list[float]) -> list[float]:
    """回读输出 STEP：实体数、体积、有效性都要对得上。"""
    output = Path(output)
    reader = STEPControl_Reader()
    if reader.ReadFile(str(output)) != IFSelect_RetDone or not reader.TransferRoots():
        raise RuntimeError(f"回读失败: {output.name}")
    solids = [TopoDS.Solid_s(s) for s in subshapes(reader.OneShape(), TopAbs_SOLID)]
    if len(solids) != len(expected):
        raise RuntimeError(f"{output.name} 回读到 {len(solids)} 个实体，期望 {len(expected)} 个")
    measured = sorted(solid_volume(s) for s in solids)
    for got, want in zip(measured, sorted(expected)):
        if abs(got - want) > max(0.05, abs(want) * 1e-3):
            raise RuntimeError(f"{output.name} 体积不符：{got:.2f} vs {want:.2f} mm³")
    if not all(BRepCheck_Analyzer(s).IsValid() for s in solids):
        raise RuntimeError(f"{output.name} 含无效实体")
    return measured
