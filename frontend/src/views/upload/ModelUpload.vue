<template>
  <div class="model-upload-app">
    <!-- ═══════════ LEFT SIDEBAR ═══════════ -->
    <aside class="sidebar">
      <!-- Header -->
      <div class="sidebar-header">
        <h1>管件模型分析</h1>
        <div class="subtitle">STL/STP 文件中心线与壁厚分析</div>
      </div>

      <!-- Upload section -->
      <div class="group">
        <!-- Load mode selector -->
        <el-radio-group v-model="loadMode" size="small" class="load-mode-group">
          <el-radio-button value="upload">上传文件</el-radio-button>
          <el-radio-button value="db">数据库加载</el-radio-button>
        </el-radio-group>

        <template v-if="loadMode === 'upload'">
          <!-- Algorithm selection -->
          <div class="algo-select">
            <el-radio-group v-model="algorithm" size="small">
              <el-radio-button value="A">A算法</el-radio-button>
              <el-radio-button value="B">B算法</el-radio-button>
            </el-radio-group>
          </div>

          <!-- Upload box -->
          <div
            class="upload-box"
            :class="{ dragover: isDragOver }"
            @click="fileInputRef?.click()"
            @dragover.prevent="isDragOver = true"
            @dragleave="isDragOver = false"
            @drop.prevent="handleDrop"
          >
            <div class="upload-icon">&#128193;</div>
            <div class="upload-label" v-if="!selectedFile">拖拽 STL/STP 文件到这里</div>
            <div class="upload-label" v-else>{{ selectedFile.name }}</div>
            <div class="upload-hint" v-if="!selectedFile">.stl / .stp / .step</div>
            <div class="upload-hint" v-else>{{ (selectedFile.size / 1024 / 1024).toFixed(2) }} MB</div>
            <input ref="fileInputRef" type="file" accept=".stl,.STL,.stp,.step,.STEP" @change="handleFileSelect" style="display:none">
          </div>

          <!-- Analysis settings -->
          <div class="row-2">
            <label class="label-group">
              网格细分
              <input type="number" v-model.number="subdivisionLevel" min="0" max="3" step="1">
            </label>
            <label class="label-group">
              采样间隔(mm)
              <input type="number" v-model.number="sampleInterval" min="0.5" max="5" step="0.5">
            </label>
          </div>

          <button class="analyze-btn" :disabled="!selectedFile || analyzing" @click="handleAnalyze">
            {{ analyzing ? '分析中...' : '开始分析' }}
          </button>
        </template>

        <template v-if="loadMode === 'db'">
          <div class="db-toolbar">
            <input v-model="dbSearch" placeholder="搜索文件名 / 显示名称" class="db-search-input" @input="loadTubes">
            <select v-model="dbSortKey" class="db-sort-select" @change="loadTubes">
              <option value="created_desc">最新优先</option>
              <option value="created_asc">最早优先</option>
              <option value="name_asc">名称 A→Z</option>
              <option value="name_desc">名称 Z→A</option>
              <option value="length_desc">中心线长度 ↓</option>
              <option value="length_asc">中心线长度 ↑</option>
            </select>
          </div>
          <div class="db-list" v-if="sortedTubes.length">
            <div
              v-for="tube in sortedTubes"
              :key="tube.ID"
              class="db-row"
              :class="{ loading: loadingDbId === tube.ID }"
              :title="`${tube.文件名} · 算法 ${tube.算法 || '-'}`"
              @click="handleLoadTube(tube)"
            >
              <div class="db-row-main">
                <span class="db-row-name">{{ tube.显示名称 || tube.文件名 }}</span>
                <span class="db-row-meta">
                  <span>L {{ Number(tube['中心线长度(mm)'] || 0).toFixed(1) }} mm</span>
                  <span>{{ tube.截面数 || 0 }} 截面</span>
                  <span v-if="tube.算法">算法 {{ tube.算法 }}</span>
                  <span v-if="tube['文件类型']">{{ String(tube['文件类型']).toUpperCase() }}</span>
                </span>
                <span class="db-row-time">{{ tube.创建时间 || '' }}</span>
              </div>
              <div class="db-row-actions" @click.stop>
                <button class="db-row-btn" title="重命名" @click="handleRenameTube(tube)">✎</button>
                <button class="db-row-btn danger" title="删除" @click="handleDeleteTube(tube)">✕</button>
              </div>
            </div>
          </div>
          <el-empty v-else description="暂无历史记录" :image-size="48" />
        </template>

        <!-- Post-analysis actions: live right under 开始分析 -->
        <div class="bottom-actions" v-if="infoReady">
          <button class="action-btn" @click="handleSaveToDb">保存到数据库</button>
        </div>
      </div>

      <!-- Visibility toggles -->
      <div class="group" v-if="infoReady">
        <label class="toggle"><span>原始网格</span><input type="checkbox" v-model="showMesh" @change="updateVisibility"></label>
        <label class="toggle"><span>中心线</span><input type="checkbox" v-model="showCenterline" @change="updateVisibility"></label>
        <label class="toggle"><span>截面轮廓 (25mm)</span><input type="checkbox" v-model="showSections" @change="updateVisibility"></label>
      </div>

      <!-- Display controls -->
      <div class="group" v-if="infoReady">
        <label class="label-group">
          网格透明度
          <input type="range" v-model.number="meshOpacity" min="0.05" max="1" step="0.05" @input="updateVisibility">
        </label>
      </div>

      <!-- Legend -->
      <div class="legend" v-if="infoReady">
        <span><i class="swatch" style="background:#1478ff"></i>中心线</span>
        <span><i class="swatch" style="background:#ff2222"></i>截面外壁曲线</span>
      </div>

      <!-- Metrics -->
      <div class="metrics" v-if="infoReady">
        <div class="stats-card">
          <h3>中心线</h3>
          <div class="metric-row"><span class="metric-label">长度</span><span class="metric-value">{{ centerlineLength.toFixed(1) }} mm</span></div>
          <div class="metric-row"><span class="metric-label">截面数</span><span class="metric-value">{{ sectionsFull.length }}</span></div>
        </div>
        <div class="stats-card">
          <h3>截面周长</h3>
          <div class="metric-row"><span class="metric-label">平均值</span><span class="metric-value">{{ perimAvg }} mm</span></div>
          <div class="metric-row"><span class="metric-label">最小值</span><span class="metric-value">{{ perimMin }} mm</span></div>
          <div class="metric-row"><span class="metric-label">最大值</span><span class="metric-value">{{ perimMax }} mm</span></div>
        </div>
        <div class="stats-card" v-if="thicknessStats">
          <h3>壁厚</h3>
          <div class="metric-row"><span class="metric-label">中位数</span><span class="metric-value">{{ thicknessStats.median_mm?.toFixed(1) }} mm</span></div>
          <div class="metric-row"><span class="metric-label">平均值</span><span class="metric-value">{{ thicknessStats.mean_mm?.toFixed(1) }} mm</span></div>
          <div class="metric-row"><span class="metric-label">最小 / 最大</span><span class="metric-value">{{ thicknessStats.min_mm?.toFixed(1) }} / {{ thicknessStats.max_mm?.toFixed(1) }} mm</span></div>
          <div class="metric-row"><span class="metric-label">采样数</span><span class="metric-value">{{ thicknessStats.count }}</span></div>
        </div>
      </div>

      <!-- Section data table -->
      <div class="table-section" v-if="infoReady && sectionsFull.length">
        <div class="table-title">截面数据</div>
        <table class="data-table">
          <thead>
            <tr><th>#</th><th>周长(mm)</th><th>累计长度(mm)</th><th>壁厚(mm)</th></tr>
          </thead>
          <tbody>
            <tr
              v-for="(sec, i) in sectionsFull.slice(0, 50)"
              :key="i"
              :class="{ hovered: hoveredSectionIdx === i }"
              @mouseenter="onSectionHover(i)"
              @mouseleave="onSectionHover(-1)"
              @click="onSectionClick(i)"
            >
              <td>{{ i }}</td>
              <td>{{ sec.perimeter?.toFixed(1) ?? '-' }}</td>
              <td>{{ sec.cumulative_length?.toFixed(1) ?? '-' }}</td>
              <td>{{ sec.wall_thickness?.toFixed(1) ?? '-' }}</td>
            </tr>
          </tbody>
        </table>
        <div class="table-hint" v-if="sectionsFull.length > 50">仅显示前50行</div>
      </div>
    </aside>

    <!-- ═══════════ MAIN AREA ═══════════ -->
    <main class="main-area">
      <!-- 3D Viewport -->
      <div class="viewport" ref="viewportRef">
        <!-- Loading overlay -->
        <div class="loading-overlay" v-if="analyzing">
          <div class="spinner"></div>
          <div class="progress-container">
            <div class="progress-message">{{ progressMsg || '准备中...' }}</div>
            <div class="progress-bar-bg">
              <div class="progress-bar-fill" :style="{ width: progressPct + '%' }"></div>
            </div>
          </div>
        </div>

        <!-- Status text -->
        <div class="status-text">{{ statusText }}</div>

        <!-- Cross-section panel -->
        <div class="cross-section-panel" v-if="csPanelVisible">
          <div class="cs-header">
            <span class="cs-title">截面详情 #{{ csIdx }}</span>
            <button class="cs-close" @click="csPanelVisible = false">&times;</button>
          </div>
          <canvas ref="csCanvasRef" class="cs-canvas" width="300" height="260"></canvas>
          <div class="cs-info">{{ csInfoText }}</div>
        </div>
      </div>

      <!-- Chart area -->
      <div class="chart-area" v-if="infoReady && sectionsFull.length">
        <div class="chart-box">
          <div class="chart-title">截面周长 (mm)</div>
          <canvas ref="perimeterChartRef"></canvas>
        </div>
        <div class="chart-box">
          <div class="chart-title">壁厚 (mm)</div>
          <canvas ref="thicknessChartRef"></canvas>
        </div>
      </div>
      <div class="chart-area chart-area-empty" v-else>
        <div class="chart-box">
          <div class="chart-title">截面周长 (mm)</div>
          <div class="chart-empty-text">请上传模型文件并开始分析</div>
        </div>
        <div class="chart-box">
          <div class="chart-title">壁厚 (mm)</div>
          <div class="chart-empty-text">请上传模型文件并开始分析</div>
        </div>
      </div>
    </main>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onUnmounted, watch, nextTick } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ppApi } from '../../api/pp'
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { STLLoader } from 'three/examples/jsm/loaders/STLLoader.js'
import { Chart, registerables } from 'chart.js'
Chart.register(...registerables)

