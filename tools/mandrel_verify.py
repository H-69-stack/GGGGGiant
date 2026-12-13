"""独立回读 芯轴合并/*.step，核对：实体数=2、体积、有效性、两实体是否零干涉。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "gnt管件" / "芯轴合并"


def subs(shape, kind):
    ex = TopExp_Explorer(shape, kind)
    while ex.More():
        yield ex.Current()
        ex.Next()


def vol(s):
    p = GProp_GProps()
    BRepGProp.VolumeProperties_s(s, p, 1e-6, True, False)
    return abs(p.Mass())


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    rows = []
    for f in sorted(SRC.glob("*_原管件+芯轴.step")):
        r = STEPControl_Reader()
        if r.ReadFile(str(f)) != IFSelect_RetDone or not r.TransferRoots():
            rows.append({"file": f.name, "error": "read failed"})
            continue
        solids = [TopoDS.Solid_s(s) for s in subs(r.OneShape(), TopAbs_SOLID)]
        vols = sorted(vol(s) for s in solids)
        valid = [BRepCheck_Analyzer(s).IsValid() for s in solids]
        overlap = None
        if len(solids) == 2:
            c = BRepAlgoAPI_Common(solids[0], solids[1])
            if c.IsDone():
                overlap = sum(vol(TopoDS.Solid_s(x)) for x in subs(c.Shape(), TopAbs_SOLID))
            else:
                overlap = "check-failed"
        rows.append({
            "file": f.name,
            "solids": len(solids),
            "vol_small": round(vols[0], 1) if vols else None,
            "vol_large": round(vols[-1], 1) if vols else None,
            "valid": all(valid) if valid else None,
            "overlap_mm3": round(overlap, 6) if isinstance(overlap, float) else overlap,
            "mb": round(f.stat().st_size / 1048576, 2),
        })
    for row in rows:
        print(json.dumps(row, ensure_ascii=False), flush=True)
    bad = [r for r in rows if r.get("solids") != 2 or not r.get("valid") or (isinstance(r.get("overlap_mm3"), float) and r["overlap_mm3"] > 0.005)]
    print(f"\n合计 {len(rows)} 个文件，异常 {len(bad)} 个", flush=True)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
