<template>
  <div class="rfm-page">
    <el-card class="page-card">
      <template #header><span>RFM - 扩口</span></template>
      <RfmShell operation="belling" prev-op="flattening" prev-op-label="压扁" @processed="onProcessed" @generated="onGenerated">
        <template #default="{ config }">
          <el-form :model="config" label-width="120px">
            <el-form-item label="扩口系数">
              <el-input-number v-model="config.expansion_ratio" :min="1.0" :max="2.0" :step="0.05" :precision="2" />
            </el-form-item>
            <el-form-item label="周长阈值">
              <el-input-number v-model="config.expansion_threshold" :min="0.1" :max="10" :step="0.1" :precision="1" />
            </el-form-item>
          </el-form>
        </template>
      </RfmShell>
    </el-card>
  </div>
</template>

<script setup>
import { reactive } from 'vue'
import { ElMessage } from 'element-plus'
import RfmShell from '@/components/rfm/RfmShell.vue'

function onProcessed() { ElMessage.info('扩口处理完成') }
function onGenerated() { ElMessage.success('扩口模型已生成') }
</script>

<style scoped>
.rfm-page { padding: 16px; }
.page-card { max-width: 1200px; margin: 0 auto; }
</style>