// ── State ──
const loadMode = ref('upload')
const algorithm = ref('A')
const subdivisionLevel = ref(2)
const sampleInterval = ref(1.0)
const selectedFile = ref(null)
const isDragOver = ref(false)
const analyzing = ref(false)
const sessionId = ref('')
const progressPct = ref(0)
const progressMsg = ref('')
const statusText = ref('就绪')

// DB mode
const dbSearch = ref('')
const dbTubes = ref([])
const selectedDbId = ref(null)
const dbSortKey = ref('created_desc')
const loadingDbId = ref(null)

const sortedTubes = computed(() => {
  const arr = [...dbTubes.value]
  const k = dbSortKey.value
  const num = (v) => Number(v || 0)
  const name = (t) => String(t.显示名称 || t.文件名 || '')
  const time = (t) => String(t.创建时间 || '')
  switch (k) {
    case 'created_asc': arr.sort((a, b) => time(a).localeCompare(time(b))); break
    case 'name_asc': arr.sort((a, b) => name(a).localeCompare(name(b))); break
    case 'name_desc': arr.sort((a, b) => name(b).localeCompare(name(a))); break
    case 'length_desc': arr.sort((a, b) => num(b['中心线长度(mm)']) - num(a['中心线长度(mm)'])); break
    case 'length_asc': arr.sort((a, b) => num(a['中心线长度(mm)']) - num(b['中心线长度(mm)'])); break
    default: arr.sort((a, b) => time(b).localeCompare(time(a)))
  }
  return arr
})

// Results
const infoReady = ref(false)
const fileName = ref('')
const centerlineLength = ref(0)
const sectionsFull = ref([])
const thicknessStats = ref(null)
const hoveredSectionIdx = ref(-1)

// Visibility
const showMesh = ref(true)
const showCenterline = ref(true)
const showSections = ref(true)
const meshOpacity = ref(0.28)

// Cross-section panel
const csPanelVisible = ref(false)
const csIdx = ref(-1)
const csInfoText = ref('')
const csCanvasRef = ref(null)

// Chart refs
const perimeterChartRef = ref(null)
const thicknessChartRef = ref(null)
let perimChart = null
let thickChart = null

// File input ref
const fileInputRef = ref(null)

// Three.js
const viewportRef = ref(null)
let scene, camera, renderer, controls
let meshObj = null, centerObj = null, sectionsObj = null, highlightObj = null
let sectionLineMap = new Map() // sparse index → Three.js LineLoop, used for hover-highlighting
let resizeObserver = null

// Timers
let pollTimer = null

// Computed metrics
const perimAvg = computed(() => {
  if (!sectionsFull.value.length) return '--'
  const sum = sectionsFull.value.reduce((a, s) => a + (s.perimeter || 0), 0)
  return (sum / sectionsFull.value.length).toFixed(1)
})
const perimMin = computed(() => {
  if (!sectionsFull.value.length) return '--'
  return Math.min(...sectionsFull.value.map(s => s.perimeter || 0)).toFixed(1)
})
const perimMax = computed(() => {
  if (!sectionsFull.value.length) return '--'
  return Math.max(...sectionsFull.value.map(s => s.perimeter || 0)).toFixed(1)
})

// ── Three.js Init ──
function initScene() {
  if (!viewportRef.value) return

  scene = new THREE.Scene()
  scene.background = new THREE.Color(0xf0f2f5)

  camera = new THREE.PerspectiveCamera(45, 1, 0.1, 100000)
  camera.position.set(200, 150, 200)

  renderer = new THREE.WebGLRenderer({ antialias: true })
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2))
  viewportRef.value.appendChild(renderer.domElement)

  controls = new OrbitControls(camera, renderer.domElement)
  controls.enableDamping = true
  controls.dampingFactor = 0.08

  // Lights
  scene.add(new THREE.AmbientLight(0xffffff, 0.8))
  const dl1 = new THREE.DirectionalLight(0xffffff, 1.0)
  dl1.position.set(1, 2, 1.5)
  scene.add(dl1)
  const dl2 = new THREE.DirectionalLight(0xd0d8e8, 0.4)
  dl2.position.set(-1, 0.5, -1)
  scene.add(dl2)

  // Grid
  const grid = new THREE.GridHelper(500, 50, 0xc0c4cc, 0xe0e3e8)
  grid.name = 'baseGrid'
  scene.add(grid)

  onResize()
  window.addEventListener('resize', onResize)

  // Use ResizeObserver for reliable resize when layout changes (sidebar toggle, etc.)
  resizeObserver = new ResizeObserver(() => {
    if (!viewportRef.value || !renderer) return
    const w = viewportRef.value.clientWidth
    const h = viewportRef.value.clientHeight
    if (w > 0 && h > 0) {
      camera.aspect = w / h
      camera.updateProjectionMatrix()
      renderer.setSize(w, h)
    }
  })
  resizeObserver.observe(viewportRef.value)

  animate()
}

