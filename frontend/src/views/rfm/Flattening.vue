<template>
  <div class="rfm-page">
    <el-card class="page-card">
      <template #header><span>RFM - 压扁</span></template>
      <RfmShell operation="flattening">
        <template #default="{ config }">
          <el-form :model="config" label-width="150px">
            <el-form-item label="压扁段长度 (mm)">
              <el-input-number v-model="config.flattening_length" :min="1" :max="10000" :step="5" :precision="1" />
              <span class="form-hint">从大径端（+X 端）向小径端方向计算</span>
            </el-form-item>
            <el-form-item label="过渡段长度 (mm)">
              <el-input-number v-model="config.transition_length" :min="0" :max="2000" :step="5" :precision="1" />
            </el-form-item>
            <el-form-item label="整管长度 (mm)">
              <el-input-number
                v-model="config.total_length"
                :min="0"
                :max="10000"
                :step="10"
                :precision="1"
                placeholder="不填则按原始数据"
              />
              <span class="form-hint">不填时使用数据范围；不能超出有效测量长度</span>
            </el-form-item>
            <el-form-item label="扁度 K">
              <div class="ratio-row">
                <el-slider
                  v-model="config.flattening_ratio"
                  :min="0.1"
                  :max="10"
                  :step="0.05"
                  style="flex: 1; min-width: 180px"
                />
                <el-input-number
                  v-model="config.flattening_ratio"
                  :min="0.1"
                  :max="10"
                  :step="0.05"
                  :precision="2"
                />
                <el-button
                  v-if="config.flattening_ratio !== 1"
                  size="small"
                  text
                  type="primary"
                  @click="config.flattening_ratio = 1.0"
                >恢复 1.00</el-button>
              </div>
              <p class="form-hint-block">
                K = 水平轴 / 竖直轴：K = 1.00 为圆，K &gt; 1 水平更长（更扁），K &lt; 1 竖直更长；周长严格不变
              </p>
            </el-form-item>
            <el-form-item label="压扁余量 (mm)">
              <el-input-number v-model="config.flattening_allowance" :min="0" :max="50" :step="0.1" :precision="2" />
            </el-form-item>
            <el-form-item label="压板方向">
              <el-select v-model="config.press_axis" style="width: 200px">
                <el-option label="竖直（Y，默认）" value="y" />
                <el-option label="前后（Z）" value="z" />
                <el-option label="左右（X）" value="x" />
              </el-select>
              <p class="form-hint-block">
                压板在设备上方向固定，短轴落在压板方向于当前截面上的投影里。
              </p>
            </el-form-item>
            <el-form-item label="截面数量（轴向）">
              <el-input-number v-model="config.num_sections" :min="50" :max="500" :step="10" :precision="0" />
            </el-form-item>
            <p class="form-hint-block" style="padding-left: 150px">
              自动预处理：小径端口中心置于原点，大径端口朝向 +X，整管关于 xOy 面对称；两条分型线分别在 xOy 平面两侧（±Z）互为镜像，原生直出 4 面光滑实体。
            </p>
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
.rfm-page { padding: 16px; }
.page-card { max-width: 1000px; margin: 0 auto; }
.form-hint { margin-left: 8px; color: #909399; font-size: 12px; }
.ratio-row { display: flex; align-items: center; gap: 14px; width: 100%; max-width: 620px; flex-wrap: wrap; }
.form-hint-block { margin: 4px 0 0; width: 100%; font-size: 12px; line-height: 1.5; color: #909399; }
</style>
