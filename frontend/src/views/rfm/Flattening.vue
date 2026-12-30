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
            <el-form-item label="外径周长增量 (mm)">
              <div class="ratio-row">
                <el-slider
                  v-model="config.perimeter_offset_mm"
                  :min="1"
                  :max="8"
                  :step="0.5"
                  style="flex: 1; min-width: 180px"
                />
                <el-input-number
                  v-model="config.perimeter_offset_mm"
                  :min="1"
                  :max="8"
                  :step="0.5"
                  :precision="1"
                />
              </div>
              <p class="form-hint-block">
                全管所有站位统一增加 ΔP，默认 2.0 mm（范围 1.0 ~ 8.0 mm）；圆截面段与压扁段共享增容后周长。
              </p>
            </el-form-item>
            <div class="flatten-summary">
              <div class="summary-title">最大截面自动锁定</div>
              <div class="summary-grid">
                <div><span>最大截面原始 ΔY / ΔZ</span><strong>{{ fmt(flatteningDefaults?.max_section_dy_mm) }} / {{ fmt(flatteningDefaults?.max_section_dz_mm) }} mm</strong></div>
                <div><span>自动锁定长轴 / 压板方向</span><strong>{{ axisLabel(flatteningDefaults?.major_axis) }} / {{ pressLabel(flatteningDefaults?.press_axis) }}</strong></div>
                <div><span>默认末端长轴 A0</span><strong>{{ fmt(flatteningDefaults?.default_major_axis_mm ?? flatteningDefaults?.fixed_major_axis_mm) }} mm<template v-if="Number(flatteningDefaults?.default_major_axis_mm) > Number(flatteningDefaults?.fixed_major_axis_mm) + 0.05">（基准 {{ fmt(flatteningDefaults?.fixed_major_axis_mm) }}，已保短轴递减抬升）</template></strong></div>
                <div><span>增容后最大周长 P′max</span><strong>{{ fmt(flatteningDefaults?.max_perimeter_adjusted_mm) }} mm</strong></div>
                <div><span>等效圆直径 Deq</span><strong>{{ fmt(flatteningDefaults?.equiv_circle_diameter_mm) }} mm</strong></div>
                <div><span>默认短轴 B0</span><strong>{{ fmt(flatteningDefaults?.default_minor_axis_mm) }} mm</strong></div>
                <div><span>默认扁度 K_default</span><strong>{{ fmt(flatteningDefaults?.default_k, 3) }}</strong></div>
                <div><span>当前 K 对应末端长轴 A / 短轴 B</span><strong>{{ axesAt(config.flattening_ratio, flatteningDefaults) }} mm</strong></div>
              </div>
            </div>
            <el-form-item label="扁度 K">
              <div class="ratio-row">
                <el-slider
                  v-model="config.flattening_ratio"
                  :min="flatteningDefaults?.k_min ?? 1"
                  :max="flatteningDefaults?.k_max ?? 2"
                  :step="0.05"
                  :disabled="generateBlocked"
                  style="flex: 1; min-width: 180px"
                />
                <el-input-number
                  v-model="config.flattening_ratio"
                  :min="flatteningDefaults?.k_min ?? 1"
                  :max="flatteningDefaults?.k_max ?? 2"
                  :step="0.05"
                  :precision="3"
                  :disabled="generateBlocked"
                />
                <el-button
                  v-if="flatteningDefaults?.valid !== false && flatteningDefaults?.default_k != null && Number(config.flattening_ratio) !== Number(flatteningDefaults.default_k)"
                  size="small"
                  text
                  type="primary"
                  @click="config.flattening_ratio = Number(flatteningDefaults.default_k)"
                >恢复默认 K</el-button>
              </div>
              <p class="form-hint-block">
                保周长联动黑箱：调整 K 时保持末端周长 ≥ 数据库周长 + ΔP，长轴平滑递增、短轴平滑递减（无鼓包反弹）。允许范围 {{ fmt(flatteningDefaults?.k_min, 3) }} ~ {{ fmt(flatteningDefaults?.k_max, 3) }}，步长 0.05。
              </p>
            </el-form-item>
            <el-form-item label="压板方向">
              <el-tag type="info" effect="plain">{{ pressLabel(flatteningDefaults?.press_axis) }}</el-tag>
              <p class="form-hint-block">
                由最大截面单截面投影自动锁定，与长轴正交，不再手动修改。
              </p>
            </el-form-item>
            <el-form-item label="截面数量（轴向）">
              <el-input-number v-model="config.num_sections" :min="50" :max="500" :step="10" :precision="0" />
            </el-form-item>
            <p class="form-hint-block" style="padding-left: 170px">
              自动预处理：小径端口中心置于原点，大径端口朝向 +X，整管关于 xOy 面对称；原生直出 3 面连续光滑实体（2 个端面 + 1 张完整侧壁，无分型线）。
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
