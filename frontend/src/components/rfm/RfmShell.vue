<template>
  <div class="rfm-shell">
    <!-- Source picker -->
    <el-card class="section-card">
      <template #header><span>数据来源</span></template>
      <el-tabs v-model="sourceTab">
        <el-tab-pane label="上传STL" name="upload">
          <el-upload
            :auto-upload="false"
            :limit="1"
            accept=".stl"
            :on-change="handleFileChange"
          >
            <template #trigger>
              <el-button type="primary">选择STL文件</el-button>
            </template>
            <template #tip>
              <div class="el-upload__tip">请选择STL文件</div>
            </template>
          </el-upload>
          <el-button type="primary" @click="handleUpload" :loading="loading" :disabled="!selectedFile" style="margin-top:8px">
            上传并分析
          </el-button>
        </el-tab-pane>
        <el-tab-pane v-if="prevOp" :label="`从${prevOpLabel}加载`" name="previous">
          <el-select v-model="selectedPrevModel" placeholder="选择模型" style="width:100%">
            <el-option v-for="m in prevModels" :key="m" :label="m" :value="m" />
          </el-select>
          <el-button type="primary" @click="handleLoadPrevious" :loading="loading" :disabled="!selectedPrevModel" style="margin-top:8px">
            加载
          </el-button>
        </el-tab-pane>
      </el-tabs>
    </el-card>

    <!-- STL Viewer + Sections -->
    <el-card v-if="sessionId" class="section-card">
      <template #header><span>模型预览</span></template>
      <el-row :gutter="16">
        <el-col :span="16">
          <StlViewer :url="stlUrl" height="400px" />
        </el-col>
        <el-col :span="8">
          <div class="section-info">
            <h4>截面信息</h4>
            <p>截面数量: {{ numSections }}</p>
            <div v-if="sections.length > 0">
              <p>前3个截面预览:</p>
              <ul>
                <li v-for="(sec, idx) in sections.slice(0, 3)" :key="idx">
                  截面{{ idx + 1 }}: {{ sec.length }} 个点
                </li>
              </ul>
            </div>
          </div>
        </el-col>
      </el-row>
    </el-card>

    <!-- Judgement table -->
    <el-card v-if="judgement.length > 0" class="section-card">
      <template #header>
        <div class="card-header">
          <span>截面判断</span>
          <el-button type="primary" size="small" @click="handleComputeJudgement">重新计算</el-button>
        </div>
      </template>
      <el-table :data="judgementTableData" border size="small" max-height="300">
        <el-table-column prop="index" label="截面" width="80" />
        <el-table-column prop="needProcess" label="需要处理" width="120">
          <template #default="{ row }">
            <el-switch v-model="row.needProcess" @change="onJudgementChange(row)" />
          </template>
        </el-table-column>
        <el-table-column prop="perimeter" label="周长(mm)" width="120" />
      </el-table>
    </el-card>

    <!-- Config form (slot for operation-specific params) -->
    <el-card v-if="sessionId" class="section-card">
      <template #header><span>操作参数</span></template>
      <slot :config="config" />
      <el-button type="primary" @click="handleProcess" :loading="processing" style="margin-top:8px">
        执行处理
      </el-button>
    </el-card>

    <!-- Generate + Save + Download -->
    <el-card v-if="processed" class="section-card">
      <template #header><span>生成结果</span></template>
      <el-button type="success" @click="handleGenerate" :loading="generating">生成模型</el-button>
      <el-button type="primary" @click="handleSave" :loading="saving">保存到数据库</el-button>
      <el-button type="warning" @click="handleDownload" :disabled="!generated">下载STL</el-button>
    </el-card>
  </div>
</template>

