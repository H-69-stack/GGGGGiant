<template>
  <div class="envelope-viewer">
    <div class="toolbar">
      <div class="tb-group">
        <span class="tb-label">视角</span>
        <el-button size="small" data-press-only="true" @click="setCamera('iso')">3D 等轴测</el-button>
        <el-button size="small" data-press-only="true" @click="setCamera('xoy')">xOy 正视</el-button>
        <el-button size="small" data-press-only="true" @click="setCamera('xoz')">xOz 俯视</el-button>
        <el-button size="small" data-press-only="true" @click="setCamera('yoz')">yOz 端视</el-button>
      </div>
      <div class="tb-group">
        <el-checkbox v-if="hasPartingLines" v-model="splitWalls" size="small">分色外壁</el-checkbox>
        <el-checkbox v-if="hasPartingLines" v-model="showLines" size="small">高亮分型线</el-checkbox>
        <el-checkbox v-model="showWire" size="small">线框叠加</el-checkbox>
        <el-checkbox v-model="showAxes" size="small">O-XYZ &amp; xOy 面</el-checkbox>
      </div>
    </div>

    <div class="gl-box" :style="{ height: height + 'px' }">
      <div ref="hostRef" class="gl-host" />
      <div class="gl-hint">
        <span>左键旋转 · 右键平移 · 滚轮缩放</span>
        <span v-if="previewData?.faces"> · 共 {{ previewData.faces }} 面</span>
        <span v-if="hasPartingLines"> · {{ previewData.lines.length }} 条分型线</span>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, ref, watch, onMounted, onBeforeUnmount } from 'vue'
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'

const props = defineProps({
  previewData: { type: Object, default: null },
  height: { type: [Number, String], default: 440 },
})

const hostRef = ref(null)
const isMandrel = computed(() => props.previewData?.kind === 'mandrel')
const hasPartingLines = computed(() => (
  !isMandrel.value
  && props.previewData?.parting_topology !== 'three'
  && Array.isArray(props.previewData?.lines)
  && props.previewData.lines.length > 0
))
const splitWalls = ref(true)
const showLines = ref(true)
const showWire = ref(false)
const showAxes = ref(true)

let scene = null
let camera = null
let renderer = null
let controls = null
let rootGroup = null
let resizeObserver = null
let animId = 0
let needRender = true
let disposed = false

let partMeshes = []
let wireMeshes = []
let linesGroup = null
let axesGroup = null

const PART_COLORS = {
  wall_a: 0x3b82f6,
  wall_b: 0x14b8a6,
  caps: 0xcbd5e1,
  shell: 0x60a5fa,
  mandrel_wall: 0xe79b35,
  mandrel_caps: 0xf5c97a,
}
const LINE_COLORS = [0xdc2626, 0xf59e0b, 0x7c3aed]

function requestRender() {
  needRender = true
}

function disposeGroup(grp) {
  if (!grp) return
  while (grp.children.length) {
    const ch = grp.children.pop()
    if (ch.traverse) {
      ch.traverse((obj) => {
        if (obj.geometry) obj.geometry.dispose()
        if (obj.material) {
          if (Array.isArray(obj.material)) obj.material.forEach((m) => m.dispose())
          else obj.material.dispose()
        }
      })
    }
    grp.remove(ch)
  }
}

function dedupPoints(coords, minDist = 1e-4) {
  const out = []
  for (let i = 0; i + 2 < coords.length; i += 3) {
    const v = new THREE.Vector3(coords[i], coords[i + 1], coords[i + 2])
    if (!out.length || out[out.length - 1].distanceTo(v) > minDist) {
      out.push(v)
    }
  }
  return out
}

