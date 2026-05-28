<template>
  <div class="rfm-page">
    <el-card class="page-card">
      <template #header><span>RFM - 压弯</span></template>
      <RfmShell operation="bending" prev-op="belling" prev-op-label="扩口" @processed="onProcessed" @generated="onGenerated">
        <template #default="{ config }">
          <el-form :model="config" label-width="120px">
            <el-form-item label="弯曲角度(°)">
              <el-input-number v-model="config.bend_angle" :min="0" :max="180" :step="5" />
            </el-form-item>
            <el-form-item label="弯曲半径(mm)">
              <el-input-number v-model="config.bend_radius" :min="0" :max="500" :step="10" />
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

function onProcessed() { ElMessage.info('压弯处理完成') }
function onGenerated() { ElMessage.success('压弯模型已生成') }
</script>

<style scoped>
.rfm-page { padding: 16px; }
.page-card { max-width: 1200px; margin: 0 auto; }
</style>
