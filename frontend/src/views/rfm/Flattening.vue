<template>
  <div class="rfm-page">
    <el-card class="page-card">
      <template #header><span>RFM - 压扁</span></template>
      <RfmShell operation="flattening" @processed="onProcessed" @generated="onGenerated">
        <template #default="{ config }">
          <el-form :model="config" label-width="120px">
            <el-form-item label="目标壁厚(mm)">
              <el-input-number v-model="config.target_thickness" :min="0.1" :max="10" :step="0.1" :precision="1" />
            </el-form-item>
            <el-form-item label="压力系数">
              <el-input-number v-model="config.pressure" :min="0.5" :max="5" :step="0.1" :precision="1" />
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

function onProcessed() { ElMessage.info('压扁处理完成') }
function onGenerated() { ElMessage.success('压扁模型已生成') }
</script>

<style scoped>
.rfm-page { padding: 16px; }
.page-card { max-width: 1200px; margin: 0 auto; }
</style>