function onResize() {
  if (!viewportRef.value || !renderer) return
  const w = viewportRef.value.clientWidth
  const h = viewportRef.value.clientHeight
  if (w > 0 && h > 0) {
    camera.aspect = w / h
    camera.updateProjectionMatrix()
    renderer.setSize(w, h)
  }
}

function animate() {
  requestAnimationFrame(animate)
  controls?.update()
  renderer?.render(scene, camera)
}

function clearScene({ keepCenterline = false, keepSections = false } = {}) {
  const names = ['tubeMesh', 'highlightSection']
  if (!keepCenterline) names.push('centerLine')
  if (!keepSections) names.push('sectionOutlines')
  names.forEach(name => {
    const obj = scene?.getObjectByName(name)
    if (obj) {
      obj.traverse(c => { c.geometry?.dispose(); c.material?.dispose() })
      scene.remove(obj)
    }
  })
  meshObj = null
  highlightObj = null
  if (!keepCenterline) centerObj = null
  if (!keepSections) { sectionsObj = null; sectionLineMap.clear() }
}

// Wipe every piece of session state so the workspace looks like a
// freshly-mounted page (no 3D, no charts, no cross-section panel).
function resetWorkspace() {
  clearScene()
  infoReady.value = false
  sessionId.value = ''
  fileName.value = ''
  centerlineLength.value = 0
  sectionsFull.value = []
  thicknessStats.value = null
  hoveredSectionIdx.value = -1
  csPanelVisible.value = false
  csIdx.value = -1
  csInfoText.value = ''
  selectedFile.value = null
  statusText.value = '就绪'
  progressPct.value = 0
  progressMsg.value = ''
  selectedDbId.value = null
  if (fileInputRef.value) fileInputRef.value.value = ''
  try { perimChart?.destroy?.(); perimChart = null } catch (_) {}
  try { thickChart?.destroy?.(); thickChart = null } catch (_) {}
}

function displayMesh(meshData, { fitCamera = true } = {}) {
  // Remove only the existing mesh; preserve centerline/sections.
  const existing = scene.getObjectByName('tubeMesh')
  if (existing) {
    existing.traverse(c => { c.geometry?.dispose(); c.material?.dispose() })
    scene.remove(existing)
    meshObj = null
  }

  const geometry = new THREE.BufferGeometry()
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(meshData.vertices, 3))
  if (meshData.faces && meshData.faces.length > 0) {
    geometry.setIndex(new THREE.Uint32BufferAttribute(meshData.faces, 1))
  }
  geometry.computeVertexNormals()

  const material = new THREE.MeshStandardMaterial({
    color: 0x9da7b2, roughness: 0.72, metalness: 0.1,
    transparent: true, opacity: meshOpacity.value, side: THREE.DoubleSide,
  })
  meshObj = new THREE.Mesh(geometry, material)
  meshObj.name = 'tubeMesh'
  meshObj.renderOrder = 0
  scene.add(meshObj)

  if (fitCamera) {
    geometry.computeBoundingSphere()
    const bs = geometry.boundingSphere
    const maxDim = bs.radius * 3
    camera.position.set(bs.center.x + maxDim * 0.5, bs.center.y - maxDim * 1.25, bs.center.z + maxDim * 0.45)
    camera.near = Math.max(0.1, maxDim / 200)
    camera.far = maxDim * 20
    camera.updateProjectionMatrix()
    controls.target.copy(bs.center)
    controls.update()
  }
}

function displayCenterLine(points) {
  // Remove previous centerline
  const old = scene.getObjectByName('centerLine')
  if (old) {
    old.traverse(c => { c.geometry?.dispose(); c.material?.dispose() })
    scene.remove(old)
    centerObj = null
  }
  if (!points || points.length < 2) return

  const pos = points.flatMap(p => [p[0], p[1], p[2]])
  const g = new THREE.BufferGeometry()
  g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3))

  centerObj = new THREE.Group()
  centerObj.name = 'centerLine'
  centerObj.renderOrder = 5

  const lineMat = new THREE.LineBasicMaterial({ color: 0x1478ff, depthTest: true })
  const line = new THREE.Line(g, lineMat)
  centerObj.add(line)

  const ptsMat = new THREE.PointsMaterial({ color: 0x1478ff, size: 3.5, sizeAttenuation: true })
  centerObj.add(new THREE.Points(g.clone(), ptsMat))

  scene.add(centerObj)
}

function displaySections(sections) {
  // Remove previous sections + cached map
  const old = scene.getObjectByName('sectionOutlines')
  if (old) {
    old.traverse(c => { c.geometry?.dispose(); c.material?.dispose() })
    scene.remove(old)
    sectionsObj = null
  }
  sectionLineMap.clear()
  if (!sections || sections.length === 0) return

  sectionsObj = new THREE.Group()
  sectionsObj.name = 'sectionOutlines'
  sectionsObj.renderOrder = 4

  for (let si = 0; si < sections.length; si++) {
    const sec = sections[si]
    if (!sec.outline || sec.outline.length < 3) continue
    const edgePos = sec.outline.flatMap(p => [p[0], p[1], p[2]])
    const edgeG = new THREE.BufferGeometry()
    edgeG.setAttribute('position', new THREE.Float32BufferAttribute(edgePos, 3))
    const lineMat = new THREE.LineBasicMaterial({
      color: 0xff2244, linewidth: 2,
      transparent: true, opacity: 0.85, depthTest: true,
    })
    const lineLoop = new THREE.LineLoop(edgeG, lineMat)
    lineLoop.userData = { sectionIndex: sec.index ?? si, baseColor: 0xff2244 }
    sectionsObj.add(lineLoop)

    // Use the section's full-data index as map key for two-way highlight
    const idxKey = sec.index ?? si
    sectionLineMap.set(idxKey, lineLoop)
  }
  scene.add(sectionsObj)
}

function updateVisibility() {
  if (meshObj) { meshObj.visible = showMesh.value; meshObj.material.opacity = meshOpacity.value }
  if (centerObj) centerObj.visible = showCenterline.value
  if (sectionsObj) sectionsObj.visible = showSections.value
}

function highlightSection(idx) {
  hideHighlight()
  const full = sectionsFull.value
  if (!full || !full[idx]) return
  const sec = full[idx]

  // Reset all sparse outline colors first
  sectionLineMap.forEach(line => {
    if (line.material && line.userData?.baseColor != null) {
      line.material.color.setHex(line.userData.baseColor)
      line.material.opacity = 0.85
    }
  })

  // If this index is a sparse section, light it up brightly in yellow
  const sparseLine = sectionLineMap.get(idx)
  if (sparseLine && sparseLine.material) {
    sparseLine.material.color.setHex(0xffdd00)
    sparseLine.material.opacity = 1.0
  }

  // Always render the full hi-res outline at the hovered position (uses sec.outer_2d → 3D).
  highlightObj = buildHighlightSection(sec)
  if (highlightObj) scene.add(highlightObj)
}

