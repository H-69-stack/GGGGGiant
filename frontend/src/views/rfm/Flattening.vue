<template>
  <div class="rfm-page">
    <el-card class="page-card">
      <template #header><span>RFM - 压扁</span></template>
      <RfmShell operation="flattening" @generated="onGenerated">
        <template #default="{ config }">
          <el-form :model="config" label-width="150px">
            <el-form-item label="压扁长度 (mm)">
              <el-input-number v-model="config.flattening_length" :min="10" :max="2000" :step="5" :precision="1" />
            </el-form-item>
            <el-form-item label="压扁余量 (mm)">
              <el-input-number v-model="config.flattening_allowance" :min="0" :max="50" :step="0.1" :precision="2" />
            </el-form-item>
            <el-form-item label="过渡段长度 (mm)">
              <el-input-number v-model="config.transition_length" :min="0" :max="200" :step="1" :precision="1" />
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

function onGenerated() { ElMessage.success('压扁管件模型已生成') }
</script>

<style scoped>
.rfm-page { padding: 16px; }
.page-card { max-width: 1000px; margin: 0 auto; }
</style>
