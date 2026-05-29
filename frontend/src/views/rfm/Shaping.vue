<template>
  <div class="rfm-page">
    <el-card class="page-card">
      <template #header><span>RFM - 成型</span></template>
      <RfmShell operation="shaping" @generated="onGenerated">
        <template #default>
          <el-alert
            title="成型工艺将生成两个模具：外径形腔模型 + 实心内壁模型"
            type="info"
            :closable="false"
            show-icon
            style="margin-bottom:12px"
          />
        </template>
      </RfmShell>
    </el-card>
  </div>
</template>

<script setup>
import { ElMessage } from 'element-plus'
import RfmShell from '@/components/rfm/RfmShell.vue'

function onGenerated() { ElMessage.success('成型模具已生成（外径形腔+实心内壁）') }
</script>

<style scoped>
.rfm-page { padding: 16px; }
.page-card { max-width: 1000px; margin: 0 auto; }
</style>
