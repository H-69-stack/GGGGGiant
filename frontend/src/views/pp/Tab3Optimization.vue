<template>
  <div class="tab3-container">
    <!-- GA Parameters -->
    <el-card class="config-card">
      <template #header>
        <div class="card-header">
          <span>工艺参数优化</span>
          <el-tag v-if="isFeasible" type="success" size="small">可行解</el-tag>
          <el-tag v-else-if="status === 'error'" type="danger" size="small">错误</el-tag>
        </div>
      </template>

      <el-form :model="configForm" label-width="120px" inline>
        <el-form-item label="种群大小">
          <el-input-number v-model="configForm.populationSize" :min="100" :max="1000" :step="50" size="small" />
        </el-form-item>
        <el-form-item label="迭代代数">
          <el-input-number v-model="configForm.generations" :min="100" :max="1000" :step="50" size="small" />
        </el-form-item>
        <el-form-item label="重复次数">
          <el-input-number v-model="configForm.repetitions" :min="1" :max="5" size="small" />
        </el-form-item>
        <el-form-item label="余量1">
          <el-input-number v-model="configForm.add1" :min="0" :max="100" :step="5" size="small" />
        </el-form-item>
        <el-form-item label="余量2">
          <el-input-number v-model="configForm.add2" :min="0" :max="100" :step="5" size="small" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" @click="startOptimization" :loading="optimizing" :disabled="!sessionId">
            开始优化
          </el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <!-- Progress -->
    <el-card v-if="optimizing || progressMessage" class="progress-card">
      <el-progress
        :percentage="Math.round(progressPct)"
        :status="progressPct >= 100 ? 'success' : ''"
        :format="() => progressMessage"
      />
    </el-card>

    <!-- Results -->
    <el-card v-if="solutions.length > 0" class="results-card">
      <template #header>
        <div class="card-header">
          <span>优化方案</span>
          <el-tag v-if="isFeasible" type="success">可行解 (fitness ≥ 0.74)</el-tag>
          <el-tag v-else type="warning">建议调整参数后重试</el-tag>
        </div>
      </template>

      <!-- Solution selector -->
      <el-select v-model="selectedSolutionIdx" @change="onSolutionChange" size="small" style="margin-bottom: 16px">
        <el-option
          v-for="(sol, idx) in solutions"
          :key="idx"
          :label="sol.name || `方案${idx + 1}`"
          :value="idx"
        />
      </el-select>

      <div v-if="selectedSolution" class="solution-detail">
        <el-row :gutter="16">
          <el-col :span="8">
            <el-descriptions title="素材参数" :column="1" border size="small">
              <el-descriptions-item label="D0 (素材外径)">{{ selectedSolution.D0 }}</el-descriptions-item>
              <el-descriptions-item label="T0 (素材壁厚)">{{ selectedSolution.T0 }}</el-descriptions-item>
              <el-descriptions-item label="L0 (素材长度)">{{ selectedSolution.L0 }}</el-descriptions-item>
            </el-descriptions>
          </el-col>
          <el-col :span="8">
            <el-descriptions title="工艺参数" :column="1" border size="small">
              <el-descriptions-item label="D1 (扩口大径)">{{ selectedSolution.D1 }}</el-descriptions-item>
              <el-descriptions-item label="D2 (TP抽小径)">{{ selectedSolution.D2 }}</el-descriptions-item>
              <el-descriptions-item label="D3 (Taper小径)">{{ selectedSolution.D3 }}</el-descriptions-item>
            </el-descriptions>
          </el-col>
          <el-col :span="8">
            <el-descriptions title="分段长度" :column="1" border size="small">
              <el-descriptions-item label="L1 (扩口段)">{{ selectedSolution.L1 }}</el-descriptions-item>
              <el-descriptions-item label="L2 (TP抽段)">{{ selectedSolution.L2 }}</el-descriptions-item>
              <el-descriptions-item label="L3 (Taper段)">{{ selectedSolution.L3 }}</el-descriptions-item>
              <el-descriptions-item label="L4 (直线段)">{{ selectedSolution.L4 }}</el-descriptions-item>
            </el-descriptions>
          </el-col>
        </el-row>

        <el-row :gutter="16" style="margin-top: 16px">
          <el-col :span="12">
            <el-descriptions title="优化指标" :column="1" border size="small">
              <el-descriptions-item label="适应度">{{ selectedSolution.fitness }}</el-descriptions-item>
              <el-descriptions-item label="截面积变化率(%)">{{ selectedSolution.area_change_rate }}</el-descriptions-item>
              <el-descriptions-item label="外延伸率(%)">{{ selectedSolution.outer_extension_ratio }}</el-descriptions-item>
            </el-descriptions>
          </el-col>
        </el-row>

        <!-- Fitness chart -->
        <div class="chart-container">
          <PlotlyChart :figure="fitnessChart" />
        </div>
      </div>
    </el-card>
  </div>
