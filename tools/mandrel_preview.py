"""为「原管件+芯轴」双实体 STEP 生成自包含三维预览网页。

用法::

    python tools/mandrel_preview.py                 # 处理 gnt管件/芯轴合并/ 下全部 STEP
    python tools/mandrel_preview.py --parts 24TK_1442-1

输出：`gnt管件/芯轴合并/预览/<件>.html`（含内嵌网格数据，可直接离线打开）。
管件以半透明显示，芯轴实体色显示，便于确认芯轴确实落在管内且不侵入管壁。
"""

from __future__ import annotations

import argparse
from array import array
from base64 import b64encode
import gzip
import json
from pathlib import Path
import shutil
import sys

from OCP.BRep import BRep_Tool
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS

REPO = Path(__file__).resolve().parent.parent
DEFAULT_SRC = REPO / "gnt管件" / "芯轴合并"
ASSET = REPO / "part_viewer_out_v2" / "viewer" / "assets" / "three_bundle.min.js"


def subshapes(shape, kind):
    explorer = TopExp_Explorer(shape, kind)
    while explorer.More():
        yield explorer.Current()
        explorer.Next()


def volume(solid) -> float:
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(solid, props, 1e-6, True, False)
    return props.Mass()


def mesh_solid(solid, deflection=0.12, angular=0.35):
    """把实体离散成三角网格，返回 (positions, indices)。法向交由前端计算。"""
    BRepMesh_IncrementalMesh(solid, deflection, False, angular, True)
    positions, indices = array("f"), array("I")
    base = 0
    for raw in subshapes(solid, TopAbs_FACE):
        face = TopoDS.Face_s(raw)
        location = TopLoc_Location()
        triangulation = BRep_Tool.Triangulation_s(face, location)
        if triangulation is None:
            continue
        transform = location.Transformation()
        reversed_face = face.Orientation() == TopAbs_REVERSED
        for i in range(1, triangulation.NbNodes() + 1):
            point = triangulation.Node(i).Transformed(transform)
            positions.extend(point.Coord())
        for i in range(1, triangulation.NbTriangles() + 1):
            a, b, c = triangulation.Triangle(i).Get()
            if reversed_face:
                b, c = c, b
            indices.extend((base + a - 1, base + b - 1, base + c - 1))
        base += triangulation.NbNodes()
    return positions, indices


def pack(solid) -> dict:
    positions, indices = mesh_solid(solid)
    if not indices:
        raise RuntimeError("实体无法生成预览网格")
    payload = positions.tobytes() + indices.tobytes()
    return {
        "mesh": b64encode(gzip.compress(payload, 5, mtime=0)).decode("ascii"),
        "verts": len(positions) // 3,
        "tris": len(indices) // 3,
    }


def read_two(path: Path):
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone or not reader.TransferRoots():
        raise RuntimeError(f"读取失败: {path.name}")
    solids = [TopoDS.Solid_s(s) for s in subshapes(reader.OneShape(), TopAbs_SOLID)]
    if len(solids) != 2:
        raise RuntimeError(f"{path.name} 含 {len(solids)} 个实体，期望 2 个")
    solids.sort(key=volume)
    return solids[0], solids[1], [volume(s) for s in solids]


TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<style>
  :root{font:14px/1.5 "Segoe UI","Microsoft YaHei",sans-serif;color:#203146;background:#edf1f5}
  *{box-sizing:border-box} body{margin:0}
  main{max-width:1500px;margin:auto;padding:20px;display:grid;gap:12px}
  header{display:flex;flex-wrap:wrap;align-items:baseline;gap:8px 20px}
  h1{font-size:22px;margin:0}
  .meta{color:#54667f;font-size:13px}
  .frame{background:#fff;border:1px solid #d6dfe9;border-radius:12px;overflow:hidden}
  .toolbar{padding:10px 14px;display:flex;gap:9px;align-items:center;flex-wrap:wrap}
  button{cursor:pointer;font:inherit;color:#2a4366;border:1px solid #cfd9e7;background:#fff;border-radius:6px;padding:6px 10px}
  button:hover{background:#edf4fb}
  label{display:inline-flex;align-items:center;gap:5px;cursor:pointer}
  .swatch{width:12px;height:4px;border-radius:2px;display:inline-block}
  .stage{position:relative;height:max(420px,calc(100vh - 210px));background:radial-gradient(ellipse at center,#fafcfe,#e3eaf1)}
  #canvas{width:100%;height:100%;display:block;touch-action:none;cursor:grab}
  #canvas:active{cursor:grabbing}
  .footer{padding:9px 14px;font-size:12px;color:#50647b;display:flex;justify-content:space-between;gap:12px}
</style>
</head>
<body>
<main>
<header>
  <h1>__TITLE__</h1>
  <span class="meta">__META__</span>
</header>
<section class="frame">
  <div class="toolbar">
    <button type="button" id="fit">适应窗口</button>
    <button type="button" id="iso">等轴测</button>
    <button type="button" id="axial">沿轴看</button>
    <label><input type="checkbox" id="hideTube">隐藏管件（只看芯轴）</label>
    <label><input type="checkbox" id="clip" checked>半剖（沿轴向切开）</label>
    <span style="margin-left:auto" class="meta">
      <span class="swatch" style="background:#8fb6d6"></span> 原管件（半透明）
      <span class="swatch" style="background:#d97706;margin-left:10px"></span> 芯轴
    </span>
  </div>
  <div class="stage"><canvas id="canvas"></canvas></div>
  <div class="footer"><span id="status">正在加载…</span><span>左键旋转 · 右键平移 · 滚轮缩放</span></div>
</section>
</main>
<script src="__ASSET__"></script>
<script id="part-data" type="application/json">__DATA__</script>
<script>
(async () => {
  "use strict";
  const data = JSON.parse(document.getElementById("part-data").textContent);
  const canvas = document.getElementById("canvas");
  const status = document.getElementById("status");

  // 浏览器原生 gzip 解压（Chromium 80+ / Firefox 113+ / Safari 16.4+）
  async function gunzip(raw) {
    const stream = new Blob([raw]).stream().pipeThrough(new DecompressionStream("gzip"));
    return new Uint8Array(await new Response(stream).arrayBuffer());
  }

  async function unpack(spec) {
    const raw = Uint8Array.from(atob(spec.mesh), c => c.charCodeAt(0));
    const bytes = await gunzip(raw);
    const nV = spec.verts * 3, nI = spec.tris * 3;
    const pos = new Float32Array(bytes.buffer.slice(0, nV * 4));
    const idx = new Uint32Array(bytes.buffer.slice(nV * 4, nV * 4 + nI * 4));
    return { pos, idx };
  }

  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.localClippingEnabled = true;
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0xf4f8fb);
  const camera = new THREE.PerspectiveCamera(38, 1, 1, 5000);

  const group = new THREE.Group();
  scene.add(group);

  const tubeMat = new THREE.MeshStandardMaterial({
    color: 0x8fb6d6, transparent: true, opacity: 0.22, metalness: 0.1,
    roughness: 0.55, side: THREE.DoubleSide, depthWrite: false,
    polygonOffset: true, polygonOffsetFactor: 2, polygonOffsetUnits: 2
  });
  const mandrelMat = new THREE.MeshStandardMaterial({
    color: 0xd97706, metalness: 0.25, roughness: 0.42, side: THREE.DoubleSide
  });

  scene.add(new THREE.HemisphereLight(0xffffff, 0x9fb4c7, 1.05));
  const key = new THREE.DirectionalLight(0xffffff, 1.25); key.position.set(1, 1.4, 0.9); scene.add(key);
  const fill = new THREE.DirectionalLight(0xffffff, 0.55); fill.position.set(-1, -0.6, -0.8); scene.add(fill);

  async function build(spec, material, name) {
    const g = new THREE.BufferGeometry();
    const { pos, idx } = await unpack(spec);
    g.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    g.setIndex(new THREE.BufferAttribute(idx, 1));
    g.computeVertexNormals();
    g.computeBoundingBox();
    const mesh = new THREE.Mesh(g, material);
    mesh.name = name;
    return mesh;
  }

  const tube = await build(data.tube, tubeMat, "tube");
  const mandrel = await build(data.mandrel, mandrelMat, "mandrel");
  group.add(tube, mandrel);

  // 管件的棱线/端面轮廓，半剖时能看出这是一层薄壁包在芯轴外面
  const edgeMat = new THREE.LineBasicMaterial({ color: 0x1e3a5f, transparent: true, opacity: 0.55 });
  const edges = new THREE.LineSegments(new THREE.EdgesGeometry(tube.geometry, 22), edgeMat);
  group.add(edges);

  const box = new THREE.Box3().setFromObject(group);
  const center = box.getCenter(new THREE.Vector3());
  const size = box.getSize(new THREE.Vector3());
  const radius = Math.max(size.x, size.y, size.z) * 0.5 || 1;

  // 把模型居中，便于旋转观察
  group.position.sub(center);

  // 半剖裁剪面：法向随相机旋转，永远切掉朝向观察者的那一半，
  // 于是任何视角下都能直接看到管壁与内部芯轴。
  const clipPlane = new THREE.Plane(new THREE.Vector3(0, 0, 1), 0);
  const viewDir = new THREE.Vector3();

  function syncClip() {
    viewDir.copy(target).sub(camera.position).normalize();
    clipPlane.normal.copy(viewDir);
    clipPlane.constant = 0;
  }

  function setClip(on) {
    const planes = on ? [clipPlane] : [];
    // 只剖管件：剖掉靠观察者的那半边管壁，芯轴保持完整，才看得见"芯轴在管内"
    tubeMat.clippingPlanes = planes;
    edgeMat.clippingPlanes = planes;
    mandrelMat.clippingPlanes = [];
    tubeMat.opacity = on ? 0.40 : 0.22;    tubeMat.needsUpdate = true;
    edgeMat.needsUpdate = true;
  }
  setClip(true);

  let yaw = -0.6, pitch = 0.42, dist = radius * 3.1;
  let target = new THREE.Vector3(0, 0, 0);

  function apply() {
    const cp = Math.cos(pitch), sp = Math.sin(pitch), cy = Math.cos(yaw), sy = Math.sin(yaw);
    camera.position.set(
      target.x + dist * cp * sy,
      target.y + dist * sp,
      target.z + dist * cp * cy
    );
    camera.lookAt(target);
    syncClip();
  }
  function fit() {
    const persp = 2 * Math.tan((camera.fov * Math.PI / 180) / 2);
    dist = (radius * 2) / persp * 1.15;
    apply();
  }

  function resize() {
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (!w || !h) return;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    apply();
  }
  new ResizeObserver(resize).observe(canvas);

  let drag = null;
  canvas.addEventListener("pointerdown", e => {
    drag = { x: e.clientX, y: e.clientY, button: e.button, shift: e.shiftKey };
    canvas.setPointerCapture(e.pointerId);
  });
  canvas.addEventListener("pointermove", e => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (drag.button === 0 && !drag.shift) {
      yaw -= dx * 0.008; pitch += dy * 0.008;
      pitch = Math.max(-1.45, Math.min(1.45, pitch));
    } else {
      const right = new THREE.Vector3(); const up = new THREE.Vector3();
      camera.getWorldDirection(right);
      right.cross(camera.up).normalize().multiplyScalar(-dx * dist * 0.0016);
      up.copy(camera.up).normalize().multiplyScalar(dy * dist * 0.0016);
      target.add(right).add(up);
    }
    drag.x = e.clientX; drag.y = e.clientY;
    apply();
  });
  canvas.addEventListener("pointerup", e => { drag = null; try { canvas.releasePointerCapture(e.pointerId); } catch (_) {} });
  canvas.addEventListener("contextmenu", e => e.preventDefault());
  canvas.addEventListener("wheel", e => {
    e.preventDefault();
    dist *= Math.exp(e.deltaY * 0.0012);
    dist = Math.max(radius * 0.35, Math.min(radius * 40, dist));
    apply();
  }, { passive: false });

  document.getElementById("fit").onclick = fit;
  document.getElementById("iso").onclick = () => { yaw = -0.62; pitch = 0.42; fit(); };
  document.getElementById("axial").onclick = () => {
    // 视线沿最长轴方向
    const axis = size.x >= size.y && size.x >= size.z ? "x" : (size.y >= size.z ? "y" : "z");
    if (axis === "x") { yaw = Math.PI / 2; pitch = 0; }
    else if (axis === "y") { yaw = 0; pitch = 1.4; }
    else { yaw = 0; pitch = 0; }
    fit();
  };
  document.getElementById("hideTube").onchange = e => { tube.visible = !e.target.checked; };
  document.getElementById("clip").onchange = e => setClip(e.target.checked);

  resize();
  fit();

  let frames = 0;
  (function loop() {
    requestAnimationFrame(loop);
    renderer.render(scene, camera);
    if (frames++ === 2) {
      status.textContent = `管件 ${data.tube.tris.toLocaleString()} 面片 · 芯轴 ${data.mandrel.tris.toLocaleString()} 面片`;
    }
  })();
})();
</script>
</body>
</html>
"""


def write_page(part: str, payload: dict, output: Path, asset_ref: str, meta: str) -> None:
    html = (TEMPLATE
            .replace("__TITLE__", f"{part} — 原管件 + 芯轴")
            .replace("__META__", meta)
            .replace("__ASSET__", asset_ref)
            .replace("__DATA__", json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(html, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="为原管件+芯轴双实体 STEP 生成三维预览")
    parser.add_argument("--src", type=Path, default=DEFAULT_SRC)
    parser.add_argument("--parts", nargs="*")
    args = parser.parse_args()

    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    files = sorted(args.src.glob("*.step"))
    if args.parts:
        wanted = set(args.parts)
        files = [f for f in files if f.stem.startswith(tuple(wanted))]
    if not files:
        raise SystemExit(f"{args.src} 下没有找到合并 STEP")

    out_dir = args.src / "预览"
    out_dir.mkdir(parents=True, exist_ok=True)
    asset_dir = out_dir / "assets"
    asset_dir.mkdir(exist_ok=True)
    asset_ref = "assets/three_bundle.min.js"
    if ASSET.is_file():
        shutil.copy2(ASSET, asset_dir / "three_bundle.min.js")
    else:
        print(f"警告：未找到 three 资源 {ASSET}", flush=True)

    failures = 0
    for path in files:
        part = path.stem.replace("_原管件+芯轴", "")
        try:
            tube, mandrel, vols = read_two(path)
            payload = {"tube": pack(tube), "mandrel": pack(mandrel)}
            meta = (f"管件体积 {vols[0]:,.0f} mm³ · 芯轴体积 {vols[1]:,.0f} mm³")
            write_page(part, payload, out_dir / f"{part}.html", asset_ref, meta)
            size_kb = (out_dir / f"{part}.html").stat().st_size // 1024
            print(json.dumps({"part": part, "preview": str((out_dir / f"{part}.html").relative_to(REPO)), "kb": size_kb},
                             ensure_ascii=False), flush=True)
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(json.dumps({"part": part, "error": str(exc)}, ensure_ascii=False), flush=True)

    print(f"\n完成 {len(files) - failures}/{len(files)}，预览目录：{out_dir}", flush=True)

    # 索引页
    cards = []
    for path in files:
        part = path.stem.replace("_原管件+芯轴", "")
        if (out_dir / f"{part}.html").is_file():
            cards.append(
                f'<a class="card" href="{part}.html"><span class="name">{part}</span>'
                f'<span class="hint">原管件 + 芯轴（双实体）</span></a>'
            )
    index = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>原管件 + 芯轴 · 双实体 STEP 预览</title>
<style>
 body{{font:14px/1.6 "Segoe UI","Microsoft YaHei",sans-serif;background:#edf1f5;color:#203146;margin:0}}
 main{{max-width:960px;margin:auto;padding:26px;display:grid;gap:14px}}
 h1{{font-size:22px;margin:0}} p{{margin:0;color:#54667f;font-size:13px}}
 .grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:12px}}
 .card{{background:#fff;border:1px solid #d6dfe9;border-radius:11px;padding:15px 16px;text-decoration:none;
        color:inherit;display:grid;gap:3px;transition:.15s}}
 .card:hover{{border-color:#9db8d4;box-shadow:0 3px 12px #c9d7e6}}
 .name{{font-size:16px;font-weight:600;color:#1d4670}} .hint{{font-size:12px;color:#7d8ea1}}
</style></head>
<body><main>
 <h1>原管件 + 芯轴 · 双实体 STEP 预览</h1>
 <p>每页显示同一 STEP 内的两个实体：蓝色半透明为原管件，橙色为按内壁生成的芯轴。可勾选「半剖」查看壁厚与配合。</p>
 <div class="grid">{''.join(cards)}</div>
</main></body></html>"""
    (out_dir / "index.html").write_text(index, encoding="utf-8")
    print(f"索引页：{out_dir / 'index.html'}", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
