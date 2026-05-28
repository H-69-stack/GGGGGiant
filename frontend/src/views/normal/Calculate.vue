<template>
  <div class="page-container">
    <el-card class="page-card">
      <template #header>
        <div class="card-header">
          <span>Normal 模具参数计算</span>
        </div>
      </template>

      <!-- Step 1: Upload & Config -->
      <el-form :model="form" label-width="120px" class="calc-form">
        <el-row :gutter="20">
          <el-col :span="12">
            <el-form-item label="管件DXF文件">
              <el-upload
                ref="uploadRef"
                :auto-upload="false"
                :limit="1"
                accept=".dxf"
                :on-change="handleFileChange"
                :on-remove="handleFileRemove"
              >
                <template #trigger>
                  <el-button type="primary">选择文件</el-button>
                </template>
                <template #tip>
                  <div class="el-upload__tip">请上传管件标准DXF文件</div>
                </template>
              </el-upload>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="机台类型">
              <el-select v-model="form.machineType" placeholder="选择机台">
                <el-option v-for="mt in machineTypes" :key="mt" :label="mt" :value="mt" />
              </el-select>
            </el-form-item>
            <el-form-item label="Normal Add">
              <el-switch v-model="form.normalAdd" />
            </el-form-item>
          </el-col>
        </el-row>

        <!-- Tube params table (shown after load) -->
        <div v-if="tubeParams.length > 0" class="section">
          <h4>管件参数</h4>
          <el-table :data="tubeParams" border size="small" max-height="300">
            <el-table-column prop="参数" label="参数" width="200" />
            <el-table-column prop="值" label="值">
              <template #default="{ row }">
                <el-input v-model="row['值']" size="small" />
              </template>
            </el-table-column>
          </el-table>
        </div>

        <!-- Mold Selection -->
        <div class="section">
          <h4>模具选择</h4>
          <el-checkbox-group v-model="form.moldList">
            <el-checkbox
              v-for="mold in availableMolds"
              :key="mold"
              :label="mold"
            >{{ mold }}</el-checkbox>
          </el-checkbox-group>
        </div>

        <el-form-item>
          <el-button type="primary" @click="handleLoad" :loading="loadingLoad" :disabled="!selectedFile">
            加载管件
          </el-button>
          <el-button type="success" @click="handleCalculate" :loading="loadingCalc" :disabled="tubeParams.length === 0">
            计算
          </el-button>
        </el-form-item>
      </el-form>
    </el-card>

    <!-- Results -->
    <el-card v-if="results" class="page-card" style="margin-top: 16px;">
      <template #header>
        <div class="card-header">
          <span>计算结果</span>
          <div>
            <el-button type="primary" size="small" @click="handleSave" :loading="loadingSave">保存到数据库</el-button>
            <el-button type="warning" size="small" @click="handleExport" :loading="loadingExport">导出ZIP</el-button>
          </div>
        </div>
      </template>

      <el-tabs v-model="activeTab">
        <el-tab-pane
          v-for="(moldData, moldName) in results"
          :key="moldName"
          :label="moldName"
          :name="moldName"
        >
          <el-table :data="moldData" border size="small" max-height="400">
            <el-table-column prop="参数" label="参数" width="200" />
            <el-table-column prop="值" label="值">
              <template #default="{ row }">
                <el-input v-model="row['值']" size="small" @change="onParamChange(moldName, row)" />
              </template>
            </el-table-column>
            <el-table-column prop="描述" label="描述" />
          </el-table>
        </el-tab-pane>
      </el-tabs>
    </el-card>
  </div>
</template>

<script setup>
import { ref, reactive, computed, onMounted, watch } from 'vue'
import { ElMessage } from 'element-plus'
import axios from 'axios'

const form = reactive({
  machineType: 'DC0124',
  normalAdd: false,
  moldList: []
})

const selectedFile = ref(null)
const tubeParams = ref([])
const results = ref(null)
const activeTab = ref('')
const allMoldsMap = ref({})