function buildHighlightSection(sec) {
  const group = new THREE.Group()
  group.name = 'highlightSection'
  group.renderOrder = 999

  const cx = sec.position[0], cy = sec.position[1], cz = sec.position[2]

  // Preferred path: backend already gave us an absolute-frame outline.
  let outerWorld = null
  if (sec.outline_3d && sec.outline_3d.length > 2) {
    outerWorld = sec.outline_3d
  } else if (sec.outer_2d && sec.outer_2d.length > 2) {
    // Fallback: project the 2D outline using a local tangent frame built
    // from neighbouring centerline points. Orientation may not be exact
    // for A algorithm, but it gives a reasonable visualisation.
    const full = sectionsFull.value
    const myIdx = full.indexOf(sec)
    const before = full[Math.max(0, myIdx - 1)] || sec
    const after = full[Math.min(full.length - 1, myIdx + 1)] || sec
    let tx = after.position[0] - before.position[0]
    let ty = after.position[1] - before.position[1]
    let tz = after.position[2] - before.position[2]
    const tn = Math.hypot(tx, ty, tz) || 1
    tx /= tn; ty /= tn; tz /= tn
    const hx = Math.abs(tx) < 0.9 ? 1 : 0
    const hy = Math.abs(tx) < 0.9 ? 0 : 1
    let ux = ty * 0 - tz * hy
    let uy = tz * hx - tx * 0
    let uz = tx * hy - ty * hx
    const un = Math.hypot(ux, uy, uz) || 1
    ux /= un; uy /= un; uz /= un
    const vx = ty * uz - tz * uy
    const vy = tz * ux - tx * uz
    const vz = tx * uy - ty * ux
    outerWorld = sec.outer_2d.map(p => ([
      cx + p[0] * ux + p[1] * vx,
      cy + p[0] * uy + p[1] * vy,
      cz + p[0] * uz + p[1] * vz,
    ]))
  }

  if (outerWorld && outerWorld.length > 2) {
    const flat = outerWorld.flat()
    const og = new THREE.BufferGeometry()
    og.setAttribute('position', new THREE.Float32BufferAttribute(flat, 3))
    const om = new THREE.LineBasicMaterial({ color: 0xffdd00, depthTest: false, transparent: true, opacity: 1 })
    const loop = new THREE.LineLoop(og, om)
    loop.renderOrder = 999
    group.add(loop)

    // Translucent yellow disc
    const fanVerts = []
    for (let i = 0; i < outerWorld.length; i++) {
      const a = outerWorld[i]
      const b = outerWorld[(i + 1) % outerWorld.length]
      fanVerts.push(cx, cy, cz, a[0], a[1], a[2], b[0], b[1], b[2])
    }
    const fg = new THREE.BufferGeometry()
    fg.setAttribute('position', new THREE.Float32BufferAttribute(fanVerts, 3))
    const fm = new THREE.MeshBasicMaterial({ color: 0xffdd00, transparent: true, opacity: 0.22, side: THREE.DoubleSide, depthTest: false })
    const fmesh = new THREE.Mesh(fg, fm)
    fmesh.renderOrder = 998
    group.add(fmesh)
  }

  // Centerline marker
  const sg = new THREE.SphereGeometry(1.2, 12, 12)
  const sm = new THREE.MeshBasicMaterial({ color: 0xffdd00, depthTest: false })
  const sphere = new THREE.Mesh(sg, sm)
  sphere.position.set(cx, cy, cz)
  sphere.renderOrder = 999
  group.add(sphere)

  return group
}

function hideHighlight() {
  if (highlightObj) {
    highlightObj.traverse(c => { c.geometry?.dispose(); c.material?.dispose() })
    scene.remove(highlightObj)
    highlightObj = null
  }
  // Reset sparse colors
  sectionLineMap.forEach(line => {
    if (line.material && line.userData?.baseColor != null) {
      line.material.color.setHex(line.userData.baseColor)
      line.material.opacity = 0.85
    }
  })
}

// ── File handling ──
function handleFileSelect(e) {
  const f = e.target.files?.[0]
  if (f) { selectedFile.value = f; statusText.value = `已选择: ${f.name}` }
}
function handleDrop(e) {
  isDragOver.value = false
  const f = e.dataTransfer?.files?.[0]
  if (f && f.name.toLowerCase().match(/\.(stl|stp|step)$/i)) {
    selectedFile.value = f
    statusText.value = `已选择: ${f.name}`
  }
}

// ── Analyze ──
async function handleAnalyze() {
  if (!selectedFile.value) return
  analyzing.value = true
  progressPct.value = 0
  progressMsg.value = '开始分析...'
  clearScene()
  infoReady.value = false

  const formData = new FormData()
  formData.append('file', selectedFile.value)
  formData.append('algorithm', algorithm.value)
  formData.append('subdivision_level', subdivisionLevel.value)
  formData.append('sample_interval', sampleInterval.value)

  try {
    const res = await ppApi.upload(formData)
    if (!res.data.success) { ElMessage.error(res.data.message || '上传失败'); analyzing.value = false; return }
    sessionId.value = res.data.session_id
    startPolling()
  } catch (e) {
    ElMessage.error(e.response?.data?.message || '上传失败')
    analyzing.value = false
    progressPct.value = 0
    progressMsg.value = ''
  }
}

function startPolling() {
  if (pollTimer) clearInterval(pollTimer)
  pollTimer = setInterval(async () => {
    try {
      const res = await ppApi.uploadStatus(sessionId.value)
      const p = res.data.progress
      if (!p) return
      progressPct.value = Math.round(p.pct || 0)
      progressMsg.value = p.message || ''
      if (p.done) {
        clearInterval(pollTimer); pollTimer = null; analyzing.value = false
        if (p.error) { ElMessage.error(p.error); statusText.value = '错误' }
        else { await loadSessionInfo() }
      }
    } catch (e) {}
  }, 500)
}

async function loadSessionInfo() {
  try {
    const res = await ppApi.sessionInfo(sessionId.value)
    if (!res.data.success) {
      ElMessage.error('加载会话信息失败')
      return
    }
    const d = res.data
    fileName.value = d.filename || ''
    centerlineLength.value = d.actual_z_length || d.centerline_length || 0
    sectionsFull.value = d.sections_full || []
    thicknessStats.value = d.thickness_stats || null

    infoReady.value = true
    statusText.value = `完成: ${sectionsFull.value.length} 个截面`
    await nextTick()
    renderPerimeterChart()
    renderThicknessChart()

    // 3D: Load mesh first (does NOT wipe centerline/sections), then add overlays.
    statusText.value = '渲染3D模型...'
    try {
      if (d.mesh_source === 'generated' && d.mesh_data) {
        displayMesh(d.mesh_data, { fitCamera: true })
      } else {
        const stlUrl = `/api/pp/stl-file/${sessionId.value}`
        await loadSTLAndDisplay(stlUrl)
      }
    } catch (e) {
      console.error('Mesh load error:', e)
    }

    if (d.center_line?.points?.length > 1) {
      displayCenterLine(d.center_line.points)
    }

    const sections = d.sections || []
    if (sections.length > 0) {
      displaySections(sections)
    }

    updateVisibility()
    statusText.value = `完成: ${sectionsFull.value.length} 个截面 (算法${d.algorithm || 'A'})`
  } catch (e) {
    ElMessage.error('加载会话信息失败: ' + (e.message || '未知错误'))
  }
}

