<template>
  <div class="rfm-page">
    <el-card class="page-card">
      <template #header><span>RFM - 扩口</span></template>
      <RfmShell operation="belling">
        <template #default="{ config }">
          <el-form :model="config" label-width="150px">
            <el-form-item label="剔除大径端直管段">
              <el-switch v-model="config.exclude_large_end_straight" />
              <span class="form-hint">开启后扩口芯轴与型腔均自动剔除大端直管段，二者严格等长</span>
            </el-form-item>
            <el-form-item label="芯轴壁厚模式">
              <el-radio-group v-model="config.wall_thickness_source">
                <el-radio-button value="data">逐站壁厚数据（图1来源）</el-radio-button>
                <el-radio-button value="constant">扩口工作段统一壁厚</el-radio-button>
              </el-radio-group>
            </el-form-item>
            <el-form-item v-if="config.wall_thickness_source === 'constant'" label="统一壁厚 (mm)">
              <el-input-number v-model="config.wall_thickness" :min="0.1" :max="20" :step="0.05" :precision="3" />
              <span class="form-hint">默认自动带出扩口工作段壁厚（图1大径端→T1→T3），允许手动微调</span>
            </el-form-item>
            <p class="form-hint-block">扩口芯轴直接以扩口型腔为基准全长生成，与扩口型腔严格等长，不再做小端延长；每个截面满足 <strong>扩口芯轴直径 = 扩口型腔直径 - 2 × 壁厚</strong>。</p>
            <p class="form-hint-block">逐站壁厚模式直接使用图 1 数据流（② saved_process_data 叠加研磨余量 + ③ 工艺优化「修改后壁厚」覆盖），不再执行二次平台规整（仅保留只读验证诊断）。</p>
            <p class="form-hint-block">扩口型腔与扩口芯轴均原生直出 3 面连续光滑回转完整实体（2 个端面 + 1 张完整侧壁，无分型线），统一对齐至标准 X 轴坐标系（小径端在原点、大径端朝 +X、关于 xOy 对称）。</p>
          </el-form>
        </template>
      </RfmShell>
    </el-card>
  </div>
</template>

<script setup>
import RfmShell from '@/components/rfm/RfmShell.vue'
</script>

<style scoped>
.rfm-page { padding: 0; }
.page-card { max-width: 1000px; margin: 0 auto; }
.form-hint { margin-left: 8px; color: #909399; font-size: 12px; }
.form-hint-block { margin: 6px 0 0; padding-left: 150px; color: #909399; font-size: 12px; line-height: 1.5; }
</style>
