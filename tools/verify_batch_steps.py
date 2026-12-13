"""对 entity_batch_out 下的 STEP 做结构核验：实体数、体积、包围盒。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from compound_io import solid_volume, subshapes  # noqa: E402

from OCP.BRepBndLib import BRepBndLib  # noqa: E402
from OCP.Bnd import Bnd_Box  # noqa: E402
from OCP.IFSelect import IFSelect_RetDone  # noqa: E402
from OCP.STEPControl import STEPControl_Reader  # noqa: E402
from OCP.TopAbs import TopAbs_SOLID  # noqa: E402


def measure(path: Path):
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone or not reader.TransferRoots():
        raise RuntimeError("回读失败")
    shape = reader.OneShape()
    solids = [s for s in subshapes(shape, TopAbs_SOLID)]
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    b = [round(v, 2) for v in box.Get()]
    return {
        "bodies": len(solids),
        "volume_mm3": round(sum(solid_volume(s) for s in solids), 1),
        "bbox": b,
        "size": [round(b[3] - b[0], 2), round(b[4] - b[1], 2), round(b[5] - b[2], 2)],
    }


def main() -> int:
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("entity_batch_out")
    rows = []
    for path in sorted(root.rglob("*.step")):
        rel = path.relative_to(root).as_posix()
        try:
            info = measure(path)
            info["file"] = rel
            info["kb"] = path.stat().st_size // 1024
            rows.append(info)
        except Exception as exc:  # noqa: BLE001
            rows.append({"file": rel, "error": f"{type(exc).__name__}: {exc}"})
    out = Path(".tmp/verify_steps.json")
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(rows)} 个文件 -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