async function loadSTLAndDisplay(url) {
  try {
    const loader = new STLLoader()
    const geometry = await new Promise((resolve, reject) => {
      loader.load(
        url,
        (geo) => resolve(geo),
        undefined,
        (err) => reject(new Error('STL加载失败: ' + (err?.message || '网络错误')))
      )
    })
    if (!geometry || !geometry.attributes.position) {
      throw new Error('STL解析失败: 无顶点数据')
    }
    // Replace ONLY the mesh; don't wipe centerline/sections we might have already drawn.
    displayMesh(
      { vertices: geometry.attributes.position.array, faces: geometry.index?.array || [] },
      { fitCamera: true }
    )
    updateVisibility()
  } catch (e) {
    console.error('STL load error:', e)
    statusText.value = '3D模型加载失败'
    ElMessage.error(e.message || '3D模型加载失败')
  }
}

// ── Charts ──
const chartDefaults = {
  responsive: true, maintainAspectRatio: false, animation: { duration: 400 },
  plugins: { legend: { display: false }, tooltip: { backgroundColor: 'rgba(255,255,255,0.95)', titleColor: '#303133', bodyColor: '#606266', borderColor: '#dcdfe6', borderWidth: 1, cornerRadius: 4 } },
  scales: { x: { grid: { color: '#e4e7ed' }, ticks: { color: '#909399', font: { size: 10 } } }, y: { grid: { color: '#e4e7ed' }, ticks: { color: '#909399', font: { size: 10 } } } },
}

function renderPerimeterChart() {
  if (perimChart) perimChart.destroy()
  if (!perimeterChartRef.value || !sectionsFull.value.length) return

  const labels = sectionsFull.value.map(s => s.cumulative_length?.toFixed(0) || '')
  const dataVals = sectionsFull.value.map(s => s.perimeter || 0)

  perimChart = new Chart(perimeterChartRef.value, {
    type: 'line',
    data: { labels, datasets: [{ data: dataVals, borderColor: '#1478ff', backgroundColor: 'rgba(20,120,255,0.1)', borderWidth: 1.5, pointRadius: 0, pointHoverRadius: 4, pointHoverBackgroundColor: '#ffdd00', fill: true, tension: 0.2 }] },
    options: {
      ...chartDefaults, interaction: { mode: 'index', intersect: false },
      onHover: (event, elements) => { if (elements.length > 0) { highlightSection(elements[0].index); onSectionHover(elements[0].index) } else { hideHighlight(); onSectionHover(-1) } },
      onClick: (event, elements) => { if (elements.length > 0) onSectionClick(elements[0].index) },
      scales: { ...chartDefaults.scales, x: { ...chartDefaults.scales.x, title: { display: true, text: '累计长度 (mm)', color: '#909399' } }, y: { ...chartDefaults.scales.y, title: { display: true, text: '周长 (mm)', color: '#909399' } } },
    },
  })
}

function renderThicknessChart() {
  if (thickChart) thickChart.destroy()
  if (!thicknessChartRef.value) return

  const valid = sectionsFull.value.filter(s => s.wall_thickness != null)
  if (!valid.length) return

  const labels = valid.map(s => s.cumulative_length?.toFixed(0) || '')
  const dataVals = valid.map(s => s.wall_thickness)
  const medianVal = thicknessStats.value?.median_mm

  const datasets = [{ data: dataVals, borderColor: '#28b45a', backgroundColor: 'rgba(40,180,90,0.1)', borderWidth: 1.5, pointRadius: 0, pointHoverRadius: 4, pointHoverBackgroundColor: '#ffdd00', fill: true, tension: 0.2 }]
  if (medianVal != null) {
    datasets.push({ data: Array(labels.length).fill(medianVal), borderColor: '#f5be2d', borderWidth: 1.5, borderDash: [6, 3], pointRadius: 0, fill: false })
  }

  thickChart = new Chart(thicknessChartRef.value, {
    type: 'line',
    data: { labels, datasets },
    options: {
      ...chartDefaults, interaction: { mode: 'index', intersect: false },
      onHover: (event, elements) => {
        if (elements.length > 0) {
          const chartIdx = elements[0].index
          const section = valid[chartIdx]
          const realIdx = sectionsFull.value.indexOf(section)
          if (realIdx >= 0) { highlightSection(realIdx); onSectionHover(realIdx) }
        } else { hideHighlight(); onSectionHover(-1) }
      },
      onClick: (event, elements) => {
        if (elements.length > 0) {
          const chartIdx = elements[0].index
          const section = valid[chartIdx]
          const realIdx = sectionsFull.value.indexOf(section)
          if (realIdx >= 0) onSectionClick(realIdx)
        }
      },
      scales: { ...chartDefaults.scales, x: { ...chartDefaults.scales.x, title: { display: true, text: '累计长度 (mm)', color: '#909399' } }, y: { ...chartDefaults.scales.y, title: { display: true, text: '壁厚 (mm)', color: '#909399' } } },
      plugins: { ...chartDefaults.plugins, legend: { display: false } },
    },
  })
}

// ── Cross-section panel ──
function onSectionHover(idx) {
  hoveredSectionIdx.value = idx
  if (idx >= 0) {
    highlightSection(idx)
    syncChartCursors(idx)
  } else {
    hideHighlight()
    syncChartCursors(-1)
  }
}

function onSectionClick(idx) {
  const sec = sectionsFull.value[idx]
  if (!sec) return
  csIdx.value = idx
  csInfoText.value = `周长: ${sec.perimeter?.toFixed(1) || 0} mm${sec.wall_thickness != null ? ' | 壁厚: ' + sec.wall_thickness.toFixed(1) + ' mm' : ''} | 累计长度: ${sec.cumulative_length?.toFixed(1) || 0} mm`
  csPanelVisible.value = true
  highlightSection(idx)
  syncChartCursors(idx)
  nextTick(() => drawCrossSection(idx))
}

// Activate the hover state on both charts so a click in one place is reflected
// in the other (perimeter↔thickness↔3D). Pass -1 to clear.
function syncChartCursors(fullIdx) {
  try {
    if (perimChart) {
      if (fullIdx >= 0 && fullIdx < sectionsFull.value.length) {
        perimChart.setActiveElements([{ datasetIndex: 0, index: fullIdx }])
        perimChart.tooltip?.setActiveElements?.([{ datasetIndex: 0, index: fullIdx }], { x: 0, y: 0 })
      } else {
        perimChart.setActiveElements([])
        perimChart.tooltip?.setActiveElements?.([], { x: 0, y: 0 })
      }
      perimChart.update('none')
    }
    if (thickChart) {
      const validList = sectionsFull.value.filter(s => s.wall_thickness != null)
      const targetSec = sectionsFull.value[fullIdx]
      const chartIdx = targetSec ? validList.indexOf(targetSec) : -1
      if (chartIdx >= 0) {
        thickChart.setActiveElements([{ datasetIndex: 0, index: chartIdx }])
        thickChart.tooltip?.setActiveElements?.([{ datasetIndex: 0, index: chartIdx }], { x: 0, y: 0 })
      } else {
        thickChart.setActiveElements([])
        thickChart.tooltip?.setActiveElements?.([], { x: 0, y: 0 })
      }
      thickChart.update('none')
    }
  } catch (e) { /* chart not yet ready */ }
}

