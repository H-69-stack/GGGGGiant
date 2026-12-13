<template>
  <div class="rfm-page">
    <el-card class="page-card">
      <template #header><span>RFM - 压弯</span></template>
      <RfmShell operation="bending">
        <template #default="{ config }">
          <el-form :model="config" label-width="160px">
            <el-form-item label="弯度调整 (%)">
              <div class="bend-control">
                <el-slider
                  v-model="config.bend_percent"
                  :min="0"
                  :max="120"
                  :step="1"
                  :marks="bendMarks"
                  class="bend-slider"
                />
                <div class="bend-input-row">
                  <el-input-number
                    v-model="config.bend_percent"
                    :min="0"
                    :max="120"
                    :step="1"
                    :precision="0"
                    :step-strictly="true"
                    size="small"
                    @change="val => normalizeBendPercent(config, val)"
                  />
                  <span class="bend-unit">%</span>
                  <el-button
                    v-if="config.bend_percent !== 100"
                    size="small"
                    text
                    type="primary"
                    @click="config.bend_percent = 100"
                  >恢复 100%</el-button>
                </div>
              </div>
              <p class="form-hint bend-hint">
                自动预处理为小径端在原点、大径端朝 +X、关于 xOy 面对称且拱起朝 +Y；0% 为沿 +X 轴水平直管，100% 为实测中心线弯度，101%–120% 更弯曲（弧长不变，仅支持整数）。
              </p>
            </el-form-item>

            <el-form-item v-if="config.flattening_executed" label="截面数量（轴向）">
              <el-input-number v-model="config.num_sections" :min="20" :max="500" :step="10" :precision="0" />
            </el-form-item>

            <el-form-item label="先执行压扁工序">
              <el-switch v-model="config.flattening_executed" />
            </el-form-item>
            <template v-if="config.flattening_executed">
              <el-form-item label="压扁段长度 (mm)">
                <el-input-number v-model="config.flattening_length" :min="1" :max="10000" :step="5" :precision="1" />
                <span class="form-hint">从大径端（+X 端）向小径端方向计算</span>
              </el-form-item>
              <el-form-item label="过渡段长度 (mm)">
                <el-input-number v-model="config.transition_length" :min="0" :max="2000" :step="5" :precision="1" />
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
                </div>
                <p class="form-hint bend-hint">
                  K = 水平轴 / 竖直轴：K = 1.00 为圆，K &gt; 1 水平更长，K &lt; 1 竖直更长；周长不变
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
              </el-form-item>
              <p class="form-hint">参数默认继承自前一道压扁工序，两条分型线分别在 xOy 平面两侧（±Z）互为镜像。</p>
            </template>
          </el-form>
        </template>
      </RfmShell>
    </el-card>
  </div>
</template>

<script setup>
import RfmShell from '@/components/rfm/RfmShell.vue'

const bendMarks = {
  0: '0% 水平',
  100: '100% 实测',
  120: '120%',
}

function normalizeBendPercent(config, val) {
  const num = Number(val)
  if (!Number.isFinite(num)) {
    config.bend_percent = 100
    return
  }
  config.bend_percent = Math.min(120, Math.max(0, Math.round(num)))
}
</script>

<style scoped>
.rfm-page { padding: 16px; }
.page-card { max-width: 1000px; margin: 0 auto; }
.form-hint { margin-left: 8px; color: #909399; font-size: 12px; }
.bend-control { display: flex; align-items: center; gap: 16px; width: 100%; max-width: 620px; flex-wrap: wrap; }
.bend-slider { flex: 1; min-width: 240px; margin-bottom: 18px; }
.bend-input-row { display: flex; align-items: center; gap: 6px; margin-bottom: 18px; }
.bend-unit { color: #606266; font-size: 13px; }
.bend-hint { margin: 4px 0 0; line-height: 1.5; }
.ratio-row { display: flex; align-items: center; gap: 14px; width: 100%; max-width: 620px; flex-wrap: wrap; }
</style>
