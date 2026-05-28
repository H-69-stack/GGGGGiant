<template>
  <div class="page-content">
    <div class="page-card">
      <h2 class="page-title">工艺参数优化</h2>

      <!-- Session check -->
      <el-alert
        v-if="!sessionId"
        title="未检测到分析数据"
        type="warning"
        :closable="false"
        style="margin-bottom: 20px"
      >
        请先在「上传分析」模块中完成模型分析和壁厚输入，并点击"传递数据到工艺优化"。
        <template #default>
          <div style="margin-top: 8px; display: flex; gap: 8px;">
            <el-button type="primary" size="small" @click="goToModelUpload">前往模型文件上传</el-button>
            <el-button size="small" @click="goToManualInput">前往手工输入参数</el-button>
          </div>
        </template>
      </el-alert>

      <Tab3Optimization v-if="sessionId" :session-id="sessionId" />
      <el-empty v-else description="请先完成上传分析" :image-size="120" />
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import Tab3Optimization from './Tab3Optimization.vue'

const router = useRouter()
const sessionId = ref('')

onMounted(() => {
  sessionId.value = sessionStorage.getItem('pp_session_id') || ''
})

function goToModelUpload() {
  router.push('/upload/model')
}
function goToManualInput() {
  router.push('/upload/manual')
}
</script>

<style scoped>
.page-content {
  padding: 20px;
}
.page-card {
  padding: 20px;
}
.page-title {
  margin: 0 0 20px 0;
  font-size: 20px;
  font-weight: 600;
  color: #303133;
}
</style>