</template>

<script setup>
import { ref, reactive, computed, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { ppApi } from '@/api/pp'
import PlotlyChart from '@/components/PlotlyChart.vue'

const props = defineProps({
  sessionId: { type: String, default: '' }
})

const optimizing = ref(false)
const progressPct = ref(0)
const progressMessage = ref('')
const solutions = ref([])
const selectedSolutionIdx = ref(0)
const isFeasible = ref(false)
const status = ref('')
const taskId = ref(null)
const fitnessHistory = ref({ best: [], average: [] })

const configForm = reactive({
  populationSize: 300,
  generations: 200,
  repetitions: 1,
  add1: 10,
  add2: 10,
})

const selectedSolution = computed(() => {
  if (solutions.value.length === 0) return null
  return solutions.value[selectedSolutionIdx.value] || solutions.value[0]
})

const fitnessChart = computed(() => {
  const best = fitnessHistory.value.best || []
  const avg = fitnessHistory.value.average || []
  if (best.length === 0) return null

  return {
    data: [
      { y: best, type: 'scatter', mode: 'lines', name: '最佳适应度', line: { color: '#409EFF' } },
      { y: avg, type: 'scatter', mode: 'lines', name: '平均适应度', line: { color: '#E6A23C' } },
    ],
    layout: {
      title: '适应度变化曲线',
      xaxis: { title: '迭代代数' },
      yaxis: { title: '适应度' },
      height: 300,
      margin: { t: 30, b: 40, l: 60, r: 20 },
    }
  }
})

function onSolutionChange() {
  // Trigger reactivity
}

async function startOptimization() {
  if (!props.sessionId) {
    ElMessage.warning('请先完成TAB1/TAB2分析')
    return
  }

  optimizing.value = true
  progressPct.value = 0
  progressMessage.value = '启动优化...'

  try {
    const res = await ppApi.optimize({
      session_id: props.sessionId,
      population_size: configForm.populationSize,
      generations: configForm.generations,
      repetitions: configForm.repetitions,
      add1: configForm.add1,
      add2: configForm.add2,
    })

    if (!res.data.success) {
      ElMessage.error(res.data.message || '优化启动失败')
      optimizing.value = false
      return
    }

    taskId.value = res.data.task_id
    await pollOptimizeStatus()

  } catch (e) {
    ElMessage.error(e.response?.data?.message || '优化启动失败')
    optimizing.value = false
  }
}

async function pollOptimizeStatus() {
  if (!taskId.value) return

  const poll = async () => {
    try {
      const res = await ppApi.optimizeStatus(taskId.value)
      if (!res.data.success) return

      const progress = res.data.progress
      progressPct.value = progress.pct || 0
      progressMessage.value = progress.message || ''

      if (progress.done) {
        optimizing.value = false
        // Fetch the result
        const resultRes = await ppApi.optimizeResult(taskId.value)
        if (resultRes.data.success && resultRes.data.result) {
          const result = resultRes.data.result
          solutions.value = result.solutions || []
          isFeasible.value = result.is_feasible || false
          status.value = result.status || ''
          fitnessHistory.value = result.fitness_history || { best: [], average: [] }
          if (solutions.value.length > 0) {
            selectedSolutionIdx.value = 0
            ElMessage.success(`优化完成，找到 ${solutions.value.length} 个方案`)
          }
        } else if (resultRes.data.error) {
          ElMessage.error(resultRes.data.message || '优化失败')
        }
        return
      }

      // Continue polling
      setTimeout(poll, 1000)
    } catch (e) {
      optimizing.value = false
      ElMessage.error('轮询优化状态失败')
    }
  }

  setTimeout(poll, 1000)
}

// Watch for sessionId changes to reset state
watch(() => props.sessionId, () => {
  if (!props.sessionId) {
    solutions.value = []
    progressPct.value = 0
    progressMessage.value = ''
    taskId.value = null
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
.config-card, .progress-card, .results-card {
  max-width: 1200px;
}
.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.solution-detail {
  padding: 8px 0;
}
.chart-container {
  margin-top: 16px;
  background: #fafafa;
  border-radius: 4px;
  padding: 12px;
}
</style>
