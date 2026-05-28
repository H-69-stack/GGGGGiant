<template>
  <div class="tab3-container">
    <el-card class="config-card">
      <template #header>
        <div class="card-header">
          <span>工艺参数优化</span>
          <el-tag v-if="isFeasible" type="success" size="small">可行解</el-tag>
          <el-tag v-else-if="status === 'error'" type="danger" size="small">错误</el-tag>
        </div>
      </template>

      <div class="mode-quick-select">
        <span class="mode-group-title">工艺组合选择</span>
        <el-checkbox-group v-model="selectedProcesses">
          <el-checkbox-button label="normal">普通抽</el-checkbox-button>
          <el-checkbox-button label="tp">TP抽/TP轴</el-checkbox-button>
          <el-checkbox-button label="taper">Taper</el-checkbox-button>
          <el-checkbox-button label="flaring">扩口</el-checkbox-button>
        </el-checkbox-group>
      </div>

      <el-form :model="configForm" label-width="100px" inline>
        <el-form-item label="工艺链路">
          <el-input :model-value="configForm.ppMethod || '当前组合暂不支持'" readonly style="width: 320px" />
        </el-form-item>
        <el-form-item label="D精度">
          <el-input-number v-model="configForm.dPrecision" :min="0" :max="3" :step="1" size="small" />
        </el-form-item>
        <el-form-item label="T精度">
          <el-input-number v-model="configForm.tPrecision" :min="0" :max="3" :step="1" size="small" />
        </el-form-item>
        <el-form-item label="L精度">
          <el-input-number v-model="configForm.lPrecision" :min="0" :max="3" :step="1" size="small" />
        </el-form-item>
        <el-form-item label="add1" v-if="methodMeta.useAdd1Add2">
          <el-input-number v-model="configForm.add1" :min="0" :max="200" :step="1" size="small" />
        </el-form-item>
        <el-form-item label="add2" v-if="methodMeta.useAdd1Add2">
          <el-input-number v-model="configForm.add2" :min="0" :max="200" :step="1" size="small" />
        </el-form-item>
        <el-form-item label="add3" v-if="methodMeta.useAdd3">
          <el-input-number v-model="configForm.add3" :min="0" :max="200" :step="1" size="small" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="optimizing" :disabled="!sessionId || !configForm.ppMethod" @click="startOptimization()">
            开始优化
          </el-button>
        </el-form-item>
      </el-form>
      <el-alert
        class="mode-desc"
        type="info"
        :closable="false"
        :title="`当前链路：${configForm.ppMethod}`"
        :description="methodMeta.desc"
      />

      <div v-if="warningText" class="warn-line">
        <el-alert :title="warningText" type="warning" :closable="false" />
      </div>
      <div class="fallback-buttons" v-if="showFallbackButtons">
        <el-button
          v-if="showFallback1"
          size="small"
          @click="startOptimization('普通抽+TP抽+Taper+扩口')"
        >选择补充方案</el-button>
        <el-button
          v-if="showFallback2"
          size="small"
          @click="startOptimization('加长Taper+TP抽+扩口')"
        >选择补充方案2</el-button>
      </div>
    </el-card>

    <el-card v-if="optimizing || progressMessage" class="progress-card">
      <el-progress
        :percentage="Math.round(progressPct)"
        :status="progressPct >= 100 ? 'success' : ''"
        :format="() => progressMessage"
      />
    </el-card>

    <el-card v-if="solutions.length > 0" class="results-card">
      <template #header>
        <div class="card-header">
          <span>优化方案</span>
          <el-tag v-if="displayIsFeasible" type="success">可行解 (fitness ≥ {{ feasibleThreshold.toFixed(2) }})</el-tag>
          <el-tag v-else type="warning">当前方案未满足可行阈值 {{ feasibleThreshold.toFixed(2) }}</el-tag>
        </div>
      </template>

      <div class="solution-row">
        <el-select v-model="selectedSolutionIdx" size="small" style="width: 360px">
          <el-option
            v-for="(sol, idx) in solutions"
            :key="idx"
            :label="`${sol.name || `方案${idx + 1}`} - 工艺优化度：${Number(sol.fitness || 0).toFixed(4)}`"
            :value="idx"
          />
        </el-select>
        <el-button size="small" @click="toggleEdit">{{ editing ? '取消编辑' : '编辑参数' }}</el-button>
        <el-button size="small" :disabled="!editing" @click="resetEdit">重置参数</el-button>
        <el-button size="small" type="primary" :disabled="!editing || recalcing" :loading="recalcing" @click="applyRecalc">
          应用更改
        </el-button>
      </div>

      <div v-if="selectedSolution" class="solution-detail">
        <el-row :gutter="16">
          <el-col :span="8">
            <el-descriptions title="素材参数" :column="1" border size="small">
              <el-descriptions-item label="D0">
                <el-input-number v-if="canEdit('D0')" v-model="editModel.D0" :step="0.1" size="small" />
                <span v-else>{{ selectedSolution.D0 }}</span>
              </el-descriptions-item>
              <el-descriptions-item label="T0">
                <el-input-number v-if="canEdit('T0')" v-model="editModel.T0" :step="0.1" size="small" />
                <span v-else>{{ selectedSolution.T0 }}</span>
              </el-descriptions-item>
              <el-descriptions-item label="L0">
                <el-input-number v-if="canEdit('L0')" v-model="editModel.L0" :step="1" size="small" />
                <span v-else>{{ selectedSolution.L0 }}</span>
              </el-descriptions-item>
            </el-descriptions>
          </el-col>
          <el-col :span="8">
            <el-descriptions title="工艺参数" :column="1" border size="small">
              <el-descriptions-item label="D1">{{ selectedSolution.D1 }}</el-descriptions-item>
              <el-descriptions-item label="D2">
                <el-input-number v-if="canEdit('D2')" v-model="editModel.D2" :step="0.1" size="small" />
                <span v-else>{{ selectedSolution.D2 }}</span>
              </el-descriptions-item>
              <el-descriptions-item label="D20" v-if="hasKey(selectedSolution, 'D20')">
                <el-input-number v-if="canEdit('D20')" v-model="editModel.D20" :step="0.1" size="small" />
                <span v-else>{{ selectedSolution.D20 }}</span>
              </el-descriptions-item>
              <el-descriptions-item label="D3">{{ selectedSolution.D3 }}</el-descriptions-item>
            </el-descriptions>
          </el-col>
          <el-col :span="8">
            <el-descriptions title="长度参数" :column="1" border size="small">
              <el-descriptions-item label="L1">{{ selectedSolution.L1 }}</el-descriptions-item>
              <el-descriptions-item label="L2">
                <el-input-number v-if="canEdit('L2')" v-model="editModel.L2" :step="1" size="small" />
                <span v-else>{{ selectedSolution.L2 }}</span>
              </el-descriptions-item>
              <el-descriptions-item label="L3">
                <el-input-number v-if="canEdit('L3')" v-model="editModel.L3" :step="1" size="small" />
                <span v-else>{{ selectedSolution.L3 }}</span>
              </el-descriptions-item>
              <el-descriptions-item label="L4">
                <el-input-number v-if="canEdit('L4')" v-model="editModel.L4" :step="1" size="small" />
                <span v-else>{{ selectedSolution.L4 }}</span>
              </el-descriptions-item>
              <el-descriptions-item label="Ln" v-if="hasKey(selectedSolution, 'Ln')">
                <el-input-number v-if="canEdit('Ln')" v-model="editModel.Ln" :step="1" size="small" />
                <span v-else>{{ selectedSolution.Ln }}</span>
              </el-descriptions-item>
            </el-descriptions>
          </el-col>
        </el-row>

        <el-row :gutter="16" style="margin-top: 16px">
          <el-col :span="24">
            <el-descriptions title="优化指标" :column="3" border size="small">
              <el-descriptions-item label="适应度">{{ selectedSolution.fitness }}</el-descriptions-item>
              <el-descriptions-item label="截面积变化率">{{ formatAreaChange(selectedSolution.area_change_rate) }}</el-descriptions-item>
              <el-descriptions-item label="延伸率">{{ formatExt(selectedSolution.extension_ratio) }}</el-descriptions-item>
            </el-descriptions>
          </el-col>
        </el-row>

        <div class="chart-container" v-if="fitnessChart">
          <PlotlyChart :figure="fitnessChart" />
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