function drawCrossSection(idx) {
  const sec = sectionsFull.value[idx]
  if (!sec || !csCanvasRef.value) return

  const canvas = csCanvasRef.value
  const dpr = window.devicePixelRatio || 1
  canvas.width = canvas.clientWidth * dpr
  canvas.height = canvas.clientHeight * dpr
  const ctx = canvas.getContext('2d')
  ctx.setTransform(1, 0, 0, 1, 0, 0)
  ctx.scale(dpr, dpr)
  const W = canvas.clientWidth, H = canvas.clientHeight
  ctx.clearRect(0, 0, W, H)
  ctx.fillStyle = '#fafafa'
  ctx.fillRect(0, 0, W, H)

  const outer = sec.outer_2d || []
  const inner = sec.inner_2d || []

  if (outer.length < 3) {
    ctx.fillStyle = '#c0c4cc'
    ctx.font = '13px sans-serif'
    ctx.textAlign = 'center'
    ctx.fillText('无截面轮廓数据', W / 2, H / 2)
    return
  }

  // outer / inner are already centred on (0, 0) by the backend.
  const allPts = [...outer, ...(inner || [])]
  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity
  for (const p of allPts) {
    if (p[0] < minX) minX = p[0]
    if (p[0] > maxX) maxX = p[0]
    if (p[1] < minY) minY = p[1]
    if (p[1] > maxY) maxY = p[1]
  }
  const rangeX = (maxX - minX) || 1
  const rangeY = (maxY - minY) || 1
  const margin = 28
  const scale = Math.min((W - margin * 2) / rangeX, (H - margin * 2) / rangeY)
  const ox = W / 2
  const oy = H / 2
  function toScreen(p) {
    return [ox + p[0] * scale, oy - p[1] * scale]
  }

  // Grid (faint)
  ctx.strokeStyle = '#e8eaee'
  ctx.lineWidth = 1
  const gridStep = scale > 8 ? 5 : 10  // mm per gridline
  for (let g = Math.ceil(minX / gridStep) * gridStep; g <= maxX; g += gridStep) {
    const x = ox + g * scale
    ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, H); ctx.stroke()
  }
  for (let g = Math.ceil(minY / gridStep) * gridStep; g <= maxY; g += gridStep) {
    const y = oy - g * scale
    ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(W, y); ctx.stroke()
  }

  // Wall-fill: between outer (filled) and inner (cut-out)
  ctx.beginPath()
  ctx.moveTo(...toScreen(outer[0]))
  for (let i = 1; i < outer.length; i++) ctx.lineTo(...toScreen(outer[i]))
  ctx.closePath()
  if (inner && inner.length >= 3) {
    // Counter-clockwise inner = cut-out via even-odd fill
    ctx.moveTo(...toScreen(inner[0]))
    for (let i = inner.length - 1; i >= 0; i--) ctx.lineTo(...toScreen(inner[i]))
    ctx.closePath()
  }
  ctx.fillStyle = 'rgba(255, 68, 68, 0.18)'
  ctx.fill('evenodd')

  // Outer ring
  ctx.beginPath()
  ctx.moveTo(...toScreen(outer[0]))
  for (let i = 1; i < outer.length; i++) ctx.lineTo(...toScreen(outer[i]))
  ctx.closePath()
  ctx.strokeStyle = '#ff4444'
  ctx.lineWidth = 2
  ctx.stroke()

  // Inner ring
  if (inner && inner.length >= 3) {
    ctx.beginPath()
    ctx.moveTo(...toScreen(inner[0]))
    for (let i = 1; i < inner.length; i++) ctx.lineTo(...toScreen(inner[i]))
    ctx.closePath()
    ctx.strokeStyle = '#00b8d4'
    ctx.lineWidth = 2
    ctx.stroke()
  }

  // Centroid
  ctx.beginPath()
  ctx.arc(ox, oy, 3, 0, Math.PI * 2)
  ctx.fillStyle = '#ffdd00'
  ctx.strokeStyle = '#b89100'
  ctx.fill(); ctx.stroke()

  // Wall thickness annotation (draw a single radial gauge at angle ~ 30°)
  if (inner && inner.length >= 3 && sec.wall_thickness != null) {
    const angle = -Math.PI / 6
    const dirX = Math.cos(angle), dirY = Math.sin(angle)
    const outerR = projectMax(outer, dirX, dirY)
    const innerR = projectMax(inner, dirX, dirY)
    if (outerR > innerR && innerR > 0) {
      const sx1 = ox + innerR * dirX * scale
      const sy1 = oy - innerR * dirY * scale
      const sx2 = ox + outerR * dirX * scale
      const sy2 = oy - outerR * dirY * scale
      ctx.strokeStyle = '#1478ff'
      ctx.lineWidth = 1.5
      ctx.setLineDash([4, 3])
      ctx.beginPath(); ctx.moveTo(sx1, sy1); ctx.lineTo(sx2, sy2); ctx.stroke()
      ctx.setLineDash([])
      ctx.fillStyle = '#1478ff'
      ctx.font = '11px sans-serif'
      const label = `壁厚 ${sec.wall_thickness.toFixed(2)} mm`
      const labelW = ctx.measureText(label).width
      // Anchor the label at the midpoint of the gauge, then push it
      // toward the centroid by a fixed pixel offset. This keeps the
      // text well inside the canvas no matter where the gauge lands.
      const mx = (sx1 + sx2) / 2
      const my = (sy1 + sy2) / 2
      const toCx = ox - mx
      const toCy = oy - my
      const dist = Math.hypot(toCx, toCy) || 1
      const inset = 16
      let tx = mx + (toCx / dist) * inset
      let ty = my + (toCy / dist) * inset
      const pad = 4
      tx = Math.min(Math.max(tx, pad + labelW / 2), W - pad - labelW / 2)
      ty = Math.min(Math.max(ty, pad + 6), H - pad - 6)
      ctx.textAlign = 'center'
      ctx.textBaseline = 'middle'
      ctx.fillText(label, tx, ty)
      ctx.textBaseline = 'alphabetic'
    }
  }

  // Legend
  ctx.font = '11px sans-serif'
  ctx.textAlign = 'left'
  ctx.fillStyle = '#ff4444'
  ctx.fillText('● 外壁', 8, 14)
  if (inner && inner.length >= 3) {
    ctx.fillStyle = '#00b8d4'
    ctx.fillText('● 内壁', 56, 14)
  }
  ctx.fillStyle = '#909399'
  ctx.fillText(`1 格 = ${gridStep} mm`, 8, H - 8)
}

function projectMax(pts, dirX, dirY) {
  let best = -Infinity
  for (const p of pts) {
    const v = p[0] * dirX + p[1] * dirY
    if (v > best) best = v
  }
  return best
}

// ── DB operations ──
async function loadTubes() {
  try {
    const res = await ppApi.listTubes(dbSearch.value)
    if (res.data.success) dbTubes.value = res.data.tubes || []
  } catch (e) {}
}

