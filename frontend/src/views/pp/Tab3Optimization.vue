<template>
  <div class="tab3-container">
    <!-- 工艺路线选择 -->
    <el-card class="route-card">
      <h2 class="page-title">工艺路线选择</h2>

      <!-- 自动推荐区域 -->
      <div v-if="recommendInfo" class="recommend-banner">
        <div class="recommend-icon">
          <el-icon size="20"><InfoFilled /></el-icon>
        </div>
        <div class="recommend-body">
          <div class="recommend-reason">{{ recommendInfo.reason }}</div>
          <div class="recommend-meta">
            <span>形线长度：{{ recommendInfo.line_length }}mm</span>
            <span>外径变化率：{{ recommendInfo.D_change }}%</span>
          </div>
        </div>
        <el-button
          v-if="recommendedMethod && recommendedMethod !== confirmedMethod"
          type="primary"
          size="small"
          @click="applyRecommend"
        >
          应用推荐
        </el-button>
      </div>

      <div class="route-section">
        <h3 class="section-subtitle">可选工艺步骤：</h3>
        <div class="step-buttons">
          <button
            v-for="step in PROCESS_STEPS"
            :key="step.key"
            class="step-button"
            :class="{ active: draftSteps.includes(step.key) }"
            type="button"
            @click="toggleStep(step.key)"
          >
            {{ step.label }}
          </button>
        </div>

        <div class="route-actions">
          <el-button @click="confirmRoute">确定选择</el-button>
          <el-button @click="resetRoute">重置选择</el-button>
          <el-button @click="showHistory = !showHistory">查看历史工艺路线</el-button>
        </div>

        <div v-if="confirmedMethod" class="route-banner">
          当前工艺路线：{{ confirmedRouteLabel }}
        </div>
        <div v-else-if="confirmedSteps.length" class="route-banner warn">
          当前组合暂不支持，请重新选择
        </div>

        <div v-if="showHistory" class="history-box">
          <div v-if="!history.length" class="history-empty">暂无历史工艺路线</div>
          <div v-else>
            <div
              v-for="(h, i) in history"
              :key="i"
              class="history-item"
              @click="loadHistory(h)"
            >
              {{ i + 1 }}. {{ h.label }}
              <span class="history-time">{{ h.time }}</span>
            </div>
          </div>
        </div>
      </div>
    </el-card>

    <!-- 工艺优化模式 -->
    <el-card v-if="confirmedMethod" class="mode-card">
      <h2 class="page-title mode-title">[{{ confirmedRouteLabel }}]工艺优化模式</h2>

      <!-- 参数精度控制 -->
      <section class="param-block">
        <h3 class="block-title">参数精度控制</h3>
        <div class="block-desc">设置结果中不同类型参数的显示精度（小数点后位数）</div>
        <div class="param-row">
          <div class="param-item">
            <div class="param-label">外径参数(D)精度</div>
            <el-input-number v-model="configForm.dPrecision" :min="0" :max="3" :step="1" />
          </div>
          <div class="param-item">
            <div class="param-label">壁厚参数(T)精度</div>
            <el-input-number v-model="configForm.tPrecision" :min="0" :max="3" :step="1" />
          </div>
          <div class="param-item">
            <div class="param-label">长度参数(L)精度</div>
            <el-input-number v-model="configForm.lPrecision" :min="0" :max="3" :step="1" />
          </div>
        </div>
      </section>

      <!-- 素材长度控制 -->
      <section v-if="methodMeta.useAdd1Add2 || methodMeta.useAdd3" class="param-block">
        <h3 class="block-title">素材长度控制</h3>
        <div class="param-row">
          <div v-if="methodMeta.useAdd1Add2" class="param-item">
            <div class="param-label">因封口添加长度1</div>
            <el-input-number v-model="configForm.add1" :min="0" :max="200" :step="1" :precision="2" />
          </div>
          <div v-if="methodMeta.useAdd1Add2" class="param-item">
            <div class="param-label">因taper添加长度2</div>
            <el-input-number v-model="configForm.add2" :min="0" :max="200" :step="1" :precision="2" />
          </div>
          <div v-if="methodMeta.useAdd3" class="param-item">
            <div class="param-label">扩口段补偿长度3</div>
            <el-input-number v-model="configForm.add3" :min="0" :max="200" :step="1" :precision="2" />
          </div>
        </div>
      </section>

      <div class="run-row">
        <el-button
          type="primary"
          size="large"
          :loading="optimizing"
          :disabled="!sessionId"
          @click="startOptimization()"
        >
          开始优化工艺参数
        </el-button>
        <span v-if="!sessionId" class="hint">请先从数据库加载分析数据</span>
      </div>

      <div v-if="warningText" class="warn-line">
        <el-alert :title="warningText" type="warning" :closable="false" show-icon />
      </div>

      <div class="fallback-buttons" v-if="showFallbackButtons">
        <el-button
          v-if="showFallback1"
          @click="startOptimization('普通抽+TP抽+Taper+扩口')"
        >选择补充方案</el-button>
        <el-button
          v-if="showFallback2"
          @click="startOptimization('加长Taper+TP抽+扩口')"
        >选择补充方案2</el-button>
      </div>
    </el-card>

    <!-- 进度条 -->
    <el-card v-if="optimizing || progressMessage" class="progress-card">
      <el-progress
        :percentage="Math.round(progressPct)"
        :status="progressPct >= 100 ? 'success' : ''"
        :format="() => progressMessage || `${Math.round(progressPct)}%`"
      />
    </el-card>

    <!-- 优化结果 -->
    <el-card v-if="solutions.length > 0" class="results-card">
      <template #header>
        <div class="card-header">
          <span>优化结果</span>
          <el-tag v-if="displayIsFeasible" type="success">
            可行解 (工艺优化度 ≥ {{ feasibleThreshold.toFixed(2) }})
          </el-tag>
          <el-tag v-else type="warning">
            当前方案未满足可行阈值 {{ feasibleThreshold.toFixed(2) }}
          </el-tag>
        </div>
      </template>

      <div class="solution-row">
        <el-select v-model="selectedSolutionIdx" style="width: 380px">
          <el-option
            v-for="(sol, idx) in solutions"
            :key="idx"
            :label="`${sol.name || `方案${idx + 1}`} - 工艺优化度：${Number(sol.fitness || 0).toFixed(4)}`"
            :value="idx"
          />
        </el-select>
        <el-button @click="toggleEdit">{{ editing ? '取消编辑' : '编辑参数' }}</el-button>
        <el-button :disabled="!editing" @click="resetEdit">重置参数</el-button>
        <el-button type="primary" :disabled="!editing || recalcing" :loading="recalcing" @click="applyRecalc">
          应用更改
        </el-button>
      </div>

      <div v-if="selectedSolution" class="solution-detail">
        <!-- 工艺优化度 + 优化指标 -->
        <el-descriptions title="优化指标" :column="3" border size="small">
          <el-descriptions-item label="工艺优化度">{{ Number(selectedSolution.fitness || 0).toFixed(4) }}</el-descriptions-item>
          <el-descriptions-item label="截面积变化率">{{ formatAreaChange(selectedSolution.area_change_rate) }}</el-descriptions-item>
          <el-descriptions-item label="延伸率">{{ formatExt(selectedSolution.outer_extension_ratio || selectedSolution.extension_ratio) }}</el-descriptions-item>
        </el-descriptions>

        <!-- 工艺参数详情（按工艺段分组 + 评估提示） -->
        <h3 class="block-title" style="margin-top: 20px">工艺参数详情</h3>
        <div v-for="(sec, sIdx) in previewSections" :key="sIdx" class="seg-section">
          <div class="seg-title">{{ sec.title }}</div>
          <el-row :gutter="12">
            <el-col v-for="(item, iIdx) in sec.items" :key="iIdx" :span="8">
              <div class="seg-item">
                <div class="seg-label">{{ item.label }}</div>
                <el-input-number
                  v-if="editing && item.editable"
                  v-model="editModel[item.key]"
                  :step="0.1"
                  size="small"
                  controls-position="right"
                />
                <div v-else class="seg-value">{{ item.value }}</div>
              </div>
            </el-col>
          </el-row>
          <div v-if="sec.evals?.length" class="seg-evals">
            <el-alert
              v-for="(ev, eIdx) in sec.evals"
              :key="eIdx"
              :type="evalType(ev.level)"
              :title="ev.text"
              :closable="false"
              show-icon
              size="small"
              style="margin-top: 4px"
            />
          </div>
        </div>

        <div class="chart-container" v-if="fitnessChart">
          <PlotlyChart :figure="fitnessChart" />
        </div>

        <!-- 壁厚数据表 (含修改后壁厚) -->
        <h3 class="block-title" style="margin-top: 16px">壁厚数据表格</h3>
        <div class="wt-hint">"修改后壁厚"是按当前工艺方案重新计算的目标壁厚曲线；可在表格内直接编辑。</div>
        <el-table
          :data="modifiedWtView"
          :max-height="360"
          size="small"
          border
          stripe
        >
          <el-table-column prop="中心线长度(mm)" label="中心线长度(mm)" width="140" />
          <el-table-column prop="壁厚(mm)" label="原壁厚(mm)" width="120" />
          <el-table-column label="修改后壁厚(mm)" width="160">
            <template #default="scope">
              <el-input-number
                v-model="modifiedWtData[scope.$index]['修改后壁厚(mm)']"
                :step="0.01"
                :precision="3"
                size="small"
                controls-position="right"
                style="width: 130px"
              />
            </template>
          </el-table-column>
          <el-table-column prop="外径周长(mm)" label="外径周长(mm)" />
        </el-table>
        <div class="wt-pagination" v-if="modifiedWtData.length > wtPageSize">
          <el-pagination
            v-model:current-page="wtPage"
            :page-size="wtPageSize"
            :total="modifiedWtData.length"
            layout="prev, pager, next, total"
            small
          />
        </div>

        <!-- 总参数表 All_data (30 项) -->
        <h3 class="block-title" style="margin-top: 16px">总参数表（All_data）</h3>
        <div class="wt-hint">所有参数均可编辑；保存设计时以此表的最终值为准。</div>
        <el-table
          :data="allDataRows"
          :max-height="420"
          size="small"
          border
          stripe
        >
          <el-table-column prop="参数" label="参数" width="100" />
          <el-table-column prop="含义" label="含义" min-width="280" />
          <el-table-column label="值" width="160">
            <template #default="scope">
              <el-input-number
                v-model="allDataRows[scope.$index]['值']"
                :step="0.1"
                :precision="3"
                size="small"
                controls-position="right"
                style="width: 140px"
              />
            </template>
          </el-table-column>
        </el-table>

        <!-- 保存设计：车种号 / 管件号 / 设计名称 / Taper 壁厚 toggle -->
        <h3 class="block-title" style="margin-top: 24px">保存设计</h3>
        <div class="save-meta">
          <div class="save-meta-row">
            <div class="meta-item">
              <div class="meta-label">车种号</div>
              <el-input v-model="saveForm.vehicle_spec" placeholder="请输入车种号" size="default" style="width: 200px" />
            </div>
            <div class="meta-item">
              <div class="meta-label">管件号</div>
              <el-input v-model="saveForm.tube_number" placeholder="请输入管件号" size="default" style="width: 200px" />
            </div>
            <div class="meta-item">
              <div class="meta-label">设计名称</div>
              <el-input v-model="saveForm.display_name" placeholder="请输入设计名称（必填）" size="default" style="width: 320px" />
            </div>
            <div class="meta-item">
              <div class="meta-label">是否将 Taper 段壁厚处理成过渡段</div>
              <el-switch v-model="taperThick" @change="refreshPreview" />
            </div>
          </div>
        </div>

        <div class="save-actions">
          <el-button type="success" :loading="saving" size="large" @click="confirmSaveDesign">
            保存设计到工艺设计数据库
          </el-button>
          <el-button :loading="previewing" @click="refreshPreview">刷新表格</el-button>
        </div>
      </div>
    </el-card>

  </div>