const props = defineProps({
  sessionId: { type: String, default: '' },
})

const METHOD_META = {
  'Taper+TP抽+扩口': { ga: true, useAdd1Add2: true, useAdd3: false, threshold: 0.74, editable: ['D0', 'T0', 'D2'], desc: '默认主链路：扩口 + TP抽 + Taper，优先用于常规件。' },
  '普通抽+TP抽+Taper+扩口': { ga: true, useAdd1Add2: true, useAdd3: false, threshold: 0.74, editable: ['D0', 'T0', 'D2'], desc: '补充链路1：在基础链路前引入普通抽，提升可行域。' },
  '加长Taper+TP抽+扩口': { ga: true, useAdd1Add2: true, useAdd3: false, threshold: 0.74, editable: ['D0', 'T0', 'D2', 'D20'], desc: '补充链路2：加长Taper段，解决高约束场景。' },
  '仅TP抽': { ga: false, useAdd1Add2: false, useAdd3: false, threshold: 1.0, editable: ['D0', 'T0'], desc: '仅TP抽工艺，适用于无扩口需求。' },
  '普通抽+TP抽': { ga: false, useAdd1Add2: false, useAdd3: false, threshold: 1.0, editable: ['D0', 'T0'], desc: '普通抽 + TP抽组合，强调截面积变化约束。' },
  '普通抽+扩口': { ga: false, useAdd1Add2: false, useAdd3: true, threshold: 1.0, editable: ['D0', 'T0'], desc: '普通抽 + 扩口，使用 add3 作为附加长度控制。' },
  'TP抽+扩口': { ga: false, useAdd1Add2: false, useAdd3: true, threshold: 1.0, editable: ['D0', 'T0'], desc: 'TP抽 + 扩口，适用于两段成形链路。' },
  '普通抽+Taper+扩口': { ga: false, useAdd1Add2: false, useAdd3: true, threshold: 1.0, editable: ['D0', 'T0'], desc: '普通抽 + Taper + 扩口，多段渐变链路。' },
  '普通抽+Taper': { ga: false, useAdd1Add2: false, useAdd3: true, threshold: 1.0, editable: ['D0', 'T0'], desc: '普通抽 + Taper，无扩口场景。' },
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
const METHOD_PRESETS = {
  'Taper+TP抽+扩口': { dPrecision: 0, tPrecision: 1, lPrecision: 0, add1: 10, add2: 10, add3: 0 },
  '普通抽+TP抽+Taper+扩口': { dPrecision: 0, tPrecision: 1, lPrecision: 0, add1: 10, add2: 10, add3: 0 },
  '加长Taper+TP抽+扩口': { dPrecision: 0, tPrecision: 1, lPrecision: 0, add1: 10, add2: 10, add3: 0 },
  '仅TP抽': { dPrecision: 0, tPrecision: 1, lPrecision: 0, add1: 10, add2: 10, add3: 0 },
  '普通抽+TP抽': { dPrecision: 0, tPrecision: 1, lPrecision: 0, add1: 10, add2: 10, add3: 0 },
  '普通抽+扩口': { dPrecision: 0, tPrecision: 1, lPrecision: 0, add1: 10, add2: 10, add3: 0 },
  'TP抽+扩口': { dPrecision: 0, tPrecision: 1, lPrecision: 0, add1: 10, add2: 10, add3: 0 },
  '普通抽+Taper+扩口': { dPrecision: 0, tPrecision: 1, lPrecision: 0, add1: 10, add2: 10, add3: 0 },
  '普通抽+Taper': { dPrecision: 0, tPrecision: 1, lPrecision: 0, add1: 10, add2: 10, add3: 0 },
}
const PROCESS_ORDER = ['normal', 'tp', 'taper', 'flaring']
const selectedProcesses = ref(['tp', 'taper', 'flaring'])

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
  ppMethod: 'Taper+TP抽+扩口',
  dPrecision: 0,
  tPrecision: 1,
  lPrecision: 0,
  add1: 10,
  add2: 10,
  add3: 0,
})

