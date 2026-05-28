<template>
  <div class="page-container">
    <el-card class="page-card">
      <template #header>
        <span>STL文件读取与分析</span>
      </template>

      <el-form label-width="120px">
        <el-form-item label="STL文件">
          <el-upload
            drag
            :auto-upload="false"
            :limit="1"
            accept=".stl,.STL"
            :on-change="handleFileChange"
            :on-remove="handleFileRemove"
          >
            <div class="upload-area">
              <el-icon class="el-icon--upload"><upload-filled /></el-icon>
              <div class="el-upload__text">拖拽 STL 文件到此处，或 <em>点击选择文件</em></div>
            </div>
          </el-upload>
        </el-form-item>

        <el-form-item>
          <el-button type="primary" @click="handleAnalyze" :loading="loadingAnalyze" :disabled="!selectedFile">
            分析STL
          </el-button>
        </el-form-item>
      </el-form>

      <div v-if="analysisData" class="section">
        <h4>模型信息</h4>
        <el-descriptions :column="3" border>
          <el-descriptions-item label="文件名">{{ analysisData.filename }}</el-descriptions-item>
          <el-descriptions-item label="顶点数">{{ analysisData.vertexCount?.toLocaleString() }}</el-descriptions-item>
          <el-descriptions-item label="面数">{{ analysisData.faceCount?.toLocaleString() }}</el-descriptions-item>
          <el-descriptions-item label="体积">{{ (analysisData.volume / 1000)?.toFixed(2) }} cm³</el-descriptions-item>
          <el-descriptions-item label="中心线长度">{{ analysisData.centerlineLength?.toFixed(1) }} mm</el-descriptions-item>
          <el-descriptions-item label="是否弯管">{{ analysisData.isBended ? '是' : '否' }}</el-descriptions-item>
        </el-descriptions>
      </div>

      <div v-if="analysisData" class="section">
        <h4>3D预览</h4>
        <div class="viewer-container">
          <StlViewer :mesh-data="viewerData" v-if="viewerData" />
        </div>
      </div>

      <div v-if="analysisData" class="section">
        <h4>截面周长数据</h4>
        <el-table :data="analysisData.perimeterData" border size="small" max-height="300">
          <el-table-column prop="序号" label="序号" width="60" />
          <el-table-column prop="中心线长度" label="中心线长度 (mm)" width="140" />
          <el-table-column prop="外径周长" label="外径周长 (mm)" width="140" />
          <el-table-column prop="截面宽度" label="截面宽度 (mm)" width="140" />
          <el-table-column prop="截面长度" label="截面长度 (mm)" width="140" />
          <el-table-column prop="位置百分比" label="位置百分比 (%)" width="140" />
        </el-table>
      </div>
    </el-card>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import { UploadFilled } from '@element-plus/icons-vue'
import StlViewer from '../components/StlViewer.vue'

const selectedFile = ref(null)
const analysisData = ref(null)
const viewerData = ref(null)
const loadingAnalyze = ref(false)

function handleFileChange(file) { selectedFile.value = file.raw }
function handleFileRemove() { selectedFile.value = null; analysisData.value = null; viewerData.value = null }

async function handleAnalyze() {
  if (!selectedFile.value) return
  loadingAnalyze.value = true
  try {
    // Use the PP upload endpoint which already does STL analysis
    const formData = new FormData()
    formData.append('file', selectedFile.value)
    const res = await fetch('/api/pp/upload', {
      method: 'POST',
      body: formData
    })
    const data = await res.json()
    if (data.success) {
      // Extract analysis from the response
      const modelInfo = data.model_info || {}
      const centerlineInfo = modelInfo.centerline_info || {}
      const perimeterData = (data.perimeter_data || []).map((d, i) => ({
        序号: i + 1,
        中心线长度: d.position?.toFixed(1) || 0,
        外径周长: d.perimeter?.toFixed(2) || 0,
        截面宽度: d.width?.toFixed(2) || 0,
        截面长度: d.length?.toFixed(2) || 0,
        位置百分比: d.percentage?.toFixed(1) || 0
      }))

      analysisData.value = {
        filename: data.filename || selectedFile.value.name,
        vertexCount: modelInfo.vertex_count || 0,
        faceCount: modelInfo.face_count || 0,
        volume: modelInfo.volume || 0,
        centerlineLength: modelInfo.total_length || 0,
        isBended: data.is_bended || false,
        perimeterData
      }

      // Build viewer data from mesh data
      if (modelInfo.mesh_data) {
        viewerData.value = modelInfo.mesh_data
      }

      ElMessage.success('分析完成')
    } else {
      ElMessage.error(data.message || '分析失败')
    }
  } catch (e) {
    ElMessage.error('分析失败: ' + e.message)
  } finally {
    loadingAnalyze.value = false
  }
}
</script>

<style scoped>
.section { margin: 24px 0; }
.section h4 { margin-bottom: 12px; color: var(--el-color-primary); }
.viewer-container {
  height: 500px;
  border: 1px solid var(--el-border-color);
  border-radius: 4px;
}
.upload-area {
  text-align: center;
  padding: 20px;
}
</style>
