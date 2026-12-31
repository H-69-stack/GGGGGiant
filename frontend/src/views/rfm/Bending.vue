<template>
  <div class="rfm-page">
    <el-card class="page-card">
      <template #header><span>RFM - 压弯</span></template>
      <RfmShell operation="bending">
        <template #default="{ config, flatteningDefaults, generateBlocked, blockReason }">
          <el-form :model="config" label-width="170px">
            <el-form-item label="压弯基准链路">
              <el-radio-group
                v-model="config.bending_reference_mode"
                @change="val => onReferenceModeChange(config, val)"
              >
                <el-radio-button value="centerline">链路一：中心线基准（默认）</el-radio-button>
                <el-radio-button value="profile">链路二：型线基准（外壁贴靠）</el-radio-button>
              </el-radio-group>
              <p class="form-hint bend-hint">
                <template v-if="config.bending_reference_mode === 'profile'">
                  以 xOy 交线的外表面型线作为基准母线（截面垂直型线切向，中心按 xOy 半轴向管内偏置），导出文件名附加「_型线基准_上/下」，便于与链路一并排对比。
                </template>
                <template v-else>
                  以真中心线（或清洗光顺后的截面形心）作为扫掠中心轨迹，保持默认稳定行为。
                </template>
              </p>
            </el-form-item>

            <el-form-item v-if="config.bending_reference_mode === 'profile'" label="基准型线选择">
              <el-radio-group v-model="config.bending_profile_side">
                <el-radio-button value="auto">沿用算法 A 基准（推荐）</el-radio-button>
                <el-radio-button value="lower">下型线 (-Y 侧)</el-radio-button>
                <el-radio-button value="upper">上型线 (+Y 侧)</el-radio-button>
              </el-radio-group>
              <p class="form-hint bend-hint">
                外壁相切贴靠：C(s) = P_ref(s) + r_in(s)·N_in(s)。算法 A 记录默认与测量周长站位 1:1 对齐；算法 B/C 若关联原始 STEP 将自动按需提取 xOy 型线。
              </p>
            </el-form-item>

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
                <template v-if="config.bending_reference_mode === 'profile'">
                  直接对基准型线做等弧长曲率缩放并保持外壁贴靠（小径端截面中心在原点、初始切向 +X、关于 xOy 面对称）；0% 时基准侧外壁为绝对水平直线，100% 为实测型线弯度，101%–120% 更弯曲（仅支持整数）。
                </template>
                <template v-else>
                  自动预处理为小径端在原点、大径端朝 +X、关于 xOy 面对称且拱起朝 +Y；0% 为沿 +X 轴水平直管，100% 为实测中心线弯度，101%–120% 更弯曲（弧长不变，仅支持整数）。
                </template>
              </p>
            </el-form-item>

            <el-form-item label="剔除大径端直管段">
              <el-switch v-model="config.exclude_large_end_straight" />
              <span class="form-hint">
                开启后自动剔除大端直管段并扣减有效总长
                <template v-if="flatteningDefaults?.large_end_straight_mm > 0">
                  （当前识别大端直管段 {{ fmt(flatteningDefaults.large_end_straight_mm) }} mm）
                </template>
              </span>
            </el-form-item>

            <el-form-item label="自动截断后段反弯">
              <el-switch v-model="config.trim_non_monotonic_bend" />
              <span class="form-hint">
                <template v-if="config.smooth_large_end_isocline">
                  已开启「四线保凸/保凹光滑约束」，默认关闭截断以保留完整有效管长（通过全长保凸/保凹 C² 拟合拉顺）；如需物理截去后段反弯再光滑，可手动打开。
                </template>
                <template v-else-if="config.bending_reference_mode === 'profile'">
                  链路二检测基准型线 P_ref(s) 是否单向弯曲，默认关闭截断（仅报警提示），可手动开启自动截去后段反弯/扩口折返。
                </template>
                <template v-else>
                  要求从小径端起保持单向弯曲（允许前直后弯）；检测到后段反弯/折返时自动物理截去后段并报警，关闭可人工保留全长。
                </template>
              </span>
            </el-form-item>

            <el-form-item label="四线保凸/保凹光滑约束">
              <el-switch
                v-model="config.smooth_large_end_isocline"
                @change="val => onFourCurveSmoothChange(config, val)"
              />
              <span class="form-hint">
                默认开启：联合约束上型线、下型线、中心线及 Y 向 0° 等斜度曲线全程光滑连续且二阶导数各自恒正或恒负（消除拐点与大端下钩）；链路一自动同源继承扩口外径母线沿拟合中心线压弯，导出保持标准文件名。关闭后可对比原始未修正几何。
              </span>
            </el-form-item>

            <el-form-item label="先执行压扁工序">
              <el-switch v-model="config.flattening_executed" />
            </el-form-item>
            <template v-if="config.flattening_executed">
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
              <p class="form-hint">纯自动黑箱：参数默认继承自前一道压扁工序，自动求解长短轴与周长并原生直出 3 面连续光滑实体（2 个端面 + 1 张完整侧壁，无分型线）。</p>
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

function onReferenceModeChange(config, val) {
  if (config.smooth_large_end_isocline) {
    config.trim_non_monotonic_bend = false
  } else if (val === 'profile') {
    config.trim_non_monotonic_bend = false
  } else {
    config.trim_non_monotonic_bend = true
  }
  if (val === 'profile' && !config.bending_profile_side) {
    config.bending_profile_side = 'auto'
  }
}

function onFourCurveSmoothChange(config, val) {
  if (val) {
    config.trim_non_monotonic_bend = false
  }
}

function normalizeBendPercent(config, val) {
  const num = Number(val)
  if (!Number.isFinite(num)) {
    config.bend_percent = 100
    return
  }
  config.bend_percent = Math.min(120, Math.max(0, Math.round(num)))
}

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
.bend-control { display: flex; align-items: center; gap: 16px; width: 100%; max-width: 620px; flex-wrap: wrap; }
.bend-slider { flex: 1; min-width: 240px; margin-bottom: 18px; }
.bend-input-row { display: flex; align-items: center; gap: 6px; margin-bottom: 18px; }
.bend-unit { color: #606266; font-size: 13px; }
.bend-hint { margin: 4px 0 0; line-height: 1.5; }
.ratio-row { display: flex; align-items: center; gap: 14px; width: 100%; max-width: 620px; flex-wrap: wrap; }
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