</template>

<script setup>
import { ref, reactive, computed, watch, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import { ppApi } from '@/api/pp'
import PlotlyChart from '@/components/PlotlyChart.vue'
import { InfoFilled } from '@element-plus/icons-vue'

const props = defineProps({
  sessionId: { type: String, default: '' },
})

const PROCESS_STEPS = [
  { key: 'normal', label: '普通抽' },
  { key: 'tp', label: 'TP抽' },
  { key: 'taper', label: 'Taper' },
  { key: 'flaring', label: '扩口' },
]
const PROCESS_ORDER = ['normal', 'tp', 'taper', 'flaring']

const METHOD_META = {
  'Taper+TP抽+扩口': { ga: true, useAdd1Add2: true, useAdd3: false, threshold: 0.74, editable: ['D0', 'T0', 'D2'] },
  '普通抽+TP抽+Taper+扩口': { ga: true, useAdd1Add2: true, useAdd3: false, threshold: 0.74, editable: ['D0', 'T0', 'D2'] },
  '加长Taper+TP抽+扩口': { ga: true, useAdd1Add2: true, useAdd3: false, threshold: 0.74, editable: ['D0', 'T0', 'D2', 'D20'] },
  '仅TP抽': { ga: false, useAdd1Add2: false, useAdd3: false, threshold: 1.0, editable: ['D0', 'T0'] },
  '普通抽+TP抽': { ga: false, useAdd1Add2: false, useAdd3: false, threshold: 1.0, editable: ['D0', 'T0'] },
  '普通抽+扩口': { ga: false, useAdd1Add2: false, useAdd3: true, threshold: 1.0, editable: ['D0', 'T0'] },
  'TP抽+扩口': { ga: false, useAdd1Add2: false, useAdd3: true, threshold: 1.0, editable: ['D0', 'T0'] },
  '普通抽+Taper+扩口': { ga: false, useAdd1Add2: false, useAdd3: true, threshold: 1.0, editable: ['D0', 'T0'] },
  '普通抽+Taper': { ga: false, useAdd1Add2: false, useAdd3: true, threshold: 1.0, editable: ['D0', 'T0'] },
}

const PROCESS_KEY_TO_METHOD = {
  'tp': '仅TP抽',
  'normal+tp': '普通抽+TP抽',
  'normal+flaring': '普通抽+扩口',
  'tp+flaring': 'TP抽+扩口',
  'normal+taper': '普通抽+Taper',
  'normal+taper+flaring': '普通抽+Taper+扩口',
  'tp+taper+flaring': 'Taper+TP抽+扩口',
  'normal+tp+taper+flaring': '普通抽+TP抽+Taper+扩口',
}

const METHOD_TO_PROCESS = {
  '仅TP抽': ['tp'],
  '普通抽+TP抽': ['normal', 'tp'],
  '普通抽+扩口': ['normal', 'flaring'],
  'TP抽+扩口': ['tp', 'flaring'],
  '普通抽+Taper': ['normal', 'taper'],
  '普通抽+Taper+扩口': ['normal', 'taper', 'flaring'],
  'Taper+TP抽+扩口': ['tp', 'taper', 'flaring'],
  '普通抽+TP抽+Taper+扩口': ['normal', 'tp', 'taper', 'flaring'],
  '加长Taper+TP抽+扩口': ['tp', 'taper', 'flaring'],
}

// 路线选择状态
const draftSteps = ref([])           // 用户点选但未确认
const confirmedSteps = ref([])       // 已确认的步骤
const confirmedMethod = ref('')      // 已确认对应的工艺链路
const showHistory = ref(false)
const history = ref([])

// 优化相关状态
const optimizing = ref(false)
const recalcing = ref(false)
const progressPct = ref(0)
const progressMessage = ref('')
const solutions = ref([])
const selectedSolutionIdx = ref(0)
const isFeasible = ref(false)
const status = ref('')
const warningText = ref('')
const taskId = ref(null)
const fitnessHistory = ref({ best: [], average: [] })
const editing = ref(false)
const editModel = reactive({})

const configForm = reactive({
  dPrecision: 0,
  tPrecision: 1,
  lPrecision: 0,
  add1: 10,
  add2: 10,
  add3: 0,
})

// 保存到工艺设计数据库
const saving = ref(false)
const previewing = ref(false)
const taperThick = ref(false)
const previewSections = ref([])
const modifiedWtData = ref([])
const allDataRows = ref([])
const wtPage = ref(1)
const wtPageSize = ref(100)
const saveForm = reactive({
  display_name: '',
  vehicle_spec: '',
  tube_number: '',
})
const recommendInfo = ref(null)
const recommendedMethod = ref('')

const modifiedWtView = computed(() => {
  const start = (wtPage.value - 1) * wtPageSize.value
  return modifiedWtData.value.slice(start, start + wtPageSize.value)
})

function evalType(level) {
  if (level === 'error') return 'error'
  if (level === 'warning') return 'warning'
  if (level === 'success') return 'success'
  return 'info'
}

const methodMeta = computed(() => (
  METHOD_META[confirmedMethod.value] || { ga: false, useAdd1Add2: false, useAdd3: false, threshold: 0.74, editable: [] }
))
const confirmedRouteLabel = computed(() => confirmedMethod.value || '-')
const feasibleThreshold = computed(() => Number(methodMeta.value.threshold || 0.74))
const displayIsFeasible = computed(() => solutions.value.some(s => Number(s?.fitness || 0) >= feasibleThreshold.value - 1e-6))
const editableKeys = computed(() => methodMeta.value.editable || [])

const selectedSolution = computed(() => {
  if (!solutions.value.length) return null
  return solutions.value[selectedSolutionIdx.value] || solutions.value[0]
})

const showFallback1 = computed(() => (
  confirmedMethod.value === 'Taper+TP抽+扩口' && solutions.value.length > 0 && !displayIsFeasible.value
))
const showFallback2 = computed(() => (
  confirmedMethod.value === '普通抽+TP抽+Taper+扩口' && solutions.value.length > 0 && !displayIsFeasible.value
))
const showFallbackButtons = computed(() => showFallback1.value || showFallback2.value)

const fitnessChart = computed(() => {
  const best = fitnessHistory.value.best || []
  const avg = fitnessHistory.value.average || []
  if (!best.length) return null
  return {
    data: [
      { y: best, type: 'scatter', mode: 'lines', name: '最佳适应度', line: { color: '#409EFF' } },
      { y: avg, type: 'scatter', mode: 'lines', name: '平均适应度', line: { color: '#E6A23C' } },
    ],
    layout: {
      title: '适应度变化曲线',
      xaxis: { title: '迭代代数' },
      yaxis: { title: '适应度' },
      height: 280,
      margin: { t: 30, b: 40, l: 60, r: 20 },
    },
  }
})

function toggleStep(key) {
  const idx = draftSteps.value.indexOf(key)
  if (idx >= 0) draftSteps.value.splice(idx, 1)
  else draftSteps.value.push(key)
}

function normalizeProcessKey(steps) {
  return PROCESS_ORDER.filter(k => (steps || []).includes(k)).join('+')
}

function confirmRoute() {
  if (!draftSteps.value.length) {
    ElMessage.warning('请先选择至少一个工艺步骤')
    return
  }
  const key = normalizeProcessKey(draftSteps.value)
  const method = PROCESS_KEY_TO_METHOD[key] || ''
  confirmedSteps.value = [...draftSteps.value].sort(
    (a, b) => PROCESS_ORDER.indexOf(a) - PROCESS_ORDER.indexOf(b)
  )
  confirmedMethod.value = method
  if (!method) {
    ElMessage.warning('当前组合暂不支持，请重新选择')
    return
  }
  // 清空之前的优化结果
  resetOptimizationState()
  // 记录到历史
  pushHistory(method)
  ElMessage.success(`已确认工艺路线：${method}`)
}

function resetRoute() {
  draftSteps.value = []
  confirmedSteps.value = []
  confirmedMethod.value = ''
  resetOptimizationState()
}

function pushHistory(method) {
  const now = new Date()
  const time = `${now.getHours().toString().padStart(2, '0')}:${now.getMinutes().toString().padStart(2, '0')}:${now.getSeconds().toString().padStart(2, '0')}`
  const item = { label: method, steps: METHOD_TO_PROCESS[method] || [], time }
  // 去重：相同 label 提到最前
  history.value = [item, ...history.value.filter(h => h.label !== method)].slice(0, 10)
}

function loadHistory(h) {
  draftSteps.value = [...h.steps]
  confirmedSteps.value = [...h.steps]
  confirmedMethod.value = h.label
  showHistory.value = false
}

function resetOptimizationState() {
  solutions.value = []
  selectedSolutionIdx.value = 0
  fitnessHistory.value = { best: [], average: [] }
  progressPct.value = 0
  progressMessage.value = ''
  warningText.value = ''
  isFeasible.value = false
  status.value = ''
  taskId.value = null
  editing.value = false
}

async function loadRecommend() {
  if (!props.sessionId) return
  try {
    const res = await ppApi.optimizeRecommend(props.sessionId)
    if (res.data.success) {
      recommendInfo.value = res.data
      recommendedMethod.value = res.data.recommended || ''
    }
  } catch {}
}

function applyRecommend() {
  if (!recommendedMethod.value) return
  const steps = METHOD_TO_PROCESS[recommendedMethod.value] || []
  draftSteps.value = [...steps]
  confirmedSteps.value = [...steps]
  confirmedMethod.value = recommendedMethod.value
  resetOptimizationState()
  pushHistory(recommendedMethod.value)
  ElMessage.success(`已应用推荐工艺：${recommendedMethod.value}`)
}

function hasKey(obj, key) {
  return !!obj && Object.prototype.hasOwnProperty.call(obj, key)
}
function canEdit(key) {
  return editing.value && editableKeys.value.includes(key) && hasKey(selectedSolution.value, key)
}
function normalizeSolutions(items = []) {
  return [...items].sort((a, b) => Number(b?.fitness || -Infinity) - Number(a?.fitness || -Infinity))
}
function formatAreaChange(v) {
  if (!v && v !== 0) return '-'
  if (typeof v === 'number') return `${v.toFixed(2)}%`
  return Object.entries(v).map(([k, x]) => `${k}:${Number(x).toFixed(2)}%`).join(' / ')
}
function formatExt(v) {
  if (!v && v !== 0) return '-'
  if (typeof v === 'number') return `${v.toFixed(2)}%`
  return Object.entries(v).map(([k, x]) => `${k}:${Number(x).toFixed(2)}%`).join(' / ')
}

function syncEditModel() {
  Object.keys(editModel).forEach(k => delete editModel[k])
  if (!selectedSolution.value) return
  ;['D0', 'D2', 'D20', 'T0', 'L0', 'L1', 'L2', 'L3', 'L4', 'Ln'].forEach(k => {
    if (hasKey(selectedSolution.value, k) && editableKeys.value.includes(k)) {
      editModel[k] = Number(selectedSolution.value[k])
    }
  })
  // 同步分段详情中所有可编辑的字段
  ;(previewSections.value || []).forEach(sec => {
    (sec.items || []).forEach(it => {
      if (it.editable && hasKey(selectedSolution.value, it.key)) {
        editModel[it.key] = Number(selectedSolution.value[it.key])
      }
    })
  })
}

function toggleEdit() {
  editing.value = !editing.value
  if (editing.value) syncEditModel()
}
function resetEdit() {
  syncEditModel()
}

async function startOptimization(forceMethod = '') {
  if (!props.sessionId) {
    ElMessage.warning('请先加载数据库中的分析记录')
    return
  }
  const method = (typeof forceMethod === 'string' && forceMethod) ? forceMethod : confirmedMethod.value
  if (!method) {
    ElMessage.warning('请先确认工艺路线')
    return
  }
  if (forceMethod && forceMethod !== confirmedMethod.value) {
    confirmedMethod.value = forceMethod
    confirmedSteps.value = METHOD_TO_PROCESS[forceMethod] || confirmedSteps.value
    draftSteps.value = [...confirmedSteps.value]
  }
  optimizing.value = true
  progressPct.value = 0
  progressMessage.value = '启动优化...'
  warningText.value = ''
  try {
    const res = await ppApi.optimize({
      session_id: props.sessionId,
      pp_method: method,
      population_size: 300,
      generations: 200,
      repetitions: 1,
      d_precision: configForm.dPrecision,
      t_precision: configForm.tPrecision,
      l_precision: configForm.lPrecision,
      add1: configForm.add1,
      add2: configForm.add2,
      add3: configForm.add3,
    })
    if (!res.data.success) {
      ElMessage.error(res.data.message || '优化启动失败')
      optimizing.value = false
      return
    }
    taskId.value = res.data.task_id
    await pollOptimizeStatus()
  } catch (e) {
    optimizing.value = false
    ElMessage.error(e.response?.data?.message || '优化启动失败')
  }
}

async function pollOptimizeStatus() {
  if (!taskId.value) return
  const poll = async () => {
    try {
      const res = await ppApi.optimizeStatus(taskId.value)
      if (!res.data.success) return
      const p = res.data.progress
      progressPct.value = p.pct || 0
      progressMessage.value = p.message || ''
      if (p.done) {
        optimizing.value = false
        if (p.error) {
          warningText.value = p.error
          ElMessage.error(`优化失败：${p.error}`)
          return
        }
        const rr = await ppApi.optimizeResult(taskId.value)
        if (rr.data.success && rr.data.result) {
          const r = rr.data.result
          solutions.value = normalizeSolutions(r.solutions || [])
          selectedSolutionIdx.value = 0
          status.value = r.status || ''
          isFeasible.value = !!r.is_feasible
          warningText.value = r.warning || r.error || ''
          fitnessHistory.value = r.fitness_history || { best: [], average: [] }
          editing.value = false
          if (solutions.value.length) {
            ElMessage.success(`优化完成：${solutions.value.length} 个方案`)
          } else if (r.error) {
            ElMessage.error(`优化失败：${r.error}`)
          } else {
            ElMessage.warning(r.warning || '未生成有效方案，请检查输入数据')
          }
        } else {
          ElMessage.error(rr.data.message || '获取优化结果失败')
        }
        return
      }
      setTimeout(poll, 1000)
    } catch (e) {
      optimizing.value = false
      ElMessage.error('轮询优化状态失败')
    }
  }
  setTimeout(poll, 1000)
}

async function applyRecalc() {
  if (!selectedSolution.value || !editing.value) return
  recalcing.value = true
  try {
    const res = await ppApi.optimizeRecalc({
      session_id: props.sessionId,
      pp_method: confirmedMethod.value,
      params: { ...editModel },
      d_precision: configForm.dPrecision,
      t_precision: configForm.tPrecision,
      l_precision: configForm.lPrecision,
      add1: configForm.add1,
      add2: configForm.add2,
      add3: configForm.add3,
    })
    if (!res.data.success) {
      ElMessage.error(res.data.message || '重算失败')
      return
    }
    const target = solutions.value[selectedSolutionIdx.value]
    if (target) {
      Object.assign(target, editModel)
      Object.assign(target, res.data.updates || {})
      target.fitness = res.data.fitness
      target.is_feasible = Number(res.data.fitness || 0) >= feasibleThreshold.value - 1e-6
      isFeasible.value = solutions.value.some(s => Number(s.fitness || 0) >= feasibleThreshold.value - 1e-6)
      solutions.value = normalizeSolutions(solutions.value)
      selectedSolutionIdx.value = 0
      if (displayIsFeasible.value) warningText.value = ''
    }
    editing.value = false
    ElMessage.success('参数已应用并重算')
    refreshPreview()
  } catch (e) {
    ElMessage.error(e.response?.data?.message || '重算失败')
  } finally {
    recalcing.value = false
  }
}

async function refreshPreview() {
  if (!props.sessionId || !selectedSolution.value || !confirmedMethod.value) return
  previewing.value = true
  try {
    const merged = { ...selectedSolution.value }
    // 把当前编辑模式下的临时值带上
    if (editing.value) Object.assign(merged, editModel)
    const res = await ppApi.designPreview({
      session_id: props.sessionId,
      pp_method: confirmedMethod.value,
      taper_thick: taperThick.value,
      solution: merged,
    })
    if (res.data.success) {
      previewSections.value = res.data.sections || []
      modifiedWtData.value = res.data.modified_wt_data || []
      allDataRows.value = res.data.all_data || []
      wtPage.value = 1
    } else {
      ElMessage.warning(res.data.message || '刷新表格失败')
    }
  } catch (e) {
    ElMessage.error(e.response?.data?.message || '刷新表格失败')
  } finally {
    previewing.value = false
  }
}

async function confirmSaveDesign() {
  if (!props.sessionId) {
    ElMessage.warning('当前没有有效会话')
    return
  }
  if (!selectedSolution.value) {
    ElMessage.warning('当前没有可保存的方案')
    return
  }
  if (!confirmedMethod.value) {
    ElMessage.warning('请先确认工艺路线')
    return
  }
  const displayName = saveForm.display_name.trim()
  const vehicleSpec = saveForm.vehicle_spec.trim()
  const tubeNumber = saveForm.tube_number.trim()
  if (!displayName) {
    ElMessage.warning('请先输入设计名称')
    return
  }
  if (!vehicleSpec) {
    ElMessage.warning('请先输入车种号')
    return
  }
  if (!tubeNumber) {
    ElMessage.warning('请先输入管件号')
    return
  }
  saving.value = true
  try {
    const res = await ppApi.saveDesign({
      session_id: props.sessionId,
      pp_method: confirmedMethod.value,
      display_name: displayName,
      vehicle_spec: vehicleSpec,
      tube_number: tubeNumber,
      taper_thick: taperThick.value,
      solution: { ...selectedSolution.value },
      all_data: allDataRows.value,
      modified_wt_data: modifiedWtData.value,
    })
    if (res.data.success) {
      ElMessage.success(res.data.message || '工艺设计已保存')
    } else {
      ElMessage.error(res.data.message || '保存失败')
    }
  } catch (e) {
    ElMessage.error(e.response?.data?.message || '保存失败')
  } finally {
    saving.value = false
  }
}

watch(selectedSolutionIdx, () => {
  if (editing.value) syncEditModel()
  refreshPreview()
})

watch(() => solutions.value.length, (n) => {
  if (n > 0) refreshPreview()
})

watch(() => props.sessionId, (sid) => {
  if (!sid) {
    resetOptimizationState()
    previewSections.value = []
    modifiedWtData.value = []
    allDataRows.value = []
    recommendInfo.value = null
  } else {
    loadRecommend()
  }
})
</script>

<style scoped>
.tab3-container {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 16px;
}

.route-card, .mode-card, .progress-card, .results-card {
  max-width: 1200px;
}

.page-title {
  font-size: 28px;
  font-weight: 700;
  margin: 0 0 16px 0;
  color: #1f2329;
}
.mode-title {
  font-size: 22px;
  margin-bottom: 18px;
}

.section-subtitle {
  font-size: 18px;
  font-weight: 600;
  margin: 0 0 10px 0;
  color: #1f2329;
}

.step-buttons {
  display: flex;
  gap: 16px;
  margin-bottom: 14px;
  flex-wrap: wrap;
}
.step-button {
  min-width: 150px;
  padding: 12px 28px;
  border: 1px solid #dcdfe6;
  border-radius: 8px;
  background: #fff;
  color: #303133;
  font-size: 15px;
  cursor: pointer;
  transition: all 0.15s ease;
  outline: none;
}
.step-button:hover {
  border-color: #409EFF;
  color: #409EFF;
}
.step-button.active {
  background: #409EFF;
  border-color: #409EFF;
  color: #fff;
  box-shadow: 0 2px 6px rgba(64, 158, 255, 0.25);
}

.route-actions {
  display: flex;
  gap: 12px;
  margin-bottom: 14px;
  flex-wrap: wrap;
}

.route-banner {
  display: inline-block;
  padding: 10px 14px;
  background: #f0f9eb;
  border: 1px solid #e1f3d8;
  color: #67c23a;
  border-radius: 6px;
  margin-top: 4px;
}
.route-banner.warn {
  background: #fdf6ec;
  border-color: #faecd8;
  color: #e6a23c;
}

.history-box {
  margin-top: 12px;
  padding: 10px 14px;
  background: #fafafa;
  border: 1px dashed #dcdfe6;
  border-radius: 6px;
}
.history-empty {
  color: #909399;
  font-size: 13px;
}
.history-item {
  padding: 6px 0;
  cursor: pointer;
  color: #303133;
}
.history-item:hover {
  color: #409EFF;
}
.history-time {
  color: #909399;
  font-size: 12px;
  margin-left: 8px;
}

/* Recommend banner */
.recommend-banner {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 14px 16px;
  background: linear-gradient(135deg, #e6f7ff 0%, #bae0ff 100%);
  border: 1px solid #91caff;
  border-radius: 8px;
  margin-bottom: 16px;
}
.recommend-icon {
  width: 36px;
  height: 36px;
  border-radius: 50%;
  background: #1890ff;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #fff;
  flex-shrink: 0;
}
.recommend-body {
  flex: 1;
}
.recommend-reason {
  font-size: 14px;
  color: #096dd9;
  line-height: 1.6;
  margin-bottom: 4px;
}
.recommend-meta {
  display: flex;
  gap: 16px;
  font-size: 12px;
  color: #1890ff;
}

.param-block {
  margin-bottom: 22px;
}
.block-title {
  font-size: 18px;
  font-weight: 600;
  margin: 0 0 6px 0;
  color: #1f2329;
}
.block-desc {
  font-size: 13px;
  color: #606266;
  margin-bottom: 10px;
}
.param-row {
  display: flex;
  gap: 24px;
  flex-wrap: wrap;
}
.param-item {
  min-width: 220px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.param-label {
  font-size: 13px;
  color: #606266;
}

.run-row {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 8px;
}
.hint {
  color: #909399;
  font-size: 13px;
}

.warn-line {
  margin-top: 12px;
}
.fallback-buttons {
  margin-top: 12px;
  display: flex;
  gap: 8px;
}

.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.solution-row {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-bottom: 12px;
  flex-wrap: wrap;
}
.solution-detail {
  padding: 6px 0;
}
.chart-container {
  margin-top: 16px;
  background: #fafafa;
  border-radius: 4px;
  padding: 12px;
}

/* 分段工艺参数详情 */
.seg-section {
  margin-top: 12px;
  padding: 10px 12px;
  border: 1px solid #ebeef5;
  border-radius: 6px;
  background: #fafcff;
}
.seg-title {
  font-weight: 600;
  font-size: 15px;
  color: #1f2329;
  margin-bottom: 8px;
}
.seg-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 6px 0;
}
.seg-label {
  font-size: 12px;
  color: #606266;
}
.seg-value {
  font-size: 16px;
  font-weight: 600;
  color: #303133;
}
.seg-evals {
  margin-top: 8px;
}

/* 保存设计元数据 */
.save-meta {
  padding: 8px 0;
}
.save-meta-row {
  display: flex;
  gap: 20px;
  flex-wrap: wrap;
  align-items: flex-end;
}
.meta-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.meta-label {
  font-size: 13px;
  color: #606266;
}

/* 壁厚/总参数表 */
.wt-hint {
  font-size: 12px;
  color: #909399;
  margin: 4px 0 8px 0;
  line-height: 1.6;
}
.wt-pagination {
  margin-top: 6px;
  display: flex;
  justify-content: flex-end;
}

.save-actions {
  margin-top: 20px;
  display: flex;
  gap: 12px;
  align-items: center;
  justify-content: flex-end;
}
</style>