<script setup>
import { ref, reactive, computed, watch, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import axios from 'axios'
import StlViewer from '@/components/StlViewer.vue'

const props = defineProps({
  operation: { type: String, required: true },
  prevOp: { type: String, default: '' },
  prevOpLabel: { type: String, default: '前序操作' },
})

const emit = defineEmits(['processed', 'generated'])

const sourceTab = ref('upload')
const selectedFile = ref(null)
const selectedPrevModel = ref('')
const sessionId = ref('')
const loading = ref(false)
const processing = ref(false)
const generating = ref(false)
const saving = ref(false)
const processed = ref(false)
const generated = ref(false)
const numSections = ref(0)
const sections = ref([])
const judgement = ref([])
const prevModels = ref([])
const stlUrl = ref('')

const config = reactive({})
const judgementTableData = computed(() => {
  return judgement.value.map((val, idx) => ({
    index: idx + 1,
    needProcess: val,
    perimeter: '-',
  }))
})

onMounted(async () => {
  if (props.prevOp) {
    try {
      const res = await axios.get(`/api/rfm/${props.prevOp}/saved-models`)
      if (res.data.success) prevModels.value = res.data.models || []
    } catch {
      // previous models endpoint may not exist for all ops
    }
  }
})

function handleFileChange(file) {
  selectedFile.value = file.raw
}

async function handleUpload() {
  if (!selectedFile.value) return
  loading.value = true
  try {
    const formData = new FormData()
    formData.append('file', selectedFile.value)
    formData.append('operation', props.operation)
    const res = await axios.post('/api/rfm/upload', formData, {
      headers: { 'Content-Type': 'multipart/form-data' }
    })
    if (res.data.success) {
      sessionId.value = res.data.session_id
      ElMessage.success('上传成功')
      await handleAnalyze()
    } else {
      ElMessage.error(res.data.message)
    }
  } catch (e) {
    ElMessage.error('上传失败')
  } finally {
    loading.value = false
  }
}

async function handleAnalyze() {
  try {
    const res = await axios.post('/api/rfm/analyze', { session_id: sessionId.value })
    if (res.data.success) {
      numSections.value = res.data.num_sections
      sections.value = res.data.sections_preview || []
    }
  } catch (e) {
    ElMessage.error('分析失败')
  }
}

async function handleLoadPrevious() {
  if (!selectedPrevModel.value) return
  loading.value = true
  try {
    const res = await axios.post(`/api/rfm/${props.operation}/load-previous`, {
      model_name: selectedPrevModel.value
    })
    if (res.data.success) {
      sessionId.value = res.data.session_id
      numSections.value = res.data.num_sections
      ElMessage.success('加载成功')
      await handleAnalyze()
    } else {
      ElMessage.error(res.data.message)
    }
  } catch (e) {
    ElMessage.error('加载失败')
  } finally {
    loading.value = false
  }
}

async function handleComputeJudgement() {
  try {
    const res = await axios.post(`/api/rfm/${props.operation}/judgement`, {
      session_id: sessionId.value,
      config: { ...config }
    })
    if (res.data.success) {
      judgement.value = res.data.judgement
      ElMessage.success('判断计算完成')
    }
  } catch (e) {
    ElMessage.error('判断计算失败')
  }
}

async function handleProcess() {
  processing.value = true
  try {
    const res = await axios.post('/api/rfm/process', {
      session_id: sessionId.value,
      config: { ...config }
    })
    if (res.data.success) {
      processed.value = true
      emit('processed')
      ElMessage.success('处理完成')
    } else {
      ElMessage.error(res.data.message)
    }
  } catch (e) {
    ElMessage.error('处理失败')
  } finally {
    processing.value = false
  }
}

async function handleGenerate() {
  generating.value = true
  try {
    const res = await axios.post('/api/rfm/generate', {
      session_id: sessionId.value
    })
    if (res.data.success) {
      generated.value = true
      stlUrl.value = `/api/rfm/download/${sessionId.value}`
      emit('generated')
      ElMessage.success('模型生成完成')
    } else {
      ElMessage.error(res.data.message)
    }
  } catch (e) {
    ElMessage.error('模型生成失败')
  } finally {
    generating.value = false
  }
}

async function handleSave() {
  saving.value = true
  try {
    const res = await axios.post('/api/rfm/save', {
      session_id: sessionId.value
    })
    if (res.data.success) ElMessage.success('保存成功')
    else ElMessage.error(res.data.message)
  } catch (e) {
    ElMessage.error('保存失败')
  } finally {
    saving.value = false
  }
}

async function handleDownload() {
  if (!sessionId.value) return
  window.open(`/api/rfm/download/${sessionId.value}`, '_blank')
}

function onJudgementChange(row) {
  const idx = row.index - 1
  if (idx >= 0 && idx < judgement.value.length) {
    judgement.value[idx] = row.needProcess
  }
}
</script>

<style scoped>
.rfm-shell { display: flex; flex-direction: column; gap: 16px; padding: 16px; }
.section-card { max-width: 1200px; }
.card-header { display: flex; justify-content: space-between; align-items: center; }
.section-info h4 { margin-bottom: 8px; }
.section-info ul { list-style: none; padding-left: 0; }
.section-info li { padding: 4px 0; border-bottom: 1px solid #eee; }
</style>