function initScene() {
  if (renderer || !hostRef.value || disposed) return
  const w = Math.max(240, hostRef.value.clientWidth || 640)
  const h = Math.max(240, hostRef.value.clientHeight || Number(props.height) || 440)

  scene = new THREE.Scene()
  scene.background = new THREE.Color(0xf8fafc)

  camera = new THREE.PerspectiveCamera(36, w / h, 0.5, 8000)
  camera.up.set(0, 1, 0)

  renderer = new THREE.WebGLRenderer({ antialias: true })
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
  renderer.setSize(w, h)
  hostRef.value.innerHTML = ''
  hostRef.value.appendChild(renderer.domElement)

  controls = new OrbitControls(camera, renderer.domElement)
  controls.enableDamping = true
  controls.dampingFactor = 0.08
  controls.addEventListener('change', requestRender)

  scene.add(new THREE.HemisphereLight(0xffffff, 0xcbd5e1, 0.9))
  const d1 = new THREE.DirectionalLight(0xffffff, 0.9)
  d1.position.set(300, 450, 550)
  scene.add(d1)
  const d2 = new THREE.DirectionalLight(0xe0f2fe, 0.5)
  d2.position.set(-350, -250, -400)
  scene.add(d2)

  rootGroup = new THREE.Group()
  scene.add(rootGroup)

  resizeObserver = new ResizeObserver(() => {
    if (!hostRef.value || !renderer || disposed) return
    const nw = Math.max(100, hostRef.value.clientWidth)
    const nh = Math.max(100, hostRef.value.clientHeight)
    camera.aspect = nw / nh
    camera.updateProjectionMatrix()
    renderer.setSize(nw, nh)
    requestRender()
  })
  resizeObserver.observe(hostRef.value)

  const tick = () => {
    if (disposed) return
    animId = requestAnimationFrame(tick)
    const moved = controls.update()
    if (moved || needRender) {
      renderer.render(scene, camera)
      needRender = false
    }
  }
  tick()
}

function rebuildGeometry() {
  if (!rootGroup) return
  disposeGroup(rootGroup)
  partMeshes = []
  wireMeshes = []
  linesGroup = new THREE.Group()
  axesGroup = new THREE.Group()

  const data = props.previewData
  if (!data || !Array.isArray(data.parts) || !data.parts.length) {
    requestRender()
    return
  }

  for (const part of data.parts) {
    const geom = new THREE.BufferGeometry()
    geom.setAttribute('position', new THREE.Float32BufferAttribute(part.v || [], 3))
    if (Array.isArray(part.t) && part.t.length) {
      geom.setIndex(part.t)
    }
    geom.computeVertexNormals()

    const kind = part.kind || 'shell'
    const mat = new THREE.MeshStandardMaterial({
      color: PART_COLORS[kind] || 0x60a5fa,
      roughness: 0.42,
      metalness: 0.1,
      side: THREE.DoubleSide,
    })
    const mesh = new THREE.Mesh(geom, mat)
    mesh.userData.kind = kind
    partMeshes.push(mesh)
    rootGroup.add(mesh)

    const wire = new THREE.Mesh(
      geom,
      new THREE.MeshBasicMaterial({ color: 0x0f172a, wireframe: true, transparent: true, opacity: 0.18 })
    )
    wireMeshes.push(wire)
    rootGroup.add(wire)
  }

  const bbox = Array.isArray(data.bbox) && data.bbox.length === 6 ? data.bbox : [0, -20, -20, 400, 20, 20]
  const span = Math.max(bbox[3] - bbox[0], bbox[4] - bbox[1], bbox[5] - bbox[2], 80)
  const lineRadius = Math.max(0.45, span * 0.0018)

  ;(data.lines || []).forEach((coords, idx) => {
    const vecs = dedupPoints(coords || [])
    if (vecs.length < 2) return
    const col = LINE_COLORS[idx % LINE_COLORS.length]
    const curve = new THREE.CatmullRomCurve3(vecs)
    const segs = Math.min(360, Math.max(48, vecs.length * 2))
    const tube = new THREE.Mesh(
      new THREE.TubeGeometry(curve, segs, lineRadius, 8, false),
      new THREE.MeshBasicMaterial({ color: col })
    )
    linesGroup.add(tube)
  })
  rootGroup.add(linesGroup)

  // 原点 O + XYZ 轴 + xOy 基准面
  const axisLen = Math.max(45, span * 0.14)
  axesGroup.add(
    new THREE.Mesh(
      new THREE.SphereGeometry(Math.max(2, span * 0.006), 14, 14),
      new THREE.MeshBasicMaterial({ color: 0x0f172a })
    )
  )
  axesGroup.add(new THREE.ArrowHelper(new THREE.Vector3(1, 0, 0), new THREE.Vector3(0, 0, 0), axisLen, 0xdc2626, 8, 4))
  axesGroup.add(new THREE.ArrowHelper(new THREE.Vector3(0, 1, 0), new THREE.Vector3(0, 0, 0), axisLen * 0.75, 0x059669, 7, 3.5))
  axesGroup.add(new THREE.ArrowHelper(new THREE.Vector3(0, 0, 1), new THREE.Vector3(0, 0, 0), axisLen * 0.65, 0x2563eb, 7, 3.5))

  const cx = 0.5 * (bbox[0] + bbox[3])
  const cy = 0.5 * (bbox[1] + bbox[4])
  const pw = (bbox[3] - bbox[0]) + Math.max(30, span * 0.1)
  const ph = Math.max(60, (bbox[4] - bbox[1]) + Math.max(30, (bbox[4] - bbox[1]) * 0.4))
  const plane = new THREE.Mesh(
    new THREE.PlaneGeometry(pw, ph),
    new THREE.MeshBasicMaterial({ color: 0x3b82f6, transparent: true, opacity: 0.07, depthWrite: false, side: THREE.DoubleSide })
  )
  plane.position.set(cx, cy, 0)
  axesGroup.add(plane)
  rootGroup.add(axesGroup)

  applyLayerState()
  setCamera('iso')
}

