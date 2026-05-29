<template>
  <div class="rfm-page">
    <el-card class="page-card">
      <template #header><span>RFM - 压弯</span></template>
      <RfmShell operation="bending" @generated="onGenerated">
        <template #default="{ config }">
          <el-form :model="config" label-width="160px">
            <el-form-item label="截面数量">
              <el-input-number v-model="config.num_sections" :min="20" :max="500" :step="10" :precision="0" />
            </el-form-item>
            <el-form-item label="先执行压扁工序">
              <el-switch v-model="config.flattening_executed" />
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

function onGenerated() { ElMessage.success('压弯管件模型已生成') }
</script>

<style scoped>
.rfm-page { padding: 16px; }
.page-card { max-width: 1000px; margin: 0 auto; }
</style>