async function handleLoadTube(tube) {
  const tubeId = (tube && (tube.ID ?? tube.id)) || selectedDbId.value
  if (!tubeId) return
  if (loadingDbId.value) return
  loadingDbId.value = tubeId
  selectedDbId.value = tubeId
  try {
    const res = await ppApi.loadTube(tubeId)
    if (!res.data.success) {
      ElMessage.error(res.data.message || '加载失败')
      return
    }
    sessionId.value = res.data.session_id
    fileName.value = res.data.display_name || res.data.file_name || '从数据库加载'
    centerlineLength.value = res.data.actual_z_length || res.data.centerline_length || 0
    clearScene()
    infoReady.value = false
    statusText.value = '加载数据...'
    // Re-use the exact same post-analysis flow upload uses, so UX
    // (3D + charts + stats + interactive highlight) is identical.
    await loadSessionInfo()
    ElMessage.success(`已加载：${fileName.value}`)
  } catch (e) {
    ElMessage.error(e.response?.data?.message || '加载失败')
  } finally {
    loadingDbId.value = null
  }
}

async function handleRenameTube(tube) {
  if (!tube) return
  try {
    const { value } = await ElMessageBox.prompt('新名称', '重命名', {
      confirmButtonText: '保存',
      cancelButtonText: '取消',
      inputValue: tube.显示名称 || tube.文件名 || '',
      inputValidator: (v) => (v && v.trim().length > 0) || '名称不能为空',
    })
    const res = await ppApi.renameTube(tube.ID, value.trim())
    if (res.data.success) {
      ElMessage.success('已重命名')
      await loadTubes()
    } else {
      ElMessage.error(res.data.message || '重命名失败')
    }
  } catch (e) {
    if (e !== 'cancel' && e !== 'close') ElMessage.error('重命名失败')
  }
}

async function handleDeleteTube(tube) {
  if (!tube) return
  try {
    await ElMessageBox.confirm(
      `确定删除「${tube.显示名称 || tube.文件名}」？此操作不可撤销。`,
      '删除确认',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' },
    )
    const res = await ppApi.deleteTubes([tube.ID])
    if (res.data.success) {
      ElMessage.success('已删除')
      await loadTubes()
      if (selectedDbId.value === tube.ID) selectedDbId.value = null
    } else {
      ElMessage.error(res.data.message || '删除失败')
    }
  } catch (e) {
    if (e !== 'cancel' && e !== 'close') ElMessage.error('删除失败')
  }
}

// ── Actions ──
async function handleSaveToDb() {
  if (!sessionId.value) { ElMessage.warning('无分析会话数据'); return }
  try {
    const defaultName = fileName.value || (selectedFile.value && selectedFile.value.name) || ''
    let displayName = defaultName
    try {
      const { value } = await ElMessageBox.prompt('为本次分析记录起一个名字（用于数据库加载列表）', '保存到数据库', {
        confirmButtonText: '保存',
        cancelButtonText: '取消',
        inputValue: defaultName,
        inputPlaceholder: '例如：H0A2Z3-DT 演示',
        inputValidator: (v) => (v && v.trim().length > 0) || '名称不能为空',
      })
      displayName = (value || '').trim()
    } catch (e) {
      return // 用户取消
    }

    const res = await ppApi.saveTube(sessionId.value, displayName)
    if (res.data && res.data.success) {
      ElMessage.success('保存成功')
      await loadTubes()
    } else {
      ElMessage.error((res.data && res.data.message) || '保存失败')
    }
  } catch (e) {
    ElMessage.error('保存失败')
  }
}

// ── Lifecycle ──
onMounted(() => {
  initScene()
  loadTubes()
})

onUnmounted(() => {
  if (pollTimer) clearInterval(pollTimer)
  if (resizeObserver) { resizeObserver.disconnect(); resizeObserver = null }
  if (renderer) { renderer.dispose(); renderer.forceContextLoss() }
  if (controls) controls.dispose()
  window.removeEventListener('resize', onResize)
  perimChart?.destroy()
  thickChart?.destroy()
})

watch(meshOpacity, (v) => {
  if (meshObj?.material) meshObj.material.opacity = v
})

// Switching between "上传分析" and "数据库加载" panels: always start
// from a clean slate so neither view shows leftover state from the
// other. For DB mode we still refresh the list right after the reset.
watch(loadMode, (mode) => {
  resetWorkspace()
  if (mode === 'db') {
    loadTubes()
  }
})
</script>

<style scoped>
/* ═══════════ LAYOUT ═══════════ */
.model-upload-app {
  position: absolute;
  top: 0; left: 0; right: 0; bottom: 0;
  display: flex;
  background: #f5f7fa;
  color: #303133;
  font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif;
}

