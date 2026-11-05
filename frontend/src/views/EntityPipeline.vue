<template>
  <div class="page-container entity-pipeline">
    <div class="page-head">
      <div>
        <div class="page-title">一体化流水线</div>
        <p class="page-desc">
          选一个管件，从头到尾看一遍默认流程：实测型线 → 工艺路线 → 派生物 → 4 面实体。
          运行只补缺失的格子（已有产物按缓存复核，不强制重算）。
        </p>
      </div>
      <div class="head-actions">
        <el-select
          v-model="currentPart"
          placeholder="选择管件"
          filterable
          style="width: 220px"
          :disabled="running"
          @change="loadFlow"
        >
          <el-option v-for="p in parts" :key="p.name" :label="p.name" :value="p.name" />
        </el-select>
        <el-button :loading="loading" :disabled="running" @click="loadFlow">刷新</el-button>
        <el-button type="primary" :loading="starting" :disabled="!currentPart || running" @click="startRun">
          运行（保留缓存，只补缺）
        </el-button>
        <el-button v-if="running" type="danger" plain @click="stopRun">停止</el-button>
      </div>
    </div>

    <el-alert
      v-if="loadError"
      type="error"
      :title="loadError"
      :closable="false"
      show-icon
      class="block-alert"
    />

    <el-row :gutter="12" class="top-row">
      <el-col :xs="24" :md="9">
        <el-card shadow="never" class="page-card">
          <template #header><span class="panel-title">输入与口径</span></template>
          <el-descriptions :column="1" size="small" border>
            <el-descriptions-item label="管件">{{ currentPart || '—' }}</el-descriptions-item>
            <el-descriptions-item label="原始 STEP">{{ sourceName }}</el-descriptions-item>
            <el-descriptions-item label="端部口径">
              <el-tag size="small" :type="flow?.end_treatment === 'v1' ? 'warning' : 'success'">
                {{ flow?.end_treatment || '—' }}
              </el-tag>
              <span v-if="flow?.reference" class="hint">（参考件：外径形腔走口径保形）</span>
            </el-descriptions-item>
            <el-descriptions-item label="测量缓存">
              <span :class="{ missing: !flow?.measured?.exists }">{{ measuredText }}</span>
            </el-descriptions-item>
            <el-descriptions-item label="输出目录">
              <span class="mono">{{ flow?.out_dir || '—' }}</span>
            </el-descriptions-item>
          </el-descriptions>
          <div class="report-links">
            <el-button size="small" :disabled="!flow?.report?.exists" @click="downloadEntry(flow.report)">
              下载件级报告
            </el-button>
            <el-button size="small" :disabled="!flow?.summary?.exists" @click="downloadEntry(flow.summary)">
              下载全部件汇总
            </el-button>
          </div>
        </el-card>
      </el-col>

      <el-col :xs="24" :md="15">
        <el-card shadow="never" class="page-card">
          <template #header>
            <span class="panel-title">默认工艺参数</span>
            <span class="hint">（页面不提供改参，按这些默认值产出）</span>
          </template>
          <div class="param-grid">
            <div class="param-block">
              <div class="param-head">测量</div>
              <div class="param-line">算法 <b>{{ defaults.measurement?.algorithm || 'A' }}</b></div>
              <div class="param-line">站位 <b>{{ defaults.measurement?.station_step_mm }} mm</b></div>
              <div class="param-line">稀疏 step <b>{{ defaults.measurement?.sparse_step_mm }} mm</b></div>
              <div class="param-line">端部口径 <b>{{ defaults.measurement?.end_treatment }}</b></div>
            </div>
            <div class="param-block">
              <div class="param-head">C1 路线（外径形腔默认）</div>
              <div class="param-line">截面采样 <b>{{ defaults.c1?.half_samples }}</b></div>
              <div class="param-line">平滑次数 <b>{{ defaults.c1?.smooth_passes }}</b></div>
              <div class="param-line">外推站位 <b>{{ defaults.c1?.station_step_mm }} mm</b></div>
              <div class="param-line">轮廓 <b>{{ defaults.c1?.contour }}</b></div>
            </div>
            <div class="param-block">
              <div class="param-head">Pipe 路线（其余四类默认）</div>
              <div class="param-line">截面采样 <b>{{ defaults.pipe?.half_points }}</b></div>
              <div class="param-line">拟合截面 <b>{{ defaults.pipe?.max_sections || 'auto' }}</b></div>
              <div class="param-line">分型方向 <b>{{ defaults.pipe?.direction }}</b></div>
              <div class="param-line">导出 STL <b>{{ defaults.pipe?.export_stl ? '是' : '否' }}</b></div>
            </div>
          </div>
          <div class="route-map">
            <span class="hint">默认路线：</span>
            <el-tag
              v-for="row in routeRows"
              :key="row.key"
              size="small"
              :type="row.route === 'c1' ? 'success' : 'primary'"
            >
              {{ row.key }} → {{ row.route }}
            </el-tag>
          </div>
        </el-card>
      </el-col>
    </el-row>

    <el-card shadow="never" class="page-card">
      <template #header>
        <span class="panel-title">工艺路线（默认）</span>
        <span class="hint">（与「工艺参数优化」页同一套路线目录；推荐值按本件几何自动计算）</span>
      </template>
      <template v-if="routePlan">
        <div class="route-rec">
          <el-tag type="success" effect="dark">推荐</el-tag>
          <b>{{ routePlan.recommended_label }}</b>
          <span class="hint">{{ routePlan.reason }}</span>
        </div>
        <div class="design-meta">
          <span>型线长度 {{ routePlan.line_length_mm }} mm</span>
          <span>外径变化率 {{ routePlan.d_change_pct }}%</span>
          <span>最大外径 {{ routePlan.max_diameter_mm }} mm</span>
          <span>最小外径 {{ routePlan.min_diameter_mm }} mm</span>
          <span v-if="routePlan.chosen">
            已登记：{{ routePlan.chosen }}<template v-if="!routePlan.chosen_is_recommended">（与推荐不同）</template>
          </span>
          <span v-else>尚未登记工艺设计（按推荐默认）</span>
        </div>
        <div class="design-status">
          <el-tag
            size="small"
            :type="designState.state === 'registered' ? 'success' : (designState.state === 'infeasible' ? 'warning' : 'info')"
          >
            {{ designStateText }}
          </el-tag>
          <span class="hint">{{ flow?.design_state?.message }}</span>
          <el-button
            v-if="flow && currentPart"
            size="small"
            :loading="designing"
            @click="ensureDesign"
          >
            补算上游设计
          </el-button>
        </div>
        <div v-for="group in routePlan.groups" :key="group.id" class="route-group">
          <div class="route-group-title">
            {{ group.title }}<span class="hint"> · {{ group.subtitle }}</span>
          </div>
          <div class="route-group-items">
            <div
              v-for="item in group.items"
              :key="item.label"
              class="route-item"
              :class="{ 'is-recommended': item.recommended, 'is-chosen': item.chosen }"
            >
              <div class="route-item-label">{{ item.label }}</div>
              <div class="route-item-tags">
                <el-tag v-if="item.recommended" size="small" type="success">推荐</el-tag>
                <el-tag v-if="item.chosen" size="small" type="warning">已登记</el-tag>
                <el-tag v-if="item.feasible === false" size="small" type="info">默认不建议</el-tag>
              </div>
            </div>
          </div>
        </div>
        <div class="design-seg">
          <span class="hint">自由组合：</span>
          <el-tag
            v-for="stepName in routePlan.free_combo"
            :key="stepName"
            size="small"
            type="info"
            class="seg-tag"
          >
            {{ stepName }}
          </el-tag>
          <span class="hint">任意组合，可在「工艺参数优化」页手动选择</span>
        </div>
      </template>
      <el-empty v-else description="无法读取测量数据，未计算推荐路线" :image-size="60" />
    </el-card>

    <el-card shadow="never" class="page-card">
      <template #header>
        <span class="panel-title">流程阶段</span>
        <span class="hint">（上游抽管 / Taper / 扩口来自工艺设计；成型与三类工序按需走）</span>
      </template>
      <el-steps :active="routeActive" align-center finish-status="success">
        <el-step
          v-for="step in routeSteps"
          :key="step.id"
          :title="step.title"
          :description="step.subtitle"
        />
      </el-steps>
      <div class="route-detail">
        <el-tag
          v-for="step in routeSteps"
          :key="step.id"
          size="small"
          :type="step.done ? 'success' : 'info'"
        >
          {{ step.title }}{{ step.done ? ' ✓' : ' · 待生成' }} · {{ step.detail }}
        </el-tag>
      </div>
    </el-card>

    <el-card shadow="never" class="page-card">
      <template #header>
        <span class="panel-title">设计输入与型线 / 壁厚</span>
        <span class="hint">（工艺设计库里的参数、原始分段，以及按 1 mm 站位的型线周长与壁厚曲线）</span>
      </template>
      <el-empty v-if="!design" description="该管件没有登记工艺设计" :image-size="60" />
      <template v-else>
        <div class="design-meta">
          <span>工艺设计 #{{ design.id }}</span>
          <span>{{ design.pp_method || '—' }}</span>
          <span>车种 {{ design.vehicle_spec || '—' }}</span>
          <span>管件号 {{ design.extra?.['管件号'] ?? '—' }}</span>
          <span>站位 {{ design.stations }}</span>
        </div>
        <el-descriptions :column="4" size="small" border class="design-params">
          <el-descriptions-item v-for="row in design.scalars" :key="row.key" :label="row.key">
            {{ row.value }}
          </el-descriptions-item>
        </el-descriptions>
        <div class="chart-row">
          <div class="chart-box">
            <div class="chart-title">
              型线 · 外径周长（mm）
              <span class="hint">长度 {{ designLengthText }}</span>
            </div>
            <svg class="chart" viewBox="0 0 560 180" preserveAspectRatio="none">
              <polyline
                :points="chartPoints(design.curves.s_mm, design.curves.perimeter_mm)"
                fill="none"
                stroke="#409eff"
                stroke-width="1.5"
              />
            </svg>
            <div class="chart-scale">
              <span>min {{ minOf(design.curves.perimeter_mm) }}</span>
              <span>max {{ maxOf(design.curves.perimeter_mm) }}</span>
            </div>
          </div>
          <div class="chart-box">
            <div class="chart-title">
              壁厚（mm）· 设计值 / 修改后
              <span class="hint">min {{ minOf(design.curves.wall_mm) }} / max {{ maxOf(design.curves.wall_mm) }}</span>
            </div>
            <svg class="chart" viewBox="0 0 560 180" preserveAspectRatio="none">
              <polyline
                :points="chartPoints(design.curves.s_mm, design.curves.wall_mm)"
                fill="none"
                stroke="#67c23a"
                stroke-width="1.5"
              />
              <polyline
                :points="chartPoints(design.curves.s_mm, design.curves.wall_modified_mm)"
                fill="none"
                stroke="#e6a23c"
                stroke-width="1.2"
                stroke-dasharray="4 3"
              />
            </svg>
            <div class="chart-scale">
              <span>— 设计壁厚</span>
              <span>- - 修改后壁厚</span>
            </div>
          </div>
        </div>
        <div class="design-seg">
          <span class="hint">原始分段：</span>
          <el-tag
            v-for="(value, key) in design.segments"
            :key="key"
            size="small"
            type="info"
            class="seg-tag"
          >
            {{ key }} = {{ value }}
          </el-tag>
        </div>
      </template>

      <template v-if="profile">
        <el-divider />
        <div class="design-meta">
          <span>实测复核</span>
          <span>{{ profile.station_count }} 站</span>
          <span>中心线 {{ profile.length_mm }} mm</span>
          <span>壁厚 {{ profile.wall.min_mm }}–{{ profile.wall.max_mm }} mm（中位 {{ profile.wall.median_mm }}）</span>
          <span>周长 {{ profile.perimeter.min_mm }}–{{ profile.perimeter.max_mm }} mm</span>
        </div>
        <div class="chart-row">
          <div class="chart-box">
            <div class="chart-title">实测外径周长（mm）</div>
            <svg class="chart" viewBox="0 0 560 180" preserveAspectRatio="none">
              <polyline
                :points="chartPoints(profile.series.s_mm, profile.series.perimeter_mm)"
                fill="none"
                stroke="#909399"
                stroke-width="1.5"
              />
            </svg>
          </div>
          <div class="chart-box">
            <div class="chart-title">实测壁厚（mm）</div>
            <svg class="chart" viewBox="0 0 560 180" preserveAspectRatio="none">
              <polyline
                :points="chartPoints(profile.series.s_mm, profile.series.wall_mm)"
                fill="none"
                stroke="#606266"
                stroke-width="1.5"
              />
            </svg>
          </div>
        </div>
      </template>
    </el-card>

    <el-card shadow="never" class="page-card">
      <template #header>
        <span class="panel-title">5 类模型与产物</span>
        <span class="hint">（每类给出原模型 + 默认路线实体化件；缺失可点「运行」补齐）</span>
      </template>
      <el-table :data="modelRows" size="small" border stripe>
        <el-table-column label="工序 · 模型" min-width="150">
          <template #default="{ row }">
            <div class="model-name">{{ row.op_label }} · {{ row.name }}</div>
            <div class="hint mono">{{ row.key }}</div>
          </template>
        </el-table-column>
        <el-table-column label="默认路线" width="150">
          <template #default="{ row }">
            <el-tag size="small" :type="row.default_route === 'c1' ? 'success' : 'primary'">
              {{ row.route_label }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="关键参数" min-width="200">
          <template #default="{ row }">
            <div class="param-mini">{{ paramText(row) }}</div>
          </template>
        </el-table-column>
        <el-table-column label="原模型" width="120" align="center">
          <template #default="{ row }">
            <el-button
              size="small"
              text
              type="primary"
              :disabled="!row.original?.exists"
              @click="downloadEntry(row.original)"
            >
              {{ row.original?.exists ? '下载 .stp' : '未生成' }}
            </el-button>
          </template>
        </el-table-column>
        <el-table-column label="实体化件" width="120" align="center">
          <template #default="{ row }">
            <el-button
              size="small"
              type="success"
              text
              :disabled="!primaryOutput(row)"
              @click="downloadEntry(primaryOutput(row))"
            >
              {{ primaryOutput(row) ? '下载 .step' : '未生成' }}
            </el-button>
          </template>
        </el-table-column>
        <el-table-column label="指标" min-width="230">
          <template #default="{ row }">
            <template v-if="primaryOutput(row)">
              <div class="metric-line">
                面 {{ primaryOutput(row).faces ?? '—' }} ·
                实体 {{ primaryOutput(row).solids ?? '—' }} ·
                分型边 {{ primaryOutput(row).parting_edges ?? '—' }} ·
                自由边 {{ primaryOutput(row).free_edges ?? '—' }}
              </div>
              <div class="metric-line">
                体积 {{ formatVolume(primaryOutput(row).volume_mm3) }}
                <span v-if="primaryOutput(row).volume_error_pct != null">
                  （{{ formatPct(primaryOutput(row).volume_error_pct) }}）
                </span>
                · {{ primaryOutput(row).valid ? '有效' : '无效' }}
                <span v-if="primaryOutput(row).seconds"> · {{ primaryOutput(row).seconds }}s</span>
              </div>
            </template>
            <span v-else class="hint">暂无产物</span>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card shadow="never" class="page-card">
      <template #header>
        <span class="panel-title">运行状态</span>
        <span v-if="job" class="hint">任务 {{ job.id }} · {{ jobStatusText }}</span>
      </template>
      <el-empty v-if="!job" description="还没有运行任务" :image-size="60" />
      <template v-else>
        <el-progress :percentage="Math.round(job.progress_pct || 0)" :status="progressStatus" />
        <div class="job-meta">
          <span>状态：{{ jobStatusText }}</span>
          <span v-if="job.current_part">当前件：{{ job.current_part }}</span>
          <span v-if="job.counts">
            共 {{ job.counts.total ?? '—' }} 格 · ok {{ job.counts.ok ?? 0 }} · 缓存
            {{ job.counts.cached ?? 0 }} · 失败 {{ job.counts.error ?? 0 }}
          </span>
          <span v-if="job.seconds">{{ job.seconds }}s</span>
        </div>
        <div v-if="jobDesigns.length" class="job-meta">
          <span v-for="item in jobDesigns" :key="item.part">
            上游设计 {{ item.part }}：
            <el-tag size="small" :type="item.state === 'created' ? 'success' : (item.state === 'registered' ? 'info' : 'warning')">
              {{ item.text }}
            </el-tag>
          </span>
        </div>
        <pre v-if="logsText" class="log-box">{{ logsText }}</pre>
      </template>
    </el-card>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import {
  createDesign,
  downloadFile,
  getJob,
  getPartFlow,
  getPartProfile,
  getParts,
  getStatus,
  runPipeline,
  stopPipeline,
} from '@/api/entity'

const loading = ref(false)
const starting = ref(false)
const designing = ref(false)
const loadError = ref('')
const parts = ref([])
const currentPart = ref('')
const flow = ref(null)
const profile = ref(null)
const job = ref(null)
const status = ref({})

let pollTimer = null

const running = computed(() => Boolean(status.value?.running) || job.value?.status === 'running')
const defaults = computed(() => flow.value?.defaults || {})
const design = computed(() => flow.value?.design || null)
const designState = computed(() => flow.value?.design_state || { state: 'missing' })
const designStateText = computed(() => {
  const state = designState.value.state
  if (state === 'registered') return '设计已登记'
  if (state === 'infeasible') return '推荐路线不可行'
  if (state === 'error') return '补算失败'
  return '未登记设计'
})
const routeSteps = computed(() => flow.value?.route_steps || [])
const routePlan = computed(() => flow.value?.route_plan || null)
const routeActive = computed(() => {
  const steps = routeSteps.value
  if (!steps.length) return 0
  const done = steps.filter((step) => step.done).length
  return Math.min(done, steps.length)
})
const designLengthText = computed(() => {
  const s = design.value?.curves?.s_mm || []
  if (!s.length) return '—'
  return `${s[0]}–${s[s.length - 1]} mm`
})

function chartPoints(xs, ys) {
  const width = 560
  const height = 180
  const pad = 8
  const x = xs || []
  const y = ys || []
  const count = Math.min(x.length, y.length)
  if (!count) return ''
  const x0 = x[0]
  const x1 = x[count - 1]
  const spanX = x1 - x0 || 1
  let minY = Infinity
  let maxY = -Infinity
  for (let i = 0; i < count; i += 1) {
    const value = Number(y[i])
    if (!Number.isFinite(value)) continue
    if (value < minY) minY = value
    if (value > maxY) maxY = value
  }
  if (!Number.isFinite(minY) || !Number.isFinite(maxY)) return ''
  const spanY = maxY - minY || 1
  const points = []
  for (let i = 0; i < count; i += 1) {
    const value = Number(y[i])
    if (!Number.isFinite(value)) continue
    const px = pad + ((x[i] - x0) / spanX) * (width - pad * 2)
    const py = height - pad - ((value - minY) / spanY) * (height - pad * 2)
    points.push(`${px.toFixed(1)},${py.toFixed(1)}`)
  }
  return points.join(' ')
}

function minOf(list) {
  const values = (list || []).map(Number).filter(Number.isFinite)
  return values.length ? Math.min(...values).toFixed(2) : '—'
}

function maxOf(list) {
  const values = (list || []).map(Number).filter(Number.isFinite)
  return values.length ? Math.max(...values).toFixed(2) : '—'
}

async function loadProfile() {
  if (!currentPart.value) return
  try {
    profile.value = await getPartProfile(currentPart.value)
  } catch {
    profile.value = null
  }
}

const modelRows = computed(() => flow.value?.models || [])
const routeRows = computed(() =>
  Object.entries(defaults.value?.routes || {}).map(([key, route]) => ({ key, route })),
)
const sourceName = computed(() => flow.value?.source?.file || flow.value?.source?.name || '—')
const measuredText = computed(() => {
  const m = flow.value?.measured
  if (!m) return '—'
  if (!m.exists) return '未生成（运行时会先测量）'
  return `${m.download_name} · ${formatSize(m.size)}`
})
const logsText = computed(() => (job.value?.logs || []).slice(-8).join('\n'))
const jobDesigns = computed(() => {
  const designs = job.value?.designs || {}
  const label = {
    created: '已补算',
    registered: '已登记',
    infeasible: '推荐路线不可行',
    no_measured: '缺测量数据',
    error: '补算失败',
  }
  return Object.entries(designs).map(([part, info]) => ({
    part,
    state: info?.state || '',
    text: `${label[info?.state] || info?.state || '未知'}${info?.route ? ' · ' + info.route : ''}`,
  }))
})
const jobStatusText = computed(() => {
  const map = {
    running: '运行中',
    finished: '已完成',
    failed: '失败',
    stopped: '已停止',
    pending: '排队中',
  }
  return map[job.value?.status] || job.value?.status || '—'
})
const progressStatus = computed(() => {
  if (job.value?.status === 'failed') return 'exception'
  if (job.value?.status === 'finished') return 'success'
  return ''
})

function formatSize(bytes) {
  const n = Number(bytes || 0)
  if (!n) return '0 B'
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

function formatVolume(value) {
  const n = Number(value)
  if (!Number.isFinite(n) || !n) return '—'
  return `${n.toLocaleString('zh-CN', { maximumFractionDigits: 1 })} mm³`
}

function formatPct(value) {
  const n = Number(value)
  if (!Number.isFinite(n)) return '—'
  return `${n > 0 ? '+' : ''}${n.toFixed(3)}%`
}

function paramText(row) {
  const p = row.params || {}
  if (row.default_route === 'c1') {
    return `采样 ${p.half_samples} · 平滑 ${p.smooth_passes} · 站位 ${p.station_step_mm}mm`
  }
  return `采样 ${p.half_points} · 截面 ${p.max_sections || 'auto'} · 方向 ${p.direction_rule}`
}

function primaryOutput(row) {
  const list = row?.outputs || []
  return list.find((item) => item.default) || list[0] || null
}

async function loadStatus() {
  try {
    status.value = await getStatus()
    parts.value = (await getParts()).parts || []
    if (!currentPart.value && parts.value.length) currentPart.value = parts.value[0].name
  } catch (err) {
    loadError.value = err?.response?.data?.message || err?.message || '读取状态失败'
  }
}

async function loadFlow() {
  if (!currentPart.value) return
  loading.value = true
  loadError.value = ''
  try {
    flow.value = await getPartFlow(currentPart.value)
    loadProfile()
  } catch (err) {
    flow.value = null
    loadError.value = err?.response?.data?.message || err?.message || '读取该件流程失败'
  } finally {
    loading.value = false
  }
}

async function downloadEntry(entry) {
  if (!entry?.exists || !entry?.rel_path) {
    ElMessage.warning('该文件尚未生成')
    return
  }
  try {
    await downloadFile(entry.rel_path, entry.download_name)
  } catch (err) {
    ElMessage.error(err?.response?.data?.message || '下载失败')
  }
}

async function ensureDesign() {
  if (!currentPart.value) return
  designing.value = true
  try {
    const data = await createDesign(currentPart.value)
    if (data.state === 'created' || data.state === 'registered') {
      ElMessage.success(data.message || '工艺设计已就绪')
    } else if (data.state === 'infeasible') {
      ElMessage.warning(data.message || '推荐路线按默认参数不可行')
    } else {
      ElMessage.error(data.message || '补算上游设计失败')
    }
    await loadFlow(currentPart.value)
  } catch (err) {
    ElMessage.error(err?.response?.data?.message || '补算上游设计失败')
  } finally {
    designing.value = false
  }
}

async function startRun() {
  if (!currentPart.value) return
  starting.value = true
  try {
    const data = await runPipeline({
      parts: [currentPart.value],
      models: [],
      routes: null,
      force: false,
      ensure_design: true,
    })
    if (!data.success) {
      ElMessage.error(data.message || '启动失败')
      return
    }
    ElMessage.success('已启动：先补算缺失的上游设计，再保留缓存只补缺')
    job.value = data.job || null
    startPolling()
  } catch (err) {
    ElMessage.error(err?.response?.data?.message || '启动失败')
  } finally {
    starting.value = false
  }
}

async function stopRun() {
  try {
    await stopPipeline()
    ElMessage.info('已请求停止（当前单元结束后退出）')
  } catch (err) {
    ElMessage.error(err?.response?.data?.message || '停止失败')
  }
}

async function pollOnce() {
  try {
    const data = await getStatus()
    status.value = data
    const jobId = job.value?.id || data.job_id
    if (jobId) {
      const detail = await getJob(jobId)
      job.value = detail.job || job.value
      if (job.value?.status && job.value.status !== 'running') {
        stopPolling()
        await loadFlow()
      }
    } else {
      stopPolling()
    }
  } catch (err) {
    /* 轮询失败忽略，下一轮再试 */
  }
}

function startPolling() {
  stopPolling()
  pollTimer = window.setInterval(pollOnce, 2000)
}

function stopPolling() {
  if (pollTimer) {
    window.clearInterval(pollTimer)
    pollTimer = null
  }
}

onMounted(async () => {
  await loadStatus()
  await loadFlow()
  if (status.value?.running && status.value?.job_id) {
    try {
      const detail = await getJob(status.value.job_id)
      job.value = detail.job || null
      startPolling()
    } catch (err) {
      /* 忽略 */
    }
  }
})

onBeforeUnmount(stopPolling)
</script>

<style scoped>
.entity-pipeline {
  padding-bottom: 32px;
}

.page-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}

.page-desc {
  margin: 4px 0 0;
  color: #6b7280;
  font-size: 13px;
  max-width: 720px;
}

.head-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  justify-content: flex-end;
}

