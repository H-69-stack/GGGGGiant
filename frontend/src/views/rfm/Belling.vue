<template>
  <div class="rfm-page">
    <el-card class="page-card">
      <template #header><span>RFM - 扩口</span></template>
      <RfmShell operation="belling">
        <template #default="{ config }">
          <el-form :model="config" label-width="140px">
            <el-form-item label="扩口段长度 (mm)">
              <el-input-number v-model="config.belling_length" :min="0.01" :max="rfmStore.centerlineLength || 100000" :step="5" :precision="3" />
            </el-form-item>
            <el-form-item label="剔除大径端直管段">
              <el-switch v-model="config.exclude_large_end_straight" />
              <span class="form-hint">开启后扩口芯轴与型腔均自动剔除大端直管段并扣减对应长度</span>
            </el-form-item>
            <el-form-item label="小端延伸至与腔体等长">
              <el-switch v-model="config.match_cavity_length" />
            </el-form-item>
            <el-form-item :label="config.match_cavity_length ? '腔体后额外余量(mm)' : '芯轴延长余量(mm)'">
              <el-input-number v-model="config.length_allowance" :min="0" :max="100" :step="1" :precision="1" />
            </el-form-item>
            <el-form-item label="芯轴壁厚来源">
              <el-radio-group v-model="config.wall_thickness_source">
                <el-radio-button value="data">沿用前序数据表</el-radio-button>
                <el-radio-button value="constant">指定统一壁厚</el-radio-button>
              </el-radio-group>
            </el-form-item>
            <el-form-item v-if="config.wall_thickness_source === 'constant'" label="壁厚 (mm)">
              <el-input-number v-model="config.wall_thickness" :min="0.5" :max="20" :step="0.1" :precision="2" />
            </el-form-item>
            <p class="form-hint">默认沿用工艺优化后的分段壁厚表（可切换指定统一壁厚），自动剔除大径端直管段并对周长曲线做轻量保形平滑；扩口芯轴输出严格 3 面精确回转体（开启延伸时小端直圆柱拉伸不缩径，交界处约 4 mm 光滑圆角过渡）。</p>
            <p class="form-hint">扩口型腔原生直接输出 3 面连续光滑回转完整实体（2 个端面 + 1 张完整侧壁，无分型线），并与芯轴统一对齐至标准 X 轴坐标系（小径端在原点、大径端朝 +X、关于 xOy 对称）。开启反切后另生成外部模具，芯轴与型腔仍可分别查看下载。</p>
          </el-form>
        </template>
      </RfmShell>
    </el-card>
  </div>
</template>

<script setup>
import RfmShell from '@/components/rfm/RfmShell.vue'
import { useRfmStore } from '@/stores/rfm'
const rfmStore = useRfmStore()
</script>

<style scoped>
.rfm-page { padding: 0; }
.page-card { max-width: 1000px; margin: 0 auto; }
.form-hint { margin-left: 8px; color: #909399; font-size: 12px; }
</style>