const availableMolds = computed(() => {
  return allMoldsMap.value[form.machineType] || []
})

const machineTypes = computed(() => {
  return Object.keys(allMoldsMap.value)
})

const loadingLoad = ref(false)
const loadingCalc = ref(false)
const loadingSave = ref(false)
const loadingExport = ref(false)

onMounted(async () => {
  try {
    const res = await axios.get('/api/normal/mold-options')
    if (res.data.success) {
      allMoldsMap.value = res.data.molds
      form.moldList = [...(allMoldsMap.value[form.machineType] || [])]
    }
  } catch (e) {
    console.error('Failed to load mold options', e)
  }
})

watch(() => form.machineType, (newType) => {
  form.moldList = [...(allMoldsMap.value[newType] || [])]
})

function handleFileChange(file) {
  selectedFile.value = file.raw
}

function handleFileRemove() {
  selectedFile.value = null
  tubeParams.value = []
}

async function handleLoad() {
  if (!selectedFile.value) return
  loadingLoad.value = true
  try {
    const formData = new FormData()
    formData.append('file', selectedFile.value)
    const res = await axios.post('/api/normal/load', formData, {
      headers: { 'Content-Type': 'multipart/form-data' }
    })
    if (res.data.success) {
      tubeParams.value = res.data.params_table || []
      ElMessage.success('管件参数加载成功')
    } else {
      ElMessage.error(res.data.message || '加载失败')
    }
  } catch (e) {
    ElMessage.error(e.response?.data?.message || '加载失败')
  } finally {
    loadingLoad.value = false
  }
}

async function handleCalculate() {
  loadingCalc.value = true
  try {
    const res = await axios.post('/api/normal/calculate', {
      tube_params: tubeParams.value,
      user_name: localStorage.getItem('username') || '/',
      normal_add: form.normalAdd,
      mold_list: form.moldList,
      machine_type: form.machineType
    })
    if (res.data.success) {
      results.value = res.data.molds
      const keys = Object.keys(res.data.molds)
      if (keys.length > 0) activeTab.value = keys[0]
      ElMessage.success('计算完成')
    } else {
      ElMessage.error(res.data.message || '计算失败')
    }
  } catch (e) {
    ElMessage.error(e.response?.data?.message || '计算失败')
  } finally {
    loadingCalc.value = false
  }
}

function onParamChange(moldName, row) {
  // Could call modify endpoint for real-time recalculation
}

async function handleSave() {
  loadingSave.value = true
  try {
    const res = await axios.post('/api/normal/save', {
      tube_params: tubeParams.value,
      molds: results.value,
      machine_type: form.machineType
    })
    if (res.data.success) {
      ElMessage.success(res.data.message || '保存成功')
    } else {
      ElMessage.error(res.data.message || '保存失败')
    }
  } catch (e) {
    ElMessage.error('保存失败')
  } finally {
    loadingSave.value = false
  }
}

async function handleExport() {
  loadingExport.value = true
  try {
    const res = await axios.post('/api/normal/export', {
      tube_params: tubeParams.value,
      user_name: localStorage.getItem('username') || '/',
      normal_add: form.normalAdd,
      mold_list: form.moldList,
      machine_type: form.machineType
    }, { responseType: 'blob' })

    const url = window.URL.createObjectURL(new Blob([res.data]))
    const link = document.createElement('a')
    link.href = url
    link.setAttribute('download', 'mold_export.zip')
    document.body.appendChild(link)
    link.click()
    link.remove()
    window.URL.revokeObjectURL(url)
    ElMessage.success('导出成功')
  } catch (e) {
    ElMessage.error('导出失败')
  } finally {
    loadingExport.value = false
  }
}
</script>

<style scoped>
.calc-form {
  max-width: 900px;
}
.section {
  margin: 20px 0;
}
.section h4 {
  margin-bottom: 12px;
  color: var(--primary-color);
}
.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
</style>
