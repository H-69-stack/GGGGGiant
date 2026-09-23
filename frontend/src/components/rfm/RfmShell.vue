<template>
  <div class="rfm-shell">
    <el-alert
      v-if="!rfmStore.hasSession"
      title="请先在「加载数据」页面选择并加载工艺设计"
      type="warning"
      :closable="false"
      style="margin-bottom: 12px"
    />

    <!-- Data summary -->
    <el-card v-if="rfmStore.hasSession" class="section-card">
      <template #header><span>已加载工艺设计</span></template>
      <el-descriptions :column="3" border size="small">
        <el-descriptions-item label="工艺名称">{{ rfmStore.displayName }}</el-descriptions-item>
        <el-descriptions-item label="车种规格">{{ rfmStore.vehicleSpec }}</el-descriptions-item>
        <el-descriptions-item label="抽管方式">{{ rfmStore.ppMethod }}</el-descriptions-item>
        <el-descriptions-item label="管件号">{{ rfmStore.tubeNumber }}</el-descriptions-item>
        <el-descriptions-item label="中心线长度">{{ rfmStore.centerlineLength?.toFixed(1) }} mm</el-descriptions-item>
        <el-descriptions-item label="壁厚数据">{{ rfmStore.wallThicknessData.length }} 条</el-descriptions-item>
      </el-descriptions>
    </el-card>

    <!-- Process design params display -->
    <el-card v-if="rfmStore.hasSession && showParams" class="section-card">
      <template #header><span>工艺设计参数</span></template>
      <el-descriptions :column="3" border size="small">
        <el-descriptions-item label="L1 (扩口段长度)">{{ rfmStore.L1?.toFixed(1) }} mm</el-descriptions-item>
        <el-descriptions-item label="T3 (壁厚)">{{ rfmStore.T3?.toFixed(2) }} mm</el-descriptions-item>
        <el-descriptions-item label="D1 (扩口段大径)">{{ rfmStore.D1?.toFixed(2) }} mm</el-descriptions-item>
        <el-descriptions-item label="D2 (TP抽段小径)">{{ rfmStore.D2?.toFixed(2) }} mm</el-descriptions-item>
        <el-descriptions-item label="D3 (直线段直径)">{{ rfmStore.D3?.toFixed(2) }} mm</el-descriptions-item>
        <el-descriptions-item label="L4 (直线段长度)">{{ rfmStore.L4?.toFixed(1) }} mm</el-descriptions-item>
      </el-descriptions>
    </el-card>

    <!-- Operation config (slot) -->
    <el-card
      v-if="rfmStore.hasSession"
      class="section-card"
      v-loading="generating"
      :element-loading-text="generatingStage"
      element-loading-background="rgba(255,255,255,0.85)"
    >
      <template #header><span>操作参数</span></template>
      <el-alert v-if="analysisWarnings" :title="analysisWarnings" type="warning" :closable="false" style="margin-bottom:12px" />
      <slot :config="config" />
      <MoldOutputOptions :config="config" />
      <div style="margin-top:12px; display:flex; gap:8px">
        <el-button type="primary" @click="handleGenerate" :loading="generating">
          {{ props.operation === 'belling' ? '生成芯轴与型腔' : '生成模型' }}
        </el-button>
        <el-button v-if="sessionReady" @click="regenerate" :loading="generating">
          重新生成
        </el-button>
      </div>
    </el-card>

    <!-- Result -->
    <el-card v-if="sessionReady" class="section-card">
      <template #header><span>生成结果<span v-if="rfmStore.tubeNumber"> · {{ rfmStore.tubeNumber }}</span></span></template>
      <el-alert v-if="configChanged" title="参数已修改，请重新生成后再保存或下载" type="warning" :closable="false" />
      <p v-if="resultInfo.mold_info && (props.operation !== 'belling' || activePreviewTab === 'mold')">模体 XYZ：{{ resultInfo.mold_info.size_xyz_mm.map(v => v.toFixed(1)).join(' × ') }} mm；最小单侧余量：{{ resultInfo.mold_info.minimum_margin_mm.toFixed(2) }} mm。</p>
      <p v-if="resultInfo.section_summary">截面来源：{{ resultInfo.section_summary.source }}；原始站位：{{ resultInfo.section_summary.stations }} 个。</p>
      <p v-if="resultInfo.section_summary?.full_axes_min_mm">生成截面 X/Y 全轴长范围：{{ resultInfo.section_summary.full_axes_min_mm.map(v => v.toFixed(3)).join(' / ') }} 至 {{ resultInfo.section_summary.full_axes_max_mm.map(v => v.toFixed(3)).join(' / ') }} mm。</p>
      <el-descriptions v-if="props.operation !== 'belling'" :column="2" border size="small" style="margin-bottom:12px">
        <el-descriptions-item label="顶点数">{{ resultInfo.vertices?.toLocaleString() }}</el-descriptions-item>
        <el-descriptions-item label="面数">{{ resultInfo.faces?.toLocaleString() }}</el-descriptions-item>
      </el-descriptions>

      <!-- 3D Preview — operations with paired models use two viewers -->
      <div v-if="resultInfo.model_kind === 'mold' && props.operation !== 'belling'" class="viewer-wrap">
        <el-switch v-model="cutaway" active-text="剖开查看内部（仅影响预览）" />
        <StlViewer :key="previewKey" :url="previewUrl" :cutaway="cutaway" height="440" />
      </div>
      <div v-else-if="props.operation === 'shaping'">
        <el-tabs v-model="activePreviewTab" style="margin-top:8px">
          <el-tab-pane label="外径形腔" name="outer">
            <div class="viewer-wrap">
              <StlViewer v-if="activePreviewTab === 'outer'" ref="outerViewerRef" :key="outerPreviewKey" :url="outerPreviewUrl" height="380" />
            </div>
          </el-tab-pane>
          <el-tab-pane label="实心内径" name="inner">
            <div class="viewer-wrap">
              <StlViewer v-if="activePreviewTab === 'inner' && hasInnerMold" ref="innerViewerRef" :key="innerPreviewKey" :url="innerPreviewUrl" height="380" />
            </div>
          </el-tab-pane>
        </el-tabs>
      </div>
      <div v-else-if="props.operation === 'belling'">
        <p v-if="mandrelInfo && activePreviewTab === 'mandrel'">芯轴：型线区间 0～{{ mandrelInfo.profile_interval_mm[1].toFixed(3) }} mm；实际长度 {{ mandrelInfo.model_length_mm.toFixed(3) }} mm；首端直径 {{ mandrelInfo.diameters_mm[0].toFixed(3) }} mm；末端直径 {{ mandrelInfo.diameters_mm.at(-1).toFixed(3) }} mm。</p>
        <p v-if="cavityInfo && activePreviewTab === 'cavity'">型腔：全长 {{ cavityInfo.model_length_mm.toFixed(3) }} mm；首端直径 {{ cavityInfo.diameters_mm[0].toFixed(3) }} mm；末端直径 {{ cavityInfo.diameters_mm.at(-1).toFixed(3) }} mm。</p>
        <el-tabs v-model="activePreviewTab" style="margin-top:8px">
          <el-tab-pane label="扩口芯轴" name="mandrel" :disabled="!hasMandrel">
            <div class="viewer-wrap">
              <StlViewer v-if="activePreviewTab === 'mandrel' && hasMandrel" :key="mandrelPreviewKey" :url="mandrelPreviewUrl" color="#e79b35" height="380" />
            </div>
          </el-tab-pane>
          <el-tab-pane label="扩口型腔（全长）" name="cavity" :disabled="!hasCavityModel">
            <div class="viewer-wrap">
              <StlViewer v-if="activePreviewTab === 'cavity' && hasCavityModel" ref="cavityViewerRef" :key="cavityPreviewKey" :url="cavityPreviewUrl" height="380" />
            </div>
          </el-tab-pane>
          <el-tab-pane v-if="resultInfo.model_kind === 'mold'" label="外部反切模具" name="mold">
            <el-switch v-model="cutaway" active-text="剖开查看内部（仅影响预览）" />
            <StlViewer v-if="activePreviewTab === 'mold'" :key="previewKey" :url="previewUrl" :cutaway="cutaway" height="380" />
          </el-tab-pane>
        </el-tabs>
      </div>
      <div v-else class="viewer-wrap">
        <StlViewer ref="viewerRef" :key="previewKey" :url="previewUrl" height="380" />
      </div>

      <div v-if="!configChanged" style="display:flex; gap:8px; flex-wrap:wrap; margin-top:12px">
        <el-button type="primary" @click="handleSave" :loading="saving">保存</el-button>
        <el-button type="warning" @click="handleDownload">{{ primaryDownloadText }}</el-button>
        <el-button v-if="hasMandrel && resultInfo.model_kind === 'mold'" type="warning" @click="handleDownloadMandrel">下载扩口芯轴STEP</el-button>
        <el-button v-if="hasInnerMold" type="info" @click="handleDownloadInner">下载实心内径STEP</el-button>
        <el-button v-if="hasCavityModel" type="info" @click="handleDownloadCavity">下载扩口腔体STEP</el-button>
      </div>
    </el-card>
  </div>
