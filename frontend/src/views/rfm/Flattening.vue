<template>
  <div class="rfm-page">
    <el-card class="page-card">
      <template #header><span>RFM - 压扁</span></template>
      <RfmShell operation="flattening">
        <template #default="{ config, flatteningDefaults, generateBlocked, blockReason }">
          <el-alert
            v-if="flatteningDefaults?.valid === false"
            :title="blockReason || flatteningDefaults.warning"
            type="error"
            :closable="false"
            show-icon
            class="flatten-alert"
          />
          <el-alert
            v-if="flatteningDefaults?.qa_warning"
            :title="flatteningDefaults.qa_warning"
            type="warning"
            :closable="false"
            class="flatten-alert"
          />
          <el-alert
            v-if="flatteningDefaults?.flare_length_warning"
            :title="flatteningDefaults.flare_length_warning"
            type="warning"
            :closable="false"
            show-icon
            class="flatten-alert"
          />
          <el-alert
            v-if="flatteningDefaults?.major_axis_raised_for_minor"
            :title="`当前管件大端强扩口或偏方形截面：为同时保证「外径周长略大于原截面」与「短轴型线从圆段平滑变小」，黑箱已将末端长轴自动放宽至 ${fmt(flatteningDefaults?.default_major_axis_mm)} mm。`"
            type="info"
            :closable="false"
            show-icon
            class="flatten-alert"
          />
          <el-form :model="config" label-width="170px">
            <el-form-item label="剔除大径端直管段">
              <el-switch v-model="config.exclude_large_end_straight" />
              <span class="form-hint">
                开启后自动剔除大端直管段并扣减有效总长
                <template v-if="flatteningDefaults?.large_end_straight_mm > 0">
                  （当前识别大端直管段 {{ fmt(flatteningDefaults.large_end_straight_mm) }} mm，有效总长 {{ fmt(flatteningDefaults.effective_length_mm) }} mm）
                </template>
              </span>
            </el-form-item>
            <el-form-item label="压扁段长度 (mm)">
              <el-input-number v-model="config.flattening_length" :min="1" :max="maxEffLen(flatteningDefaults)" :step="5" :precision="2" />
              <span class="form-hint">
                从大径端（+X 端）向小径端方向计算；前段自动保持正圆截面
                <template v-if="flatteningDefaults?.detected_flare_length_mm > 0">
                  （识别大端扩口陡增区 {{ fmt(flatteningDefaults.detected_flare_length_mm, 1) }} mm，推荐 ≥ {{ fmt(flatteningDefaults.recommended_flare_flattening_mm, 1) }} mm）
                </template>
                <template v-else-if="flatteningDefaults?.effective_length_mm > 0">
                  （有效总长 {{ fmt(flatteningDefaults.effective_length_mm, 2) }} mm）
                </template>
              </span>
            </el-form-item>
            <el-form-item label="整管长度 (mm)">
              <el-input-number
                v-model="config.total_length"
                :min="0"
                :max="maxEffLen(flatteningDefaults)"
                :step="10"
                :precision="2"
                placeholder="不填则按有效总长"
              />
              <span class="form-hint">
                <template v-if="flatteningDefaults?.effective_length_mm > 0">
                  当前有效总长 {{ fmt(flatteningDefaults.effective_length_mm, 2) }} mm（QA 修正后<template v-if="flatteningDefaults?.large_end_straight_mm > 0 && Boolean(config.exclude_large_end_straight)">，已扣大端直管段 {{ fmt(flatteningDefaults.large_end_straight_mm, 2) }} mm</template>）；不填则自动采用有效总长
                </template>
                <template v-else>
                  不填时使用数据范围；不能超出有效测量长度
                </template>
              </span>
            </el-form-item>
            <div class="flatten-summary">
              <div class="summary-title">压扁黑箱自动计算参数</div>
              <div class="summary-grid">
                <div><span>原最大截面长轴 / 短轴</span><strong>{{ fmt(rawMajor(flatteningDefaults)) }} / {{ fmt(rawMinor(flatteningDefaults)) }} mm（ΔY {{ fmt(flatteningDefaults?.max_section_dy_mm) }} / ΔZ {{ fmt(flatteningDefaults?.max_section_dz_mm) }}）</strong></div>
                <div><span>自动锁定长轴 / 压板方向</span><strong>{{ axisLabel(flatteningDefaults?.major_axis) }} / {{ pressLabel(flatteningDefaults?.press_axis) }}</strong></div>
                <div><span>压扁末端椭圆长轴 A</span><strong>{{ fmt(flatteningDefaults?.default_major_axis_mm) }} mm<template v-if="majorGain(flatteningDefaults) !== null">（较原长轴 +{{ fmt(majorGain(flatteningDefaults)) }} mm）</template></strong></div>
                <div><span>压扁末端椭圆短轴 B</span><strong>{{ fmt(flatteningDefaults?.default_minor_axis_mm) }} mm（交界圆径 {{ fmt(flatteningDefaults?.start_circle_diameter_mm) }} mm → 平滑变小）</strong></div>
                <div><span>外径周长控制</span><strong>末端 {{ fmt(flatteningDefaults?.max_perimeter_adjusted_mm) }} mm（较原截面 +{{ fmt(flatteningDefaults?.perimeter_offset_mm ?? 2.0) }} mm，全管 ≤ +10 mm）</strong></div>
                <div><span>自动锁定扁度 K = A / B</span><strong>{{ fmt(flatteningDefaults?.default_k, 3) }}</strong></div>
              </div>
            </div>
            <p class="form-hint-block" style="padding-left: 170px">
              纯自动黑箱：只需调节「压扁段长度」与「整管长度」，长轴增量、周长余量、短轴递减平滑度与压板方向均自动求解；原生直出 3 面连续光滑实体（2 个端面 + 1 张完整侧壁，无分型线）。
            </p>
          </el-form>
        </template>
      </RfmShell>
    </el-card>
  </div>