/* ═══════════ SIDEBAR ═══════════ */
.sidebar {
  width: 340px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px;
  background: #ffffff;
  border-right: 1px solid #e4e7ed;
  overflow-y: auto;
}
.sidebar::-webkit-scrollbar { width: 6px; }
.sidebar::-webkit-scrollbar-thumb { background: #c0c4cc; border-radius: 3px; }
.sidebar::-webkit-scrollbar-track { background: transparent; }

.sidebar-header h1 { margin: 0; font-size: 17px; font-weight: 700; color: #303133; }
.sidebar-header .subtitle { font-size: 11px; color: #909399; margin-top: 2px; }

.group { display: grid; gap: 8px; }
.label-group { display: grid; gap: 4px; font-size: 12px; color: #606266; }
.label-group input[type="number"],
.label-group input[type="range"] {
  width: 100%;
  padding: 4px 6px;
  border: 1px solid #dcdfe6;
  border-radius: 4px;
  background: #f5f7fa;
  color: #303133;
  font-size: 12px;
}
.label-group input[type="range"] {
  -webkit-appearance: none;
  height: 5px;
  border-radius: 3px;
  background: #dcdfe6;
  border: none;
  padding: 0;
}
.label-group input[type="range"]::-webkit-slider-thumb {
  -webkit-appearance: none;
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: #409eff;
  cursor: pointer;
}

.row-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }

.load-mode-group { width: 100%; }
.algo-select { margin-top: 4px; }

/* Upload box */
.upload-box {
  border: 2px dashed #dcdfe6;
  border-radius: 8px;
  padding: 14px;
  text-align: center;
  cursor: pointer;
  transition: all 0.2s;
}
.upload-box:hover, .upload-box.dragover { border-color: #409eff; background: rgba(64,158,255,0.05); }
.upload-icon { font-size: 22px; color: #409eff; }
.upload-label { margin-top: 4px; font-size: 12px; color: #303133; }
.upload-hint { font-size: 10px; color: #909399; margin-top: 2px; }

.analyze-btn {
  width: 100%;
  min-height: 34px;
  border: 1px solid #409eff;
  border-radius: 6px;
  background: #409eff;
  color: #fff;
  font: inherit;
  font-weight: 600;
  font-size: 13px;
  cursor: pointer;
  transition: background 0.15s;
}
.analyze-btn:hover:not(:disabled) { background: #337ecc; }
.analyze-btn:disabled { opacity: 0.5; cursor: not-allowed; }

/* DB list */
.db-toolbar { display: flex; gap: 6px; align-items: center; }
.db-search-input {
  flex: 1;
  padding: 6px 8px;
  border: 1px solid #dcdfe6;
  border-radius: 4px;
  background: #f5f7fa;
  color: #303133;
  font-size: 12px;
}
.db-sort-select {
  padding: 6px 6px;
  border: 1px solid #dcdfe6;
  border-radius: 4px;
  background: #fff;
  color: #303133;
  font-size: 12px;
}
.db-list {
  max-height: 320px;
  overflow-y: auto;
  border: 1px solid #e4e7ed;
  border-radius: 6px;
  background: #fff;
}
.db-row {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 10px;
  cursor: pointer;
  border-bottom: 1px solid #f0f2f5;
  font-size: 12px;
  transition: background 0.15s;
}
.db-row:last-child { border-bottom: none; }
.db-row:hover { background: rgba(64, 158, 255, 0.06); }
.db-row.loading { background: rgba(64, 158, 255, 0.12); opacity: 0.75; }
.db-row-main {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.db-row-name {
  color: #303133;
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.db-row-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  color: #909399;
  font-size: 11px;
}
.db-row-time { color: #c0c4cc; font-size: 11px; }
.db-row-actions { display: flex; gap: 4px; }
.db-row-btn {
  width: 24px; height: 24px;
  border: 1px solid #dcdfe6;
  border-radius: 4px;
  background: #fff;
  color: #606266;
  cursor: pointer;
  font-size: 12px;
  line-height: 1;
  display: flex; align-items: center; justify-content: center;
  transition: all 0.15s;
}
.db-row-btn:hover { background: #f5f7fa; color: #1478ff; border-color: #1478ff; }
.db-row-btn.danger:hover { color: #f56c6c; border-color: #f56c6c; }

/* Toggle */
.toggle {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 6px 8px;
  border: 1px solid #e4e7ed;
  border-radius: 6px;
  background: #fafafa;
  font-size: 12px;
  cursor: pointer;
}
.toggle:hover { background: #f0f2f5; }
.toggle input { width: 16px; height: 16px; margin: 0; accent-color: #409eff; }

/* Legend */
.legend { display: grid; gap: 6px; font-size: 12px; color: #606266; }
.legend span { display: flex; align-items: center; gap: 6px; }
.swatch { width: 10px; height: 10px; border-radius: 2px; flex: 0 0 auto; }

/* Metrics */
.metrics { display: grid; gap: 8px; font-size: 12px; color: #606266; }
.stats-card {
  background: rgba(64,158,255,0.06);
  border: 1px solid rgba(64,158,255,0.15);
  border-radius: 6px;
  padding: 8px 10px;
}
.stats-card h3 { font-size: 11px; color: #409eff; font-weight: 600; margin: 0 0 6px 0; }
.metric-row { display: flex; justify-content: space-between; padding: 3px 0; border-bottom: 1px solid #f0f2f5; }
.metric-label { color: #909399; }
.metric-value { color: #303133; font-weight: 600; }

/* Table */
.table-section { display: grid; gap: 4px; }
.table-title { font-size: 12px; color: #606266; font-weight: 600; padding: 2px 0; }
.data-table { width: 100%; border-collapse: collapse; font-size: 11px; color: #606266; }
.data-table th { text-align: right; padding: 3px 2px; color: #909399; font-weight: 500; border-bottom: 1px solid #e4e7ed; }
.data-table td { text-align: right; padding: 3px 2px; }
.data-table tbody tr { border-bottom: 1px solid #f0f2f5; cursor: pointer; }
.data-table tbody tr:hover { background: rgba(64,158,255,0.05); }
.data-table tbody tr.hovered { background: rgba(230,162,60,0.12); }
.table-hint { font-size: 10px; color: #909399; text-align: center; }

/* Bottom actions */
.bottom-actions { display: grid; gap: 6px; margin-top: 8px; }
.action-btn {
  width: 100%;
  min-height: 32px;
  border: 1px solid #dcdfe6;
  border-radius: 6px;
  background: #ffffff;
  color: #606266;
  font: inherit;
  font-weight: 600;
  font-size: 12px;
  cursor: pointer;
}
.action-btn:hover { background: #f0f2f5; border-color: #c0c4cc; }
.action-btn.primary { background: #409eff; border-color: #409eff; color: #fff; }
.action-btn.primary:hover { background: #337ecc; }

/* ═══════════ MAIN AREA ═══════════ */
.main-area {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  overflow: hidden;
}
.viewport {
  flex: 1;
  position: relative;
  min-height: 350px;
  overflow: hidden;
}
.viewport canvas { display: block; }

.chart-area {
  flex-shrink: 0;
  height: 280px;
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
  padding: 10px;
  background: #ffffff;
  border-top: 1px solid #e4e7ed;
  overflow: hidden;
}
.chart-box {
  position: relative;
  min-height: 0;
  background: #f5f7fa;
  border-radius: 8px;
  padding: 8px;
  border: 1px solid #e4e7ed;
}
.chart-title { font-size: 11px; color: #606266; font-weight: 600; margin-bottom: 4px; }
.chart-empty-text {
  display: flex;
  align-items: center;
  justify-content: center;
  height: calc(100% - 20px);
  font-size: 12px;
  color: #c0c4cc;
}

/* Loading overlay */
.loading-overlay {
  position: absolute;
  inset: 0;
  background: rgba(245,247,250,0.88);
  display: flex;
  justify-content: center;
  align-items: center;
  flex-direction: column;
  gap: 12px;
  z-index: 10;
}
.spinner { width: 32px; height: 32px; border: 3px solid #e4e7ed; border-top-color: #409eff; border-radius: 50%; animation: spin 0.8s linear infinite; }
.progress-container { width: 240px; text-align: center; }
.progress-bar-bg { width: 100%; height: 5px; background: #e4e7ed; border-radius: 3px; overflow: hidden; margin-top: 6px; }
.progress-bar-fill { height: 100%; width: 0%; background: linear-gradient(90deg, #409eff, #67c23a); border-radius: 3px; transition: width 0.2s ease; }
.progress-message { font-size: 12px; color: #606266; }
@keyframes spin { to { transform: rotate(360deg); } }

/* Status text */
.status-text {
  position: absolute;
  left: 12px;
  bottom: 10px;
  padding: 6px 8px;
  border-radius: 4px;
  background: rgba(255,255,255,0.9);
  border: 1px solid #e4e7ed;
  color: #606266;
  font-size: 12px;
  pointer-events: none;
  z-index: 5;
}

/* Cross-section panel */
.cross-section-panel {
  position: absolute;
  top: 10px;
  right: 10px;
  width: 280px;
  background: rgba(255,255,255,0.96);
  border: 1px solid #e4e7ed;
  border-radius: 8px;
  padding: 10px;
  z-index: 30;
  box-shadow: 0 4px 16px rgba(0,0,0,0.1);
}
.cs-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px; }
.cs-title { font-size: 12px; font-weight: 600; color: #303133; }
.cs-close { background: none; border: none; color: #909399; font-size: 18px; cursor: pointer; padding: 0 4px; min-height: auto; }
.cs-close:hover { color: #f56c6c; }
.cs-canvas { width: 100%; height: 220px; background: #fafafa; border-radius: 4px; border: 1px solid #e4e7ed; }
.cs-info { margin-top: 6px; font-size: 11px; color: #606266; line-height: 1.5; }

@media (max-width: 760px) {
  .model-upload-app { flex-direction: column; }
  .sidebar { width: 100%; max-height: 44vh; flex-shrink: 0; border-right: none; border-bottom: 1px solid #e4e7ed; }
}
</style>
