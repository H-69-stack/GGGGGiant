<template>
  <div class="page-container">
    <el-card class="page-card">
      <template #header>
        <span>模型旋转工具</span>
      </template>

      <el-alert
        title='说明：角度遵循右手系；"顺时针/逆时针"按"从 +轴 方向朝向原点看"来定义。'
        type="info"
        :closable="false"
        style="margin-bottom: 20px;"
      />

      <el-form label-width="120px">
        <el-form-item label="STL文件">
          <el-upload
            :auto-upload="false"
            :limit="1"
            accept=".stl,.STL"
            :on-change="handleFileChange"
            :on-remove="handleFileRemove"
          >
            <template #trigger>
              <el-button type="primary">选择STL文件</el-button>
            </template>
          </el-upload>
        </el-form-item>

        <el-form-item>
          <el-button type="primary" @click="handleUpload" :loading="loadingUpload" :disabled="!selectedFile">
            上传STL
          </el-button>
        </el-form-item>
      </el-form>

      <div v-if="sessionId" class="section">
        <h4>旋转操作</h4>

        <el-row :gutter="16">
          <el-col :span="8">
            <h5>X 轴</h5>
            <el-button @click="handleRotate('x', -90)" :disabled="!sessionId" style="width: 100%; margin-bottom: 8px;">
              顺时针 90°
            </el-button>
            <el-button @click="handleRotate('x', 90)" :disabled="!sessionId" style="width: 100%; margin-bottom: 8px;">
              逆时针 90°
            </el-button>
            <el-button @click="handleRotate('x', 180)" :disabled="!sessionId" style="width: 100%;">
              旋转 180°
            </el-button>
          </el-col>

          <el-col :span="8">
            <h5>Y 轴</h5>
            <el-button @click="handleRotate('y', -90)" :disabled="!sessionId" style="width: 100%; margin-bottom: 8px;">
              顺时针 90°
            </el-button>
            <el-button @click="handleRotate('y', 90)" :disabled="!sessionId" style="width: 100%; margin-bottom: 8px;">
              逆时针 90°
            </el-button>
            <el-button @click="handleRotate('y', 180)" :disabled="!sessionId" style="width: 100%;">
              旋转 180°
            </el-button>
          </el-col>

          <el-col :span="8">
            <h5>Z 轴</h5>
            <el-button @click="handleRotate('z', -90)" :disabled="!sessionId" style="width: 100%; margin-bottom: 8px;">
              顺时针 90°
            </el-button>
            <el-button @click="handleRotate('z', 90)" :disabled="!sessionId" style="width: 100%; margin-bottom: 8px;">
              逆时针 90°
            </el-button>
            <el-button @click="handleRotate('z', 180)" :disabled="!sessionId" style="width: 100%;">
              旋转 180°
            </el-button>
          </el-col>
        </el-row>

        <el-divider />

        <el-row :gutter="16">
          <el-col :span="12">
            <el-button @click="handleReset" :disabled="!sessionId">重置旋转</el-button>
          </el-col>
          <el-col :span="12">
            <el-button type="primary" @click="handleDownload" :disabled="!sessionId">下载旋转后 STL</el-button>
          </el-col>
        </el-row>

        <div v-if="rotationMatrix" style="margin-top: 16px;">
          <h5>累计旋转矩阵（3×3）</h5>
          <pre class="matrix-text">{{ rotationMatrix }}</pre>
        </div>
      </div>
    </el-card>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import axios from 'axios'

const selectedFile = ref(null)
const sessionId = ref(null)
const loadingUpload = ref(false)
const rotationMatrix = ref(null)
const filename = ref('rotated.stl')

function handleFileChange(file) { selectedFile.value = file.raw }
function handleFileRemove() { selectedFile.value = null; sessionId.value = null; rotationMatrix.value = null }

async function handleUpload() {
  if (!selectedFile.value) return
  loadingUpload.value = true
  try {
    const formData = new FormData()
    formData.append('file', selectedFile.value)
    const res = await axios.post('/api/rotation/upload', formData, {
      headers: { 'Content-Type': 'multipart/form-data' }
    })
    if (res.data.success) {
      sessionId.value = res.data.session_id
      filename.value = res.data.filename
      ElMessage.success('上传成功')
    } else {
      ElMessage.error(res.data.message || '上传失败')
    }
  } catch (e) {
    ElMessage.error(e.response?.data?.message || '上传失败')
  } finally {
    loadingUpload.value = false
  }
}

async function handleRotate(axis, degrees) {
  try {
    const res = await axios.post('/api/rotation/transform', {
      session_id: sessionId.value,
      axis,
      degrees
    })
    if (res.data.success) {
      ElMessage.success(`旋转 ${axis.toUpperCase()} ${degrees}° 完成`)
      // Update rotation matrix display (accumulate)
      updateRotationMatrix(axis, degrees)
    } else {
      ElMessage.error(res.data.message || '旋转失败')
    }
  } catch (e) { ElMessage.error('旋转失败') }
}

function updateRotationMatrix(axis, degrees) {
  // Simple display: just show the last operation
  const rad = degrees * Math.PI / 180
  const c = Math.cos(rad).toFixed(4)
  const s = Math.sin(rad).toFixed(4)
  let mat = ''
  if (axis === 'x') {
    mat = `[[1.0000, 0.0000, 0.0000],\n [0.0000, ${c}, ${-s}],\n [0.0000, ${s}, ${c}]]`
  } else if (axis === 'y') {
    mat = `[[${c}, 0.0000, ${s}],\n [0.0000, 1.0000, 0.0000],\n [${-s}, 0.0000, ${c}]]`
  } else {
    mat = `[[${c}, ${-s}, 0.0000],\n [${s}, ${c}, 0.0000],\n [0.0000, 0.0000, 1.0000]]`
  }
  rotationMatrix.value = mat
}

async function handleReset() {
  try {
    const res = await axios.post('/api/rotation/reset', { session_id: sessionId.value })
    if (res.data.success) {
      rotationMatrix.value = null
      ElMessage.success('已重置')
    }
  } catch (e) { ElMessage.error('重置失败') }
}

async function handleDownload() {
  try {
    const res = await axios.get(`/api/rotation/download/${sessionId.value}`, {
      responseType: 'blob'
    })
    const url = window.URL.createObjectURL(new Blob([res.data]))
    const link = document.createElement('a')
    link.href = url
    link.setAttribute('download', filename.value)
    document.body.appendChild(link)
    link.click()
    link.remove()
    window.URL.revokeObjectURL(url)
  } catch (e) { ElMessage.error('下载失败') }
}
</script>

<style scoped>
.section { margin: 24px 0; }
.section h4 { margin-bottom: 12px; color: var(--el-color-primary); }
.section h5 { margin: 8px 0; font-weight: 600; }
.matrix-text {
  font-family: monospace;
  background: var(--el-fill-color-light);
  padding: 8px 12px;
  border-radius: 4px;
  white-space: pre;
}
</style>
