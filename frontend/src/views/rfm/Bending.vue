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

            <el-form-item v-if="config.flattening_executed" label="截面数量（轴向）">
              <el-input-number v-model="config.num_sections" :min="20" :max="500" :step="10" :precision="0" />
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
                <p class="form-hint bend-hint">
                  全管所有站位统一增加 ΔP，默认 2.0 mm（范围 1.0 ~ 8.0 mm）；仅开启先压扁时生效。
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
                <p class="form-hint bend-hint">
                  保周长联动黑箱：调整 K 时保持末端周长 ≥ 数据库周长 + ΔP，长轴平滑递增、短轴平滑递减（无鼓包反弹）。允许范围 {{ fmt(flatteningDefaults?.k_min, 3) }} ~ {{ fmt(flatteningDefaults?.k_max, 3) }}，步长 0.05。
                </p>
              </el-form-item>
              <el-form-item label="压板方向">
                <el-tag type="info" effect="plain">{{ pressLabel(flatteningDefaults?.press_axis) }}</el-tag>
                <p class="form-hint bend-hint">由最大截面单截面投影自动锁定，与长轴正交，不再手动修改。</p>
              </el-form-item>
              <p class="form-hint">参数默认继承自前一道压扁工序，原生直出 3 面连续光滑实体（2 个端面 + 1 张完整侧壁，无分型线）。</p>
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