</template>

<script setup>
import { computed, ref, reactive, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { useRfmStore } from '@/stores/rfm'
import { rfmApi } from '@/api/rfm'
import StlViewer from '@/components/StlViewer.vue'
import MoldOutputOptions from '@/components/rfm/MoldOutputOptions.vue'
import { saveBlob } from '@/utils/download'

const props = defineProps({
  operation: { type: String, required: true },
  showParams: { type: Boolean, default: true },
})

const emit = defineEmits(['generated'])

const rfmStore = useRfmStore()
const generating = ref(false)
const generatingStage = ref('正在生成模型，请稍候…')
const saving = ref(false)
const sessionReady = ref(false)
const hasInnerMold = ref(false)
const hasCavityModel = ref(false)
const hasMandrel = ref(false)
const mandrelInfo = ref(null)
const cavityInfo = ref(null)
const mandrelPreviewUrl = ref('')
const mandrelPreviewKey = ref(0)
const resultInfo = ref({ vertices: 0, faces: 0 })
const analysisWarnings = ref('')
const previewKey = ref(0)
const outerPreviewKey = ref(0)
const innerPreviewKey = ref(0)
const cavityPreviewKey = ref(0)
const previewUrl = ref('')
const outerPreviewUrl = ref('')
const innerPreviewUrl = ref('')
const cavityPreviewUrl = ref('')
const activePreviewTab = ref('outer')
const rfmSessionId = ref('')
const viewerRef = ref(null)
const outerViewerRef = ref(null)
const innerViewerRef = ref(null)
const cavityViewerRef = ref(null)
const config = reactive({ mold_enabled: false, mold_auto_size: true, mold_margin: 15 })
const cutaway = ref(true)
const generatedConfig = ref('')
const configChanged = computed(() => generatedConfig.value !== JSON.stringify(config))

const primaryDownloadText = computed(() => {
  if (resultInfo.value.model_kind === 'mold') return '下载反切模具 STEP'
  if (props.operation === 'belling') return '下载扩口芯轴STEP'
  if (props.operation === 'shaping') return '下载外径形腔STEP'
  return '下载STEP'
})

watch(
  () => rfmStore.designRecord?.id,
  () => {
    if (!rfmStore.hasSession) return
    sessionReady.value = false
    analysisWarnings.value = ''
    for (const key of Object.keys(config)) delete config[key]
    Object.assign(config, { mold_enabled: false, mold_auto_size: true, mold_margin: 15 })
    if (props.operation === 'belling') {
      config.belling_length = Math.min(rfmStore.L1 > 0 ? rfmStore.L1 : 200, rfmStore.centerlineLength || 200)
      config.length_allowance = 0
      config.wall_thickness = rfmStore.T3 > 0 ? rfmStore.T3 : 2.0
      config.wall_thickness_source = rfmStore.T3 > 0 ? 'constant' : 'data'
    } else if (props.operation === 'flattening') {
      config.flattening_length = rfmStore.L1 > 0 ? rfmStore.L1 : 200
      config.flattening_allowance = 0
      config.total_length = rfmStore.centerlineLength > 0 ? rfmStore.centerlineLength : undefined
      config.transition_length = 150.0
      config.num_sections = 200
    } else if (props.operation === 'bending') {
      config.num_sections = 152
      config.flattening_executed = false
      config.flattening_length = rfmStore.L1 > 0 ? rfmStore.L1 : 200
      config.transition_length = 150
      config.flattening_allowance = 0
      const previous = rfmStore.processConfigs.flattening
      if (previous) {
        for (const key of ['ellipse_x', 'ellipse_y', 'flattening_length', 'transition_length', 'flattening_allowance', 'total_length', 'num_sections']) {
          if (previous[key] !== undefined) config[key] = previous[key]
        }
        config.flattening_executed = true
      }
    }
    Object.assign(config, rfmStore.processConfigs[props.operation] || {})
  },
  { immediate: true }
)

async function handleGenerate() {
  if (!rfmStore.hasSession) {
    ElMessage.warning('请先加载数据')
    return
  }
  generating.value = true
  generatingStage.value = '正在初始化会话…'
  sessionReady.value = false
  hasInnerMold.value = false
  hasCavityModel.value = false
  hasMandrel.value = false
  mandrelInfo.value = null
  cavityInfo.value = null
  try {
    const designId = rfmStore.designRecord?.id
    const initRes = await rfmApi.initFromDesign(designId, props.operation)
    if (!initRes.data.success) {
      ElMessage.error(initRes.data.message || '初始化失败')
      return
    }
    const sid = initRes.data.session_id
    analysisWarnings.value = (initRes.data.analysis_quality?.warnings || []).join('；')
    generatingStage.value = '正在应用操作参数…'
    const effectiveConfig = { ...initRes.data.config, ...config }
    if (!effectiveConfig.total_length) effectiveConfig.total_length = initRes.data.config.total_length
    const processRes = await rfmApi.process(sid, effectiveConfig)
    if (!processRes.data.success) throw new Error(processRes.data.message || '参数保存失败')

    generatingStage.value = '正在生成模型（复杂管件可能需要数分钟，请勿关闭页面）…'
    const genRes = await rfmApi.generate(sid)
    if (!genRes.data.success) {
      ElMessage.error(genRes.data.message || '生成失败')
      return
    }

    resultInfo.value = {
      vertices: genRes.data.vertices,
      faces: genRes.data.faces,
      model_kind: genRes.data.model_kind,
      mold_info: genRes.data.mold_info,
      section_summary: genRes.data.section_summary,
    }
    rfmSessionId.value = sid

    if (genRes.data.model_kind === 'mold') {
      previewUrl.value = rfmApi.previewUrl(sid, Date.now())
      previewKey.value++
      const sizes = genRes.data.mold_info.size_xyz_mm
      for (const [i, axis] of ['x', 'y', 'z'].entries()) config['mold_size_' + axis] = sizes[i]
    }
    if (props.operation === 'belling') {
      generatingStage.value = '正在生成扩口芯轴…'
      const mandrelRes = genRes.data.model_kind === 'mandrel' ? genRes : await rfmApi.generateMandrel(sid)
      if (!mandrelRes.data.success) throw new Error(mandrelRes.data.message || '芯轴生成失败')
      hasMandrel.value = true
      mandrelInfo.value = mandrelRes.data.belling_profile
      mandrelPreviewUrl.value = rfmApi.previewMandrelUrl(sid, Date.now())
      mandrelPreviewKey.value++
      activePreviewTab.value = 'mandrel'
      generatingStage.value = '芯轴已生成，正在生成扩口型腔…'
      const cavityRes = await rfmApi.generateCavity(sid)
      if (!cavityRes.data.success) throw new Error(cavityRes.data.message || '扩口型腔生成失败')
      hasCavityModel.value = true
      cavityInfo.value = cavityRes.data.belling_profile
      cavityPreviewUrl.value = rfmApi.previewCavityUrl(sid, Date.now())
      cavityPreviewKey.value++
    } else if (genRes.data.model_kind === 'mold') {
      // Primary mold preview was set above.
    } else if (props.operation === 'shaping') {
      activePreviewTab.value = 'outer'
      const outerCacheKey = Date.now()
      outerPreviewUrl.value = rfmApi.previewUrl(sid, outerCacheKey)
      outerPreviewKey.value++
      sessionReady.value = true

      try {
        generatingStage.value = '外径模型已生成，正在生成实心内径（可能需要 1~3 分钟）…'
        const innerRes = await rfmApi.generateInner(sid)
        if (!innerRes.data.success) {
          throw new Error(innerRes.data.message || '实心内径生成失败')
        }
        hasInnerMold.value = true
        innerPreviewUrl.value = rfmApi.previewInnerUrl(sid, Date.now())
        innerPreviewKey.value++
      } catch (e) {
        hasInnerMold.value = false
        innerPreviewUrl.value = ''
        ElMessage.error(e.response?.data?.message || e.message || '实心内径生成失败')
      }
      rfmSessionId.value = sid
    } else {
      previewUrl.value = rfmApi.previewUrl(sid, Date.now())
      previewKey.value++
      rfmSessionId.value = sid
    }

    sessionReady.value = true
    rfmStore.rememberProcessConfig(props.operation, effectiveConfig)
    generatedConfig.value = JSON.stringify(config)
    emit('generated')
    ElMessage.success(props.operation === 'belling' ? '扩口芯轴与型腔已生成' : genRes.data.model_kind === 'mold' ? '反切模具生成成功' : '模型生成成功')
  } catch (e) {
    ElMessage.error(e.response?.data?.message || e.message || '生成失败')
  } finally {
    generating.value = false
    generatingStage.value = '正在生成模型，请稍候…'
  }
}

async function regenerate() {
  sessionReady.value = false
  hasInnerMold.value = false
  hasCavityModel.value = false
  await handleGenerate()
}

async function handleSave() {
  if (!rfmSessionId.value) return
  saving.value = true
  try {
    const res = await rfmApi.save(rfmSessionId.value)
    if (res.data.success) ElMessage.success('保存成功')
    else ElMessage.error(res.data.message)
  } catch { ElMessage.error('保存失败') }
  finally { saving.value = false }
}

async function handleDownload() {
  if (!rfmSessionId.value) return
  try {
    const res = await rfmApi.download(rfmSessionId.value)
    const name = resultInfo.value.model_kind === 'mold' ? '反切模具.step' : props.operation === 'belling'
      ? '扩口芯轴.step'
      : props.operation === 'shaping'
        ? '外径形腔.step'
        : 'rfm_model.step'
    saveBlob(res.data, name)
    ElMessage.success('下载成功')
  } catch {
    ElMessage.error('下载失败，请确认已登录')
  }
}

async function handleDownloadInner() {
  if (!rfmSessionId.value) return
  try {
    const res = await rfmApi.downloadInner(rfmSessionId.value)
    saveBlob(res.data, '实心内径.step')
    ElMessage.success('下载成功')
  } catch {
    ElMessage.error('下载失败，请确认已登录')
  }
}

async function handleDownloadMandrel() {
  if (!rfmSessionId.value) return
  try {
    const res = await rfmApi.downloadMandrel(rfmSessionId.value)
    saveBlob(res.data, '扩口芯轴.step')
    ElMessage.success('下载成功')
  } catch { ElMessage.error('芯轴下载失败，请重新生成') }
}

async function handleDownloadCavity() {
  if (!rfmSessionId.value) return
  try {
    const res = await rfmApi.downloadCavity(rfmSessionId.value)
    saveBlob(res.data, '扩口腔体.step')
    ElMessage.success('下载成功')
  } catch {
    ElMessage.error('下载失败，请确认已登录')
  }
}
</script>

<style scoped>
.rfm-shell { display: flex; flex-direction: column; gap: 16px; }
.section-card { max-width: 1000px; }
.viewer-wrap { margin-bottom: 12px; }
</style>
