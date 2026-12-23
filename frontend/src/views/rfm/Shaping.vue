<template>
  <div class="rfm-page">
    <el-card class="page-card">
      <template #header><span>RFM - 成型（外径型腔 &amp; 芯轴）</span></template>
      <RfmShell operation="shaping">
        <el-divider content-position="left">3 面实体输出说明</el-divider>
        <el-form label-width="110px" size="small" style="max-width: 680px">
          <el-form-item label="外径型腔">
            <el-tag type="success" size="small">3 面连续实体（无分型线，对齐坐标）</el-tag>
            <span class="hint-txt" style="margin-left: 8px">基于原始 STEP 外壁自动重建：1 张周期双三次连续侧壁 + 2 个平面端盖，不含分型线。</span>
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
.rfm-page { padding: 0; }
.page-card { max-width: 1000px; margin: 0 auto; }
.hint-txt { font-size: 12px; color: #909399; }
</style>
