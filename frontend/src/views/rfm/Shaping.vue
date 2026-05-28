<template>
  <div class="rfm-page">
    <el-card class="page-card">
      <template #header><span>RFM - 成型</span></template>
      <RfmShell operation="shaping" prev-op="flattening" prev-op-label="压扁" @processed="onProcessed" @generated="onGenerated">
        <template #default="{ config }">
          <el-form :model="config" label-width="120px">
            <el-form-item label="形状系数">
              <el-input-number v-model="config.shape_factor" :min="0.5" :max="2.0" :step="0.05" :precision="2" />
            </el-form-item>
          </el-form>
        </template>
      </RfmShell>
    </el-card>
  </div>
</template>

<script setup>
import { ElMessage } from 'element-plus'
import RfmShell from '@/components/rfm/RfmShell.vue'

function onProcessed() { ElMessage.info('成型处理完成') }
function onGenerated() { ElMessage.success('成型模型已生成') }
</script>

<style scoped>
.rfm-page { padding: 16px; }
.page-card { max-width: 1200px; margin: 0 auto; }
</style>