.block-alert {
  margin-bottom: 12px;
}

.top-row {
  margin-bottom: 0;
}

.page-card {
  border-radius: 10px;
  margin-bottom: 12px;
}

.panel-title {
  font-weight: 600;
}

.hint {
  color: #9ca3af;
  font-size: 12px;
  margin-left: 4px;
}

.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
}

.missing {
  color: #ef6c00;
}

.report-links {
  margin-top: 10px;
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.param-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 12px;
}

.param-block {
  background: #f8fafc;
  border: 1px solid #eef2f7;
  border-radius: 8px;
  padding: 10px 12px;
}

.param-head {
  font-weight: 600;
  font-size: 13px;
  margin-bottom: 6px;
  color: #111827;
}

.param-line {
  font-size: 12px;
  color: #4b5563;
  line-height: 1.7;
}

.route-map {
  margin-top: 10px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}

.model-name {
  font-weight: 600;
  font-size: 13px;
}

.param-mini {
  font-size: 12px;
  color: #4b5563;
  line-height: 1.6;
}

.metric-line {
  font-size: 12px;
  color: #374151;
  line-height: 1.6;
}

.job-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  margin: 10px 0 6px;
  font-size: 12px;
  color: #4b5563;
}

.log-box {
  margin: 0;
  max-height: 160px;
  overflow: auto;
  background: #0f172a;
  color: #d1fae5;
  border-radius: 8px;
  padding: 10px 12px;
  font-size: 11px;
  line-height: 1.6;
  white-space: pre-wrap;
}