</template>

<script setup>
import RfmShell from '@/components/rfm/RfmShell.vue'

function fmt(value, digits = 2) {
  if (value === null || value === undefined || value === '') return '—'
  const number = Number(value)
  return Number.isFinite(number) ? number.toFixed(digits) : '—'
}

function axisLabel(axis) {
  if (axis === 'y') return 'Y 向'
  if (axis === 'z') return 'Z 向'
  return '待判定'
}

function pressLabel(axis) {
  if (axis === 'z') return '自动锁定：Z 向（长轴沿 Y）'
  if (axis === 'y') return '自动锁定：Y 向（长轴沿 Z）'
  return '待判定'
}

function ellipsePerimeterUnit(k) {
  // 单位短半轴 b=1, 长半轴 a=k 时椭圆周长（Gauss-Legendre AGM 精确计算完全椭圆积分 E(m)）
  const a = Math.max(1, k)
  const m = 1 - 1 / (a * a)
  let agmA = 1
  let agmB = 1 / a
  let sum = 0.5 * m
  let pow2 = 1
  for (let i = 0; i < 20; i++) {
    const c = (agmA - agmB) * 0.5
    sum += pow2 * c * c
    const nextA = (agmA + agmB) * 0.5
    const nextB = Math.sqrt(agmA * agmB)
    agmA = nextA
    agmB = nextB
    pow2 *= 2
    if (Math.abs(c) < 1e-13) break
  }
  const E = (Math.PI / (2 * agmA)) * (1 - sum)
  return 4 * a * E
}

function axesAt(k, defaults) {
  const p = Number(defaults?.max_perimeter_adjusted_mm)
  const ratio = Number(k)
  if (!Number.isFinite(p) || p <= 0 || !Number.isFinite(ratio) || ratio < 1) return '— / —'
  const bFull = (2 * p) / ellipsePerimeterUnit(ratio)
  const aFull = bFull * ratio
  return `${aFull.toFixed(2)} / ${bFull.toFixed(2)}`
}

function rawMajor(defaults) {
  const v = Number(defaults?.raw_major_axis_mm)
  if (Number.isFinite(v)) return v
  const dy = Number(defaults?.max_section_dy_mm)
  const dz = Number(defaults?.max_section_dz_mm)
  return Number.isFinite(dy) && Number.isFinite(dz) ? Math.max(dy, dz) : null
}

function rawMinor(defaults) {
  const v = Number(defaults?.raw_minor_axis_mm)
  if (Number.isFinite(v)) return v
  const dy = Number(defaults?.max_section_dy_mm)
  const dz = Number(defaults?.max_section_dz_mm)
  return Number.isFinite(dy) && Number.isFinite(dz) ? Math.min(dy, dz) : null
}

function majorGain(defaults) {
  const g = Number(defaults?.major_axis_gain_mm)
  if (Number.isFinite(g)) return g
  const a = Number(defaults?.default_major_axis_mm)
  const r = rawMajor(defaults)
  return Number.isFinite(a) && r !== null ? a - r : null
}

function floor2(value) {
  return Math.floor(Number(value) * 100 + 1e-9) / 100
}

function maxEffLen(defaults) {
  const rec = Number(defaults?.recommended_total_length_mm)
  if (Number.isFinite(rec) && rec > 0) return rec
  const eff = Number(defaults?.effective_length_mm)
  if (Number.isFinite(eff) && eff > 0) return floor2(eff)
  return 10000
}
</script>

<style scoped>
.rfm-page { padding: 0; }
.page-card { max-width: 1000px; margin: 0 auto; }
.form-hint { margin-left: 8px; color: #909399; font-size: 12px; }
.ratio-row { display: flex; align-items: center; gap: 14px; width: 100%; max-width: 620px; flex-wrap: wrap; }
.form-hint-block { margin: 4px 0 0; width: 100%; font-size: 12px; line-height: 1.5; color: #909399; }
.flatten-alert { margin-bottom: 12px; }
.flatten-summary {
  margin: 0 0 18px 170px;
  width: calc(100% - 170px);
  max-width: 680px;
  padding: 12px 14px;
  border: 1px solid #e4e7ed;
  border-radius: 8px;
  background: #fafafa;
}
.summary-title { margin-bottom: 8px; font-size: 13px; font-weight: 600; color: #303133; }
.summary-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 18px; }
.summary-grid > div { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.summary-grid span { font-size: 12px; color: #909399; }
.summary-grid strong { font-size: 13px; font-weight: 600; color: #303133; font-variant-numeric: tabular-nums; }
</style>
