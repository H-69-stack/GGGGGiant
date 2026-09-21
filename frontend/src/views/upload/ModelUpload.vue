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
              采样间隔(mm)
              <input type="number" v-model.number="sampleInterval" min="0.5" max="5" step="0.5">
            </label>
          </div>

          <button class="analyze-btn" :disabled="!selectedFile || analyzing" @click="handleAnalyze">
            {{ analyzing ? '分析中...' : '开始分析' }}
          </button>
        </template>

        <template v-if="loadMode === 'db'">
          <div class="db-panel">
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
            <div class="db-list-head" v-if="sortedTubes.length">
              <span class="db-list-title">历史记录</span>
              <button class="db-list-toggle" @click="dbListExpanded = !dbListExpanded">
                {{ dbListExpanded ? '收起' : '展开' }}
              </button>
            </div>
            <div class="db-list" :class="{ expanded: dbListExpanded }" v-if="sortedTubes.length">
              <div
                v-for="tube in visibleSortedTubes"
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
          </div>
        </template>

        <!-- ═══════════ 壁厚分段确认面板 ═══════════ -->
        <div class="manual-panel" v-if="infoReady">
          <div class="manual-title">壁厚分段确认</div>

          <!-- ① 段数 -->
          <div class="manual-row">
            <span class="manual-label">壁厚段数</span>
            <div class="seg-choice">
              <button
                v-for="n in [1, 2, 3, 4]"
                :key="n"
                class="seg-btn"
                :class="{ active: manualSegmentCount === n }"
                @click="setSegmentCount(n)"
              >{{ n }} 段</button>
            </div>
          </div>

          <!-- ② 每段壁厚输入 -->
          <div class="manual-row">
            <span class="manual-label">各段壁厚 (mm)</span>
            <div class="thk-inputs">
              <div class="thk-input-block" v-for="(t, i) in manualThicknesses" :key="`thk-${i}`">
                <span class="thk-tag" :style="{ background: segColor(i) }">T{{ i + 1 }}</span>
                <input
                  type="number"
                  class="thk-input"
                  :value="t"
                  step="0.1"
                  min="0"
                  @input="updateThickness(i, $event.target.value)"
                >
              </div>
            </div>
          </div>

          <!-- ③ 长度滑动条 -->
          <div class="manual-row">
            <span class="manual-label">各段长度 (mm)</span>
            <div class="slider-block" v-if="manualSegmentCount > 1">
              <div
                ref="sliderTrackRef"
                class="slider-track"
                @mousedown="onTrackMouseDown"
              >
                <!-- Colored zone segments -->
                <div
                  v-for="(zone, i) in zoneRanges"
                  :key="`zone-${i}`"
                  class="slider-zone"
                  :class="{ transition: zone.isTransition }"
                  :style="{
                    left: (zone.start / centerlineLength * 100) + '%',
                    width: ((zone.end - zone.start) / centerlineLength * 100) + '%',
                    background: zone.color,
                  }"
                ></div>
                <!-- Handle thumbs -->
                <div
                  v-for="(b, i) in manualBoundaries"
                  :key="`thumb-${i}`"
                  class="slider-thumb"
                  :class="{ dragging: draggingIdx === i }"
                  :style="{ left: (b / centerlineLength * 100) + '%' }"
                  @mousedown.stop="startDrag(i, $event)"
                ></div>
              </div>
              <div class="boundary-inputs">
                <div
                  class="boundary-input-block"
                  v-for="(seg, i) in segmentLengths"
                  :key="`len-${i}`"
                >
                  <span class="bd-label" :class="{ transition: seg.isTransition }">{{ seg.label }}</span>
                  <input
                    type="number"
                    class="bd-input"
                    :value="seg.length.toFixed(1)"
                    step="0.1"
                    min="0"
                    :max="centerlineLength"
                    @change="updateSegmentLength(i, $event.target.value)"
                  >
                </div>
              </div>
            </div>
            <div class="slider-empty" v-else>
              单段壁厚：覆盖全长 0 – {{ centerlineLength.toFixed(1) }} mm
            </div>
          </div>
        </div>
      </div>

      <!-- Section data table -->
      <div class="table-section" v-if="infoReady && sectionsFull.length">
        <div class="table-title-row">
          <div class="table-title">截面数据</div>
          <button class="table-toggle-btn" @click="sectionTableExpanded = !sectionTableExpanded">
            {{ sectionTableExpanded ? '收起' : `展开 (${sectionsFull.length})` }}
          </button>
        </div>
        <div class="table-scroll">
          <table class="data-table">
            <thead>
              <tr><th>序号</th><th>累计长度<br>(mm)</th><th>周长(mm)</th><th>壁厚(mm)</th></tr>
            </thead>
            <tbody>
              <tr
                v-for="(sec, i) in (sectionTableExpanded ? sectionsFull : sectionsFull.slice(0, 10))"
                :key="i"
                :class="{ hovered: hoveredSectionIdx === i }"
                @mouseenter="onSectionHover(i)"
                @mouseleave="onSectionHover(-1)"
                @click="onSectionClick(i)"
              >
                <td>{{ i }}</td>
                <td>{{ sec.cumulative_length?.toFixed(1) ?? '-' }}</td>
                <td>{{ sec.perimeter?.toFixed(3) ?? '-' }}</td>
                <td>{{ sec.wall_thickness?.toFixed(3) ?? '-' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="table-hint" v-if="!sectionTableExpanded && sectionsFull.length > 10">
          已收纳，当前显示前 10 条，点击“展开”查看全部截面数据
        </div>
      </div>

      <!-- Save action after section-data block -->
      <div class="bottom-actions" v-if="infoReady">
        <button class="action-btn" @click="handleSaveToDb">保存到数据库</button>
      </div>

      <!-- Display settings -->
      <div class="display-settings" v-if="infoReady">
        <div class="display-settings-title">显示设置</div>
        <div class="group">
          <label class="toggle"><span>原始网格</span><input type="checkbox" v-model="showMesh" @change="updateVisibility"></label>
          <label class="toggle"><span>中心线</span><input type="checkbox" v-model="showCenterline" @change="updateVisibility"></label>
          <label class="toggle"><span>截面轮廓 (25mm)</span><input type="checkbox" v-model="showSections" @change="updateVisibility"></label>
        </div>
        <div class="group">
          <label class="label-group">
            网格透明度
            <input type="range" v-model.number="meshOpacity" min="0.05" max="1" step="0.05" @input="updateVisibility">
          </label>
        </div>
        <div class="legend">
          <span><i class="swatch" style="background:#e11d48"></i>中心线</span>
          <span><i class="swatch" style="background:#ff2222"></i>截面外壁曲线</span>
        </div>
      </div>

      <el-alert v-if="analysisQuality" title="STP 原生截面测量" :closable="false" type="warning" style="flex-shrink: 0">
        中心线为法向截面外轮廓面积质心轨迹；壁厚为截面内最短距离的周向中位数。
        <div v-for="message in analysisQuality.warnings" :key="message">{{ message }}</div>
      </el-alert>
      <!-- Metrics -->
      <div class="metrics" v-if="infoReady">
        <div class="stats-card">
          <h3>中心线</h3>
          <div class="metric-row"><span class="metric-label">{{ analysisQuality ? '有效测量长' : '长度' }}</span><span class="metric-value">{{ centerlineLength.toFixed(1) }} mm</span></div>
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
          <div class="metric-row"><span class="metric-label">中位数</span><span class="metric-value">{{ thicknessStats.median_mm?.toFixed(3) }} mm</span></div>
          <div class="metric-row"><span class="metric-label">平均值</span><span class="metric-value">{{ thicknessStats.mean_mm?.toFixed(3) }} mm</span></div>
          <div class="metric-row"><span class="metric-label">最小 / 最大</span><span class="metric-value">{{ thicknessStats.min_mm?.toFixed(3) }} / {{ thicknessStats.max_mm?.toFixed(3) }} mm</span></div>
          <div class="metric-row"><span class="metric-label">采样数</span><span class="metric-value">{{ thicknessStats.count }}</span></div>
        </div>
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
        <div class="status-text">{{ statusText }}{{ softwareRendering ? ' · 矢量三维预览' : '' }}</div>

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
          <div class="chart-title-row">
            <div>
              <div class="chart-title">截面周长 (mm)</div>
              <div class="chart-subtitle">按住左键拖动选择异常区间，松开后自动平滑填补</div>
            </div>
            <button
              v-if="lastPerimeterEdit"
              class="chart-tool-btn"
              @click="undoPerimeterSmooth"
            >撤销平滑</button>
          </div>
          <canvas
            ref="perimeterChartRef"
            class="perimeter-chart-canvas"
            @mousedown="onPerimeterChartMouseDown"
            @mousemove="onPerimeterChartMouseMove"
            @mouseup="onPerimeterChartMouseUp"
            @mouseleave="onPerimeterChartMouseLeave"
          ></canvas>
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
import { SVGRenderer } from 'three/examples/jsm/renderers/SVGRenderer.js'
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
const dbListExpanded = ref(false)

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
const visibleSortedTubes = computed(() => {
  const full = sortedTubes.value || []
  return dbListExpanded.value ? full : full.slice(0, 2)
})

// Results
const infoReady = ref(false)
const fileName = ref('')
const centerlineLength = ref(0)
const analysisQuality = ref(null)
const softwareRendering = ref(false)
const sectionsFull = ref([])
const thicknessStats = ref(null)
const hoveredSectionIdx = ref(-1)
const sectionTableExpanded = ref(false)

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
const perimeterSelection = ref(null)
const lastPerimeterEdit = ref(null)
let perimeterDrag = null

// ── Manual wall-thickness segmentation ──
// We use N segments (1..4) with 2*(N-1) movable boundaries between
// stable thickness zones; transitions linearly interpolate.
const manualSegmentCount = ref(2)
const manualThicknesses = ref([])
const manualBoundaries = ref([])
const sliderTrackRef = ref(null)
const draggingIdx = ref(-1)
const segPalette = ['#1478ff', '#5fb8b0', '#ffa726', '#ef5350']

// File input ref
const fileInputRef = ref(null)

// Three.js
const viewportRef = ref(null)
let animationFrame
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

// ── Manual segmentation: helpers + computed ──
function hexAlpha(hex, a) {
  const r = parseInt(hex.slice(1, 3), 16)
  const g = parseInt(hex.slice(3, 5), 16)
  const b = parseInt(hex.slice(5, 7), 16)
  return `rgba(${r},${g},${b},${a})`
}
function segColor(i) { return segPalette[i % segPalette.length] }

// Per-segment lengths derived from the absolute boundary positions.
// The sequence is L1, TL1, L2, TL2, …, L_N where:
//   L_k  = length of the k-th stable wall-thickness zone
//   TL_k = length of the k-th transition zone (between stable k and k+1)
// Boundary p (0-based) marks the end of sequence item p, so item p spans
// [b[p-1] … b[p]] (with 0 as the implicit first start and L as the last end).
const segmentLengths = computed(() => {
  const L = centerlineLength.value || 0
  const N = manualSegmentCount.value
  const b = manualBoundaries.value
  const count = 2 * N - 1
  const items = []
  for (let p = 0; p < count; p++) {
    const start = p > 0 ? (b[p - 1] ?? 0) : 0
    const end = p < count - 1 ? (b[p] ?? L) : L
    const isTransition = p % 2 === 1
    const label = isTransition ? `TL${(p - 1) / 2 + 1}` : `L${p / 2 + 1}`
    items.push({ label, isTransition, length: Math.max(0, end - start) })
  }
  return items
})

// Edit a single segment length. Changing a length shifts the boundaries that
// follow it so the entered value is honoured and the remainder is absorbed by
// the final stable segment (keeping the total equal to the centerline length).
function updateSegmentLength(p, v) {
  const newLen = parseFloat(v)
  if (!Number.isFinite(newLen) || newLen < 0) return
  const L = centerlineLength.value || 0
  const N = manualSegmentCount.value
  const count = 2 * N - 1
  const b = [...manualBoundaries.value]
  if (!b.length) return
  const EPS = 0.1
  if (p >= count - 1) {
    // Last stable segment: move the final boundary so the remainder = newLen.
    const last = b.length - 1
    const lo = last > 0 ? b[last - 1] + EPS : EPS
    b[last] = Math.min(L - EPS, Math.max(lo, L - newLen))
    manualBoundaries.value = b
    return
  }
  const start = p > 0 ? b[p - 1] : 0
  const oldEnd = b[p]
  let delta = (start + newLen) - oldEnd
  const minDelta = (start + EPS) - oldEnd
  const maxDelta = (L - EPS) - b[b.length - 1]
  delta = Math.max(minDelta, Math.min(maxDelta, delta))
  for (let i = p; i < b.length; i++) b[i] += delta
  manualBoundaries.value = b
}

const zoneRanges = computed(() => {
  const L = centerlineLength.value || 0
  const N = manualSegmentCount.value
  const b = manualBoundaries.value
  const zones = []
  if (N === 1) {
    zones.push({ start: 0, end: L, isTransition: false, color: hexAlpha(segPalette[0], 0.2) })
    return zones
  }
  for (let k = 0; k < N; k++) {
    const stableStart = k === 0 ? 0 : (b[2 * k - 1] ?? 0)
    const stableEnd = k === N - 1 ? L : (b[2 * k] ?? L)
    zones.push({
      start: stableStart,
      end: stableEnd,
      isTransition: false,
      color: hexAlpha(segPalette[k], 0.22),
    })
    if (k < N - 1) {
      zones.push({
        start: b[2 * k] ?? 0,
        end: b[2 * k + 1] ?? L,
        isTransition: true,
        color: '#e4e7ed',
      })
    }
  }
  return zones
})

function manualThicknessAt(x) {
  const L = centerlineLength.value
  const N = manualSegmentCount.value
  const b = manualBoundaries.value
  const T = manualThicknesses.value
  if (!T.length) return 0
  if (N === 1) return T[0]
  for (let k = 0; k < N; k++) {
    const stableStart = k === 0 ? 0 : b[2 * k - 1]
    const stableEnd = k === N - 1 ? L : b[2 * k]
    if (x >= stableStart && x <= stableEnd) return T[k]
    if (k < N - 1) {
      const ts = b[2 * k], te = b[2 * k + 1]
      if (x > ts && x < te) {
        const w = te - ts
        const r = w > 0 ? (x - ts) / w : 0
        return T[k] + (T[k + 1] - T[k]) * r
      }
    }
  }
  return T[N - 1]
}

function hasManualConfirmedCurve() {
  const n = manualSegmentCount.value
  return (
    n >= 1 &&
    manualThicknesses.value.length === n &&
    manualThicknesses.value.every(v => Number.isFinite(Number(v)))
  )
}

function sectionThicknessForDisplay(sec) {
  if (!sec) return null
  if (!hasManualConfirmedCurve()) return sec.wall_thickness ?? null
  const L = centerlineLength.value || 0
  const s = Number(sec.cumulative_length || 0)
  const x = Math.max(0, Math.min(L, s))
  const t = manualThicknessAt(x)
  return Number.isFinite(t) ? t : (sec.wall_thickness ?? null)
}

function setSegmentCount(n) {
  const L = centerlineLength.value || 1
  manualSegmentCount.value = n
  // Evenly distribute boundaries across the centerline. We split the
  // pipe into 2N-1 equal slots so stable zones and transitions get equal width.
  const slotCount = 2 * n - 1
  const slot = L / slotCount
  const b = []
  for (let k = 0; k < n - 1; k++) {
    b.push((2 * k + 1) * slot)
    b.push((2 * k + 2) * slot)
  }
  manualBoundaries.value = b

  // Pre-fill thicknesses from analysis median, preserving any
  // user-edited values from a previous segment count.
  const fallback = Number(((thicknessStats.value?.median_mm) ?? 1.0).toFixed(2))
  const old = manualThicknesses.value
  manualThicknesses.value = Array.from({ length: n }, (_, i) =>
    (old && old[i] != null && Number.isFinite(old[i])) ? old[i] : fallback
  )
}

function updateThickness(i, v) {
  const num = parseFloat(v)
  if (!Number.isFinite(num) || num < 0) return
  const arr = [...manualThicknesses.value]
  arr[i] = num
  manualThicknesses.value = arr
}

function updateBoundary(i, v) {
  const num = parseFloat(v)
  if (!Number.isFinite(num)) return
  const L = centerlineLength.value
  const b = [...manualBoundaries.value]
  const lo = i > 0 ? b[i - 1] + 0.1 : 0
  const hi = i < b.length - 1 ? b[i + 1] - 0.1 : L
  b[i] = Math.min(hi, Math.max(lo, num))
  manualBoundaries.value = b
}

function startDrag(i, evt) {
  draggingIdx.value = i
  evt.preventDefault()
  window.addEventListener('mousemove', onDragMove)
  window.addEventListener('mouseup', endDrag)
}
function onDragMove(evt) {
  if (draggingIdx.value < 0 || !sliderTrackRef.value) return
  const rect = sliderTrackRef.value.getBoundingClientRect()
  const t = (evt.clientX - rect.left) / Math.max(1, rect.width)
  const pos = Math.max(0, Math.min(1, t)) * centerlineLength.value
  updateBoundary(draggingIdx.value, pos)
}
function endDrag() {
  draggingIdx.value = -1
  window.removeEventListener('mousemove', onDragMove)
  window.removeEventListener('mouseup', endDrag)
}
function onTrackMouseDown(evt) {
  if (!sliderTrackRef.value || !manualBoundaries.value.length) return
  const rect = sliderTrackRef.value.getBoundingClientRect()
  const t = (evt.clientX - rect.left) / Math.max(1, rect.width)
  const pos = Math.max(0, Math.min(1, t)) * centerlineLength.value
  let nearest = 0, dist = Infinity
  manualBoundaries.value.forEach((b, i) => {
    const d = Math.abs(b - pos)
    if (d < dist) { dist = d; nearest = i }
  })
  updateBoundary(nearest, pos)
  // Begin drag from the same handle so user can keep dragging without lifting.
  startDrag(nearest, evt)
}

function updateManualOverlay() {
  if (!thickChart || !sectionsFull.value.length) return
  const valid = sectionsFull.value.filter(s => s.wall_thickness != null)
  if (!valid.length) return
  const overlay = valid.map(s => manualThicknessAt(s.cumulative_length || 0))
  const existing = thickChart.data.datasets.findIndex(d => d._role === 'manual')
  const meta = {
    _role: 'manual',
    label: '用户分段',
    data: overlay,
    borderColor: '#3366ff',
    backgroundColor: 'rgba(51, 102, 255, 0.06)',
    borderWidth: 2.2,
    borderDash: [6, 4],
    pointRadius: 0,
    fill: false,
    tension: 0,
  }
  if (existing >= 0) {
    thickChart.data.datasets[existing] = meta
  } else {
    thickChart.data.datasets.push(meta)
  }
  thickChart.update('none')
}

function buildManualSegmentsPayload() {
  const final_curve = (sectionsFull.value || []).map(sec => ({
    s: Number(sec.cumulative_length || 0),
    wall_thickness: sectionThicknessForDisplay(sec),
  }))
  const perimeter_curve = (sectionsFull.value || []).map(sec => ({
    s: Number(sec.cumulative_length || 0),
    perimeter: Number(sec.perimeter || 0),
    wall_thickness: sectionThicknessForDisplay(sec),
  }))
  return {
    count: manualSegmentCount.value,
    thicknesses: [...manualThicknesses.value],
    boundaries: [...manualBoundaries.value],
    centerline_length_mm: centerlineLength.value,
    final_curve,
    perimeter_curve,
    perimeter_edited: Boolean(lastPerimeterEdit.value),
  }
}

// ── Three.js Init ──
function initScene() {
  if (!viewportRef.value) return

  scene = new THREE.Scene()
  scene.background = new THREE.Color(0xf0f2f5)

  camera = new THREE.PerspectiveCamera(45, 1, 0.1, 100000)
  camera.position.set(200, 150, 200)

  try { renderer = new THREE.WebGLRenderer({ antialias: true }) }
  catch { softwareRendering.value = true; renderer = new SVGRenderer() }
  renderer.setPixelRatio?.(Math.min(window.devicePixelRatio, 2))
  viewportRef.value.appendChild(renderer.domElement)

  controls = new OrbitControls(camera, renderer.domElement)
  controls.enableDamping = !softwareRendering.value
  if (softwareRendering.value) controls.addEventListener('change', renderSoftware)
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
  if (!softwareRendering.value) scene.add(grid)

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
      renderSoftware()
    }
  })
  resizeObserver.observe(viewportRef.value)

  if (softwareRendering.value) renderSoftware()
  else animate()
}

