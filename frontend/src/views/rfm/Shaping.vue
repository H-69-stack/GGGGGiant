<template>
  <div class="rfm-page">
    <el-card class="page-card">
      <template #header><span>RFM - 成型（外径型腔 &amp; 芯轴）</span></template>
      <RfmShell operation="shaping" v-slot="{ config }">
        <el-divider content-position="left">外壁实体分型参数</el-divider>
        <el-form label-width="110px" size="small" style="max-width: 680px">
          <el-form-item label="分型模式">
            <el-radio-group v-model="config.parting_mode">
              <el-radio value="ab">1–2 截面最长竖直线段（默认）</el-radio>
              <el-radio value="cd">C–D 斜对角</el-radio>
              <el-radio value="none">仅生成外壁实体</el-radio>
            </el-radio-group>
          </el-form-item>

          <el-form-item v-if="config.parting_mode === 'cd'" label="斜对角角度">
            <div style="display:flex;align-items:center;gap:8px">
              <el-input-number
                v-model="config.parting_angle"
                :min="-89"
                :max="89"
                :step="1"
                :precision="1"
                style="width: 140px"
              />
              <span class="hint-txt">°（要求 0° &lt; |角度| &lt; 90°）</span>
            </div>
          </el-form-item>

          <el-form-item v-if="config.parting_mode !== 'none'" label="输出结构">
            <el-select v-model="config.parting_topology" style="width: 260px">
              <el-option value="four" label="四面实体（双三次拟合外壁，默认）" />
              <el-option value="exact" label="保留原曲面（沿实际分型边压印）" />
            </el-select>
          </el-form-item>

          <el-form-item label="成型芯轴">
            <el-tag type="warning" size="small">3 面整面芯轴（周期连续侧壁 + 两端盖）</el-tag>
            <span class="hint-txt" style="margin-left: 8px">生成时自动基于源管件内腔同步生成，并与外径型腔对齐同轴。</span>
          </el-form-item>
        </el-form>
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
.hint-txt { font-size: 12px; color: #909399; }
</style>