function applyLayerState() {
  for (const m of partMeshes) {
    const kind = m.userData.kind
    const isMandrelPart = kind === 'mandrel_wall' || kind === 'mandrel_caps'
    const col = isMandrelPart
      ? PART_COLORS[kind]
      : (splitWalls.value ? (PART_COLORS[kind] || 0x60a5fa) : (kind === 'caps' ? 0xcbd5e1 : 0x3b82f6))
    m.material.color.setHex(col)
  }
  for (const w of wireMeshes) w.visible = showWire.value
  if (linesGroup) linesGroup.visible = showLines.value
  if (axesGroup) axesGroup.visible = showAxes.value
  requestRender()
}

function setCamera(preset) {
  if (!camera || !controls || !props.previewData?.bbox) return
  const bbox = props.previewData.bbox
  const cx = 0.5 * (bbox[0] + bbox[3])
  const cy = 0.5 * (bbox[1] + bbox[4])
  const cz = 0.5 * (bbox[2] + bbox[5])
  const span = Math.max(bbox[3] - bbox[0], bbox[4] - bbox[1], bbox[5] - bbox[2], 60)
  const dist = span * 1.15
  const pos = new THREE.Vector3(cx + dist * 0.25, cy + dist * 0.42, cz + dist * 0.9)
  if (preset === 'xoy') pos.set(cx, cy, cz + dist * 1.05)
  else if (preset === 'xoz') pos.set(cx, cy + dist * 1.05, cz + dist * 0.02)
  else if (preset === 'yoz') pos.set(bbox[3] + dist * 0.85, cy, cz)

  camera.up.set(0, 1, 0)
  camera.position.copy(pos)
  controls.target.set(cx, cy, cz)
  controls.update()
  requestRender()
}

watch(() => props.previewData, rebuildGeometry, { deep: false })
watch([splitWalls, showLines, showWire, showAxes], applyLayerState)

onMounted(() => {
  initScene()
  rebuildGeometry()
})

onBeforeUnmount(() => {
  disposed = true
  if (animId) cancelAnimationFrame(animId)
  if (resizeObserver) resizeObserver.disconnect()
  if (controls) controls.dispose()
  if (rootGroup) disposeGroup(rootGroup)
  if (renderer) renderer.dispose()
})
</script>

<style scoped>
.envelope-viewer { display: flex; flex-direction: column; gap: 8px; }
.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 14px;
  padding: 8px 12px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
}
.tb-group { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.tb-label { font-size: 12px; color: #475569; font-weight: 600; }
.gl-box {
  position: relative;
  width: 100%;
  border: 1px solid #dbe4f0;
  border-radius: 8px;
  overflow: hidden;
  background: #f8fafc;
}
.gl-host { width: 100%; height: 100%; }
.gl-hint {
  position: absolute;
  left: 10px;
  bottom: 10px;
  padding: 3px 9px;
  border-radius: 5px;
  background: rgba(15, 23, 42, 0.72);
  color: #fff;
  font-size: 11px;
  pointer-events: none;
}
</style>