function onResize() {
  if (!viewportRef.value || !renderer) return
  const w = viewportRef.value.clientWidth
  const h = viewportRef.value.clientHeight
  if (w > 0 && h > 0) {
    camera.aspect = w / h
    camera.updateProjectionMatrix()
    renderer.setSize(w, h)
    renderSoftware()
  }
}

function renderSoftware() {
  if (!softwareRendering.value) return
  cancelAnimationFrame(animationFrame)
  animationFrame = requestAnimationFrame(() => renderer?.render(scene, camera))
}

function animate() {
  animationFrame = requestAnimationFrame(animate)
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
  analysisQuality.value = null
  hoveredSectionIdx.value = -1
  sectionTableExpanded.value = false
  manualSegmentCount.value = 2
  manualThicknesses.value = []
  manualBoundaries.value = []
  draggingIdx.value = -1
  perimeterSelection.value = null
  lastPerimeterEdit.value = null
  perimeterDrag = null
  csPanelVisible.value = false
  csIdx.value = -1
  csInfoText.value = ''
  selectedFile.value = null
  statusText.value = '就绪'
  progressPct.value = 0
  progressMsg.value = ''
  selectedDbId.value = null
  dbListExpanded.value = false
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

  const Material = softwareRendering.value ? THREE.MeshBasicMaterial : THREE.MeshStandardMaterial
  const material = new Material({
    color: 0x9da7b2, ...(softwareRendering.value ? {} : { roughness: 0.72, metalness: 0.1 }),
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

  const lineMat = new THREE.LineBasicMaterial({ color: 0xe11d48, depthTest: false })
  const line = new THREE.Line(g, lineMat)
  centerObj.add(line)

  const ptsMat = new THREE.PointsMaterial({ color: 0xe11d48, size: 2, sizeAttenuation: false, depthTest: false })
  centerObj.add(new THREE.Points(g.clone(), ptsMat))

  centerObj.children.forEach(c => { c.renderOrder = 100 })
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
  renderSoftware()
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
    centerlineLength.value = d.centerline_length || d.actual_z_length || 0
    sectionsFull.value = d.sections_full || []
    thicknessStats.value = d.thickness_stats || null
    analysisQuality.value = d.analysis_quality || null

    // Stash any previously-saved manual segmentation so the watcher on
    // ``infoReady`` re-applies it after the chart is built.
    const ms = d.manual_segments
    if (ms && Array.isArray(ms.thicknesses) && Array.isArray(ms.boundaries)) {
      manualSegmentCount.value = Number(ms.count) || ms.thicknesses.length || 2
      manualThicknesses.value = ms.thicknesses.map(Number)
      manualBoundaries.value = ms.boundaries.map(Number)
      lastPerimeterEdit.value = ms.perimeter_edited ? { restored: true } : null
    } else {
      lastPerimeterEdit.value = null
    }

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
  const datasets = [{
    data: dataVals,
    borderColor: '#1478ff',
    backgroundColor: 'rgba(20,120,255,0.1)',
    borderWidth: 1.5,
    pointRadius: 0,
    pointHoverRadius: 4,
    pointHoverBackgroundColor: '#ffdd00',
    fill: true,
    tension: 0.2,
  }]
  const selectionData = buildPerimeterSelectionDataset()
  if (selectionData) datasets.push(selectionData)

  perimChart = new Chart(perimeterChartRef.value, {
    type: 'line',
    data: { labels, datasets },
    options: {
      ...chartDefaults, interaction: { mode: 'index', intersect: false },
      onHover: (event, elements) => { if (elements.length > 0) { highlightSection(elements[0].index); onSectionHover(elements[0].index) } else { hideHighlight(); onSectionHover(-1) } },
      onClick: (event, elements) => { if (elements.length > 0) onSectionClick(elements[0].index) },
      scales: { ...chartDefaults.scales, x: { ...chartDefaults.scales.x, title: { display: true, text: '累计长度 (mm)', color: '#909399' } }, y: { ...chartDefaults.scales.y, title: { display: true, text: '周长 (mm)', color: '#909399' } } },
    },
  })
}

function buildPerimeterSelectionDataset() {
  if (!perimeterSelection.value || !sectionsFull.value.length) return null
  const start = Math.max(0, Math.min(perimeterSelection.value.start, perimeterSelection.value.end))
  const end = Math.min(sectionsFull.value.length - 1, Math.max(perimeterSelection.value.start, perimeterSelection.value.end))
  const data = sectionsFull.value.map((sec, idx) => (
    idx >= start && idx <= end ? (sec.perimeter || 0) : null
  ))
  return {
    _role: 'perimeterSelection',
    data,
    borderColor: '#ff9800',
    backgroundColor: 'rgba(255, 152, 0, 0.22)',
    borderWidth: 2,
    pointRadius: 0,
    fill: true,
    tension: 0.2,
    spanGaps: false,
  }
}

function refreshPerimeterChart() {
  if (!perimChart) return
  perimChart.data.labels = sectionsFull.value.map(s => s.cumulative_length?.toFixed(0) || '')
  perimChart.data.datasets[0].data = sectionsFull.value.map(s => s.perimeter || 0)
  const existing = perimChart.data.datasets.findIndex(d => d._role === 'perimeterSelection')
  const selectionDataset = buildPerimeterSelectionDataset()
  if (selectionDataset) {
    if (existing >= 0) perimChart.data.datasets[existing] = selectionDataset
    else perimChart.data.datasets.push(selectionDataset)
  } else if (existing >= 0) {
    perimChart.data.datasets.splice(existing, 1)
  }
  perimChart.update('none')
}

function perimeterIndexFromEvent(evt) {
  if (!perimChart || !perimChart.chartArea || !sectionsFull.value.length) return -1
  const canvas = perimeterChartRef.value
  if (!canvas) return -1
  const rect = canvas.getBoundingClientRect()
  const x = evt.clientX - rect.left
  const { left, right } = perimChart.chartArea
  const t = Math.max(0, Math.min(1, (x - left) / Math.max(1, right - left)))
  return Math.max(0, Math.min(sectionsFull.value.length - 1, Math.round(t * (sectionsFull.value.length - 1))))
}

function onPerimeterChartMouseDown(evt) {
  if (!sectionsFull.value.length || !perimChart) return
  const idx = perimeterIndexFromEvent(evt)
  if (idx < 0) return
  perimeterDrag = { startIdx: idx, currentIdx: idx, startX: evt.clientX, startY: evt.clientY, active: true }
  perimeterSelection.value = { start: idx, end: idx }
  refreshPerimeterChart()
  evt.preventDefault()
}

function onPerimeterChartMouseMove(evt) {
  if (!perimeterDrag?.active) return
  const idx = perimeterIndexFromEvent(evt)
  if (idx < 0) return
  perimeterDrag.currentIdx = idx
  perimeterSelection.value = { start: perimeterDrag.startIdx, end: idx }
  refreshPerimeterChart()
}

function onPerimeterChartMouseUp(evt) {
  if (!perimeterDrag?.active) return
  const dx = Math.abs(evt.clientX - perimeterDrag.startX)
  const dy = Math.abs(evt.clientY - perimeterDrag.startY)
  const start = Math.min(perimeterDrag.startIdx, perimeterDrag.currentIdx)
  const end = Math.max(perimeterDrag.startIdx, perimeterDrag.currentIdx)
  perimeterDrag = null
  if ((dx + dy) < 6 || end <= start) {
    perimeterSelection.value = null
    refreshPerimeterChart()
    return
  }
  smoothPerimeterRange(start, end)
}

function onPerimeterChartMouseLeave(evt) {
  if (perimeterDrag?.active) {
    onPerimeterChartMouseUp(evt)
  }
}

function smoothPerimeterRange(start, end) {
  const n = sectionsFull.value.length
  const left = Math.max(0, start - 1)
  const right = Math.min(n - 1, end + 1)
  if (left >= start || right <= end || left === right) {
    perimeterSelection.value = null
    refreshPerimeterChart()
    ElMessage.warning('请选择中间区间，平滑段前后都需要保留参考数据')
    return
  }

  const before = sectionsFull.value.map(sec => Number(sec.perimeter || 0))
  const xs = sectionsFull.value.map(sec => Number(sec.cumulative_length || 0))
  const ys = [...before]
  const x0 = xs[left]
  const x1 = xs[right]
  const y0 = ys[left]
  const y1 = ys[right]
  const m0 = estimatePerimeterSlope(left, -1, xs, ys)
  const m1 = estimatePerimeterSlope(right, 1, xs, ys)

  const updated = sectionsFull.value.map((sec, idx) => {
    if (idx < start || idx > end) return sec
    const t = (xs[idx] - x0) / Math.max(1e-9, x1 - x0)
    const y = cubicHermite(t, x1 - x0, y0, y1, m0, m1)
    return { ...sec, perimeter: Number(y.toFixed(4)) }
  })

  sectionsFull.value = updated
  lastPerimeterEdit.value = {
    start,
    end,
    before,
    rangeText: `${xs[start].toFixed(1)} - ${xs[end].toFixed(1)} mm`,
  }
  perimeterSelection.value = null
  refreshPerimeterChart()
  hideHighlight()
  ElMessage.success(`已平滑修复 ${lastPerimeterEdit.value.rangeText} 的截面周长`)
}

function estimatePerimeterSlope(anchorIdx, direction, xs, ys) {
  const j = anchorIdx + direction * 3
  const k = Math.max(0, Math.min(xs.length - 1, j))
  if (k === anchorIdx) return 0
  return (ys[anchorIdx] - ys[k]) / Math.max(1e-9, xs[anchorIdx] - xs[k])
}

function cubicHermite(t, dx, y0, y1, m0, m1) {
  const tt = Math.max(0, Math.min(1, t))
  const h00 = 2 * tt ** 3 - 3 * tt ** 2 + 1
  const h10 = tt ** 3 - 2 * tt ** 2 + tt
  const h01 = -2 * tt ** 3 + 3 * tt ** 2
  const h11 = tt ** 3 - tt ** 2
  return h00 * y0 + h10 * dx * m0 + h01 * y1 + h11 * dx * m1
}

function undoPerimeterSmooth() {
  const edit = lastPerimeterEdit.value
  if (!edit?.before || edit.before.length !== sectionsFull.value.length) {
    ElMessage.warning('没有可撤销的周长平滑操作')
    return
  }
  sectionsFull.value = sectionsFull.value.map((sec, idx) => ({
    ...sec,
    perimeter: edit.before[idx],
  }))
  lastPerimeterEdit.value = null
  perimeterSelection.value = null
  refreshPerimeterChart()
  ElMessage.success('已撤销上次截面周长平滑')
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
  // Re-paint the user-confirmed overlay on top of the freshly built chart.
  nextTick(() => updateManualOverlay())
}

// ── Cross-section panel ──
function onSectionHover(idx) {
  renderSoftware()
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
  renderSoftware()
  const sec = sectionsFull.value[idx]
  if (!sec) return
  csIdx.value = idx
  const t = sec.wall_thickness
  csInfoText.value = `周长: ${sec.perimeter?.toFixed(3) || 0} mm${t != null ? ' | 壁厚: ' + t.toFixed(3) + ' mm' : ''} | D=P/π: ${(sec.perimeter / Math.PI).toFixed(3)} mm | 累计长度: ${sec.cumulative_length?.toFixed(1) || 0} mm`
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
    const outerPoint = outer.reduce((best, p) => p[0]*dirX+p[1]*dirY > best[0]*dirX+best[1]*dirY ? p : best)
    let nearest = null, distance = Infinity
    inner.forEach((a, i) => {
      const b = inner[(i + 1) % inner.length], dx = b[0]-a[0], dy = b[1]-a[1]
      const ratio = Math.max(0, Math.min(1, ((outerPoint[0]-a[0])*dx+(outerPoint[1]-a[1])*dy) / (dx*dx+dy*dy || 1)))
      const p = [a[0]+ratio*dx, a[1]+ratio*dy], d = Math.hypot(p[0]-outerPoint[0], p[1]-outerPoint[1])
      if (d < distance) { distance = d; nearest = p }
    })
    if (nearest) {
      const [sx1, sy1] = toScreen(nearest)
      const [sx2, sy2] = toScreen(outerPoint)
      ctx.strokeStyle = '#1478ff'
      ctx.lineWidth = 1.5
      ctx.setLineDash([4, 3])
      ctx.beginPath(); ctx.moveTo(sx1, sy1); ctx.lineTo(sx2, sy2); ctx.stroke()
      ctx.setLineDash([])
      ctx.fillStyle = '#1478ff'
      ctx.font = '11px sans-serif'
      const label = `局部壁厚 ${distance.toFixed(3)} mm`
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
    centerlineLength.value = res.data.centerline_length || res.data.actual_z_length || 0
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

    const res = await ppApi.saveTube(sessionId.value, displayName, buildManualSegmentsPayload())
    if (res.data && res.data.success) {
      ElMessage.success('保存成功')
      await loadTubes()
    } else {
      ElMessage.error((res.data && res.data.message) || '保存失败')
    }
  } catch (e) {
    const serverMsg = e?.response?.data?.message
    console.error('[saveTube] failed', e?.response?.status, e?.response?.data, e)
    ElMessage.error(serverMsg ? `保存失败：${serverMsg}` : `保存失败：${e?.message || '网络错误'}`)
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
  cancelAnimationFrame(animationFrame)
  if (renderer) { renderer.dispose?.(); renderer.forceContextLoss?.() }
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

// Whenever analysis becomes available (fresh upload OR DB load), seed
// the manual panel. If we already restored manual_segments from the DB
// they are preserved; otherwise we fall back to an even 2-segment split
// using the analyzed median thickness.
watch(infoReady, (ready) => {
  if (ready) {
    const n = manualSegmentCount.value || 2
    const expectedBoundaries = Math.max(0, 2 * (n - 1))
    const sized = manualBoundaries.value.length === expectedBoundaries
      && manualThicknesses.value.length === n
    if (!sized) {
      setSegmentCount(n)
    }
    nextTick(() => updateManualOverlay())
  } else {
    manualSegmentCount.value = 2
    manualThicknesses.value = []
    manualBoundaries.value = []
  }
})

// Live overlay: refresh the dashed "user-confirmed" line in the thickness
// chart whenever the segmentation panel changes.
watch(
  [manualSegmentCount, manualThicknesses, manualBoundaries],
  () => updateManualOverlay(),
  { deep: true }
)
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
.display-settings {
  margin-top: 10px;
  padding: 10px;
  border: 1px solid #e4e7ed;
  border-radius: 8px;
  background: #fafbfc;
  display: grid;
  gap: 8px;
}
.display-settings-title {
  font-size: 12px;
  font-weight: 700;
  color: #303133;
  letter-spacing: 0.4px;
}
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
.db-panel {
  margin-top: 8px;
  padding: 10px;
  border: 1px solid #e4e7ed;
  border-radius: 8px;
  background: #fafbfc;
  display: grid;
  gap: 8px;
}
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
.db-list-head {
  margin-top: 6px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.db-list-title {
  font-size: 12px;
  font-weight: 700;
  color: #606266;
}
.db-list-toggle {
  height: 24px;
  padding: 0 8px;
  border: 1px solid #dcdfe6;
  border-radius: 5px;
  background: #fff;
  color: #606266;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}
.db-list-toggle:hover { background: #f5f7fa; }
.db-list {
  margin-top: 4px;
  max-height: 158px;
  overflow-y: auto;
  border: 1px solid #e4e7ed;
  border-radius: 6px;
  background: #fff;
}
.db-list.expanded { max-height: 390px; }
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
.table-section {
  box-sizing: border-box;
  width: 100%;
  min-width: 0;
  display: grid;
  gap: 6px;
  margin-top: 4px;
  padding: 8px;
  border: 1px solid #e4e7ed;
  border-radius: 8px;
  background: #fafbfc;
}
.table-title-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; min-width: 0; }
.table-title { font-size: 12px; color: #606266; font-weight: 700; padding: 2px 0; }
.table-toggle-btn {
  flex-shrink: 0;
  white-space: nowrap;
  height: 24px;
  padding: 0 8px;
  border: 1px solid #dcdfe6;
  border-radius: 5px;
  background: #fff;
  color: #606266;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}
.table-toggle-btn:hover { background: #f0f2f5; }
.table-scroll {
  width: 100%;
  min-width: 0;
  max-height: 300px;
  overflow-y: auto;
  overflow-x: auto;
  border: 1px solid #ebeef5;
  border-radius: 6px;
  background: #fff;
}
.data-table { width: 100%; border-collapse: collapse; font-size: 11px; color: #606266; table-layout: fixed; }
.data-table th { text-align: right; padding: 5px 6px; color: #909399; font-weight: 500; border-bottom: 1px solid #e4e7ed; position: sticky; top: 0; background: #fff; z-index: 1; }
.data-table td { text-align: right; padding: 5px 6px; }
.data-table th,
.data-table td { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.data-table th:nth-child(1),
.data-table td:nth-child(1) {
  width: 18%;
  text-align: center;
  overflow: visible;
  text-overflow: clip;
}
.data-table th:nth-child(2),
.data-table td:nth-child(2) { width: 29%; }
.data-table th:nth-child(2) {
  white-space: normal;
  line-height: 1.15;
  overflow: visible;
  text-overflow: clip;
}
.data-table th:nth-child(3),
.data-table td:nth-child(3) { width: 29%; }
.data-table th:nth-child(4),
.data-table td:nth-child(4) { width: 24%; }
.data-table tbody tr { border-bottom: 1px solid #f0f2f5; cursor: pointer; }
.data-table tbody tr:hover { background: rgba(64,158,255,0.05); }
.data-table tbody tr.hovered { background: rgba(230,162,60,0.12); }
.table-hint { font-size: 10px; color: #909399; text-align: center; padding: 2px 0; }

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

/* ═══════════ 壁厚分段确认 ═══════════ */
.manual-panel {
  margin-top: 10px;
  padding: 10px;
  border: 1px solid #e4e7ed;
  border-radius: 8px;
  background: #fafbfc;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.manual-title {
  font-size: 12px;
  font-weight: 700;
  color: #303133;
  letter-spacing: 0.4px;
}
.manual-row {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.manual-label {
  font-size: 11px;
  color: #909399;
  font-weight: 600;
}
.seg-choice { display: flex; gap: 4px; }
.seg-btn {
  flex: 1;
  height: 26px;
  font-size: 11px;
  border: 1px solid #dcdfe6;
  border-radius: 5px;
  background: #fff;
  color: #606266;
  cursor: pointer;
  font-weight: 600;
}
.seg-btn:hover { background: #f0f2f5; }
.seg-btn.active {
  background: #409eff;
  border-color: #409eff;
  color: #fff;
}

.thk-inputs {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(96px, 1fr));
  gap: 6px;
}
.thk-input-block {
  display: flex;
  align-items: center;
  gap: 4px;
  background: #fff;
  border: 1px solid #dcdfe6;
  border-radius: 5px;
  padding: 2px;
}
.thk-tag {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 24px;
  height: 22px;
  border-radius: 4px;
  color: #fff;
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.4px;
}
.thk-input {
  flex: 1;
  min-width: 0;
  height: 22px;
  border: none;
  outline: none;
  font-size: 12px;
  text-align: right;
  padding-right: 4px;
  background: transparent;
  color: #303133;
}

.slider-block { display: flex; flex-direction: column; gap: 8px; }
.slider-track {
  position: relative;
  height: 22px;
  border-radius: 11px;
  background: #ecedef;
  overflow: visible;
  cursor: pointer;
}
.slider-zone {
  position: absolute;
  top: 0;
  bottom: 0;
  pointer-events: none;
}
.slider-zone:first-child { border-radius: 11px 0 0 11px; }
.slider-zone:last-child { border-radius: 0 11px 11px 0; }
.slider-zone.transition {
  background: repeating-linear-gradient(
    45deg,
    #e8e8e8 0 4px,
    #f4f4f4 4px 8px
  ) !important;
}
.slider-thumb {
  position: absolute;
  top: 50%;
  width: 14px;
  height: 26px;
  border-radius: 4px;
  background: #fff;
  border: 2px solid #3366ff;
  transform: translate(-50%, -50%);
  cursor: ew-resize;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.18);
  transition: box-shadow 0.15s;
  z-index: 2;
}
.slider-thumb:hover,
.slider-thumb.dragging {
  box-shadow: 0 0 0 4px rgba(51, 102, 255, 0.18);
}

.boundary-inputs {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px;
}
.boundary-input-block {
  display: flex;
  align-items: center;
  gap: 4px;
  background: #fff;
  border: 1px solid #dcdfe6;
  border-radius: 5px;
  padding: 2px 4px;
}
.bd-label { font-size: 10px; color: #303133; font-weight: 700; min-width: 30px; }
.bd-label.transition { color: #909399; font-weight: 600; }
.bd-input {
  flex: 1;
  min-width: 0;
  height: 20px;
  border: none;
  outline: none;
  font-size: 11px;
  text-align: right;
  background: transparent;
  color: #303133;
}
.slider-empty {
  font-size: 11px;
  color: #909399;
  padding: 6px 8px;
  background: #fff;
  border: 1px dashed #dcdfe6;
  border-radius: 5px;
  text-align: center;
}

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
.chart-title-row {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 8px;
  margin-bottom: 4px;
}
.chart-title { font-size: 11px; color: #606266; font-weight: 600; }
.chart-subtitle {
  margin-top: 2px;
  font-size: 10px;
  color: #909399;
  line-height: 1.2;
}
.chart-tool-btn {
  flex-shrink: 0;
  height: 24px;
  padding: 0 8px;
  border: 1px solid #dcdfe6;
  border-radius: 5px;
  background: #fff;
  color: #606266;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}
.chart-tool-btn:hover {
  color: #409eff;
  border-color: #409eff;
  background: rgba(64, 158, 255, 0.06);
}
.perimeter-chart-canvas { cursor: crosshair; }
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