const selectedSolution = computed(() => {
  if (!solutions.value.length) return null
  return solutions.value[selectedSolutionIdx.value] || solutions.value[0]
})
const methodMeta = computed(() => METHOD_META[configForm.ppMethod] || { ga: true, useAdd1Add2: true, useAdd3: false, threshold: 0.74, editable: ['D0', 'T0', 'D2'] })
const feasibleThreshold = computed(() => Number(methodMeta.value.threshold || 0.74))
const displayIsFeasible = computed(() => solutions.value.some(s => Number(s?.fitness || 0) >= feasibleThreshold.value - 1e-6))
const editableKeys = computed(() => methodMeta.value.editable || [])

const showFallback1 = computed(() => (
  configForm.ppMethod === 'Taper+TP抽+扩口' && solutions.value.length > 0 && !displayIsFeasible.value
))
const showFallback2 = computed(() => (
  configForm.ppMethod === '普通抽+TP抽+Taper+扩口' && solutions.value.length > 0 && !displayIsFeasible.value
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

function hasKey(obj, key) {
  return !!obj && Object.prototype.hasOwnProperty.call(obj, key)
}
function canEdit(key) {
  return editing.value && editableKeys.value.includes(key) && hasKey(selectedSolution.value, key)
}
function normalizeSolutions(items = []) {
  return [...items].sort((a, b) => Number(b?.fitness || -Infinity) - Number(a?.fitness || -Infinity))
}
function normalizeProcessKey(processes) {
  return PROCESS_ORDER.filter(k => (processes || []).includes(k)).join('+')
}
function syncMethodFromProcesses() {
  const key = normalizeProcessKey(selectedProcesses.value)
  configForm.ppMethod = PROCESS_KEY_TO_METHOD[key] || ''
}
function formatAreaChange(v) {
  if (!v) return '-'
  if (typeof v === 'number') return `${v.toFixed(2)}%`
  return Object.entries(v).map(([k, x]) => `${k}:${Number(x).toFixed(2)}%`).join(' / ')
}
function formatExt(v) {
  if (!v) return '-'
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
  const method = forceMethod || configForm.ppMethod
  configForm.ppMethod = method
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
        const rr = await ppApi.optimizeResult(taskId.value)
        if (rr.data.success && rr.data.result) {
          const r = rr.data.result
          solutions.value = normalizeSolutions(r.solutions || [])
          selectedSolutionIdx.value = 0
          status.value = r.status || ''
          isFeasible.value = !!r.is_feasible
          warningText.value = r.warning || ''
          fitnessHistory.value = r.fitness_history || { best: [], average: [] }
          editing.value = false
          if (solutions.value.length) ElMessage.success(`优化完成：${solutions.value.length} 个方案`)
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
      pp_method: configForm.ppMethod,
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
  } catch (e) {
    ElMessage.error(e.response?.data?.message || '重算失败')
  } finally {
    recalcing.value = false
  }
}

watch(selectedSolutionIdx, () => {
  if (editing.value) syncEditModel()
})
watch(selectedProcesses, () => {
  syncMethodFromProcesses()
}, { deep: true })
watch(() => configForm.ppMethod, (m) => {
  if (METHOD_TO_PROCESS[m]) {
    selectedProcesses.value = [...METHOD_TO_PROCESS[m]]
  }
  const p = METHOD_PRESETS[m]
  if (!p) return
  configForm.dPrecision = p.dPrecision
  configForm.tPrecision = p.tPrecision
  configForm.lPrecision = p.lPrecision
  configForm.add1 = p.add1
  configForm.add2 = p.add2
  configForm.add3 = p.add3
  editing.value = false
})
watch(() => props.sessionId, () => {
  if (!props.sessionId) {
    solutions.value = []
    progressPct.value = 0
    progressMessage.value = ''
    taskId.value = null
    editing.value = false
  }
})

onMounted(async () => {
  syncMethodFromProcesses()
})
</script>

<style scoped>
.tab3-container { display: flex; flex-direction: column; gap: 16px; padding: 16px; }
.config-card, .progress-card, .results-card { max-width: 1200px; }
.card-header { display: flex; justify-content: space-between; align-items: center; }
.warn-line { margin-top: 8px; }
.mode-quick-select { margin-bottom: 10px; display: flex; flex-direction: column; gap: 8px; }
.mode-group { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.mode-group-title { font-size: 12px; color: #606266; min-width: 88px; }
.mode-desc { margin-top: 6px; }
.fallback-buttons { margin-top: 8px; display: flex; gap: 8px; }
.solution-row { display: flex; gap: 8px; align-items: center; margin-bottom: 12px; flex-wrap: wrap; }
.solution-detail { padding: 6px 0; }
.chart-container { margin-top: 16px; background: #fafafa; border-radius: 4px; padding: 12px; }
</style>
