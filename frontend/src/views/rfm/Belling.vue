<template>
  <div class="rfm-page">
    <el-card class="page-card">
      <template #header><span>RFM - 扩口</span></template>
      <RfmShell operation="belling" @generated="onGenerated">
        <template #default="{ config }">
          <el-form :model="config" label-width="130px">
            <el-form-item label="扩口段长度 (mm)">
              <el-input-number v-model="config.belling_length" :min="10" :max="1000" :step="5" :precision="1" />
            </el-form-item>
            <el-form-item label="长度余量 (mm)">
              <el-input-number v-model="config.length_allowance" :min="0" :max="100" :step="1" :precision="1" />
            </el-form-item>
            <el-form-item label="壁厚 (mm)">
              <el-input-number v-model="config.wall_thickness" :min="0.5" :max="20" :step="0.1" :precision="2" />
            </el-form-item>
            <el-form-item label="轴向采样间距 (mm)">
              <el-input-number v-model="config.resample_step_mm" :min="0.2" :max="5" :step="0.2" :precision="1" />
              <span class="form-hint">越小轴向越细腻，默认 1.0</span>
            </el-form-item>
            <el-form-item label="旋转分段数">
              <el-input-number v-model="config.revolve_segments" :min="64" :max="256" :step="16" :precision="0" />
              <span class="form-hint">圆周方向分段，默认 128</span>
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

function onGenerated() { ElMessage.success('扩口芯轴和扩口腔体模型已生成') }
</script>

<style scoped>
.rfm-page { padding: 16px; }
.page-card { max-width: 1000px; margin: 0 auto; }
.form-hint { margin-left: 8px; color: #909399; font-size: 12px; }
</style>