.design-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 16px;
  font-size: 12px;
  color: #606266;
  margin-bottom: 8px;
}

.design-status {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 10px;
}

.design-status .hint {
  flex: 1;
  min-width: 240px;
}

.design-params {
  margin-bottom: 10px;
}

.chart-row {
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
}

.chart-box {
  flex: 1 1 320px;
  min-width: 280px;
  border: 1px solid #ebeef5;
  border-radius: 6px;
  padding: 6px 8px 2px;
  background: #fafcff;
}

.chart-title {
  font-size: 12px;
  color: #303133;
  margin-bottom: 2px;
}

.chart {
  width: 100%;
  height: 150px;
  display: block;
}

.chart-scale {
  display: flex;
  justify-content: space-between;
  font-size: 11px;
  color: #909399;
  padding: 2px 0 4px;
}

.design-seg {
  margin-top: 8px;
}

.seg-tag {
  margin: 0 6px 6px 0;
}

.route-detail {
  margin-top: 10px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}


.route-rec {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  margin-bottom: 8px;
}

.route-group {
  margin-top: 10px;
}

.route-group-title {
  font-size: 12px;
  color: #303133;
  margin-bottom: 6px;
}

.route-group-items {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.route-item {
  min-width: 150px;
  border: 1px solid #ebeef5;
  border-radius: 6px;
  padding: 6px 10px;
  background: #fafcff;
}

.route-item.is-recommended {
  border-color: #67c23a;
  background: #f0f9eb;
}

.route-item.is-chosen {
  border-color: #e6a23c;
  background: #fdf6ec;
}

.route-item-label {
  font-size: 13px;
  color: #303133;
}

.route-item-tags {
  margin-top: 4px;
  display: flex;
  gap: 4px;
  min-height: 20px;
}

</style>
