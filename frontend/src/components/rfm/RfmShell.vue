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
    <el-card v-if="rfmStore.hasSession" class="section-card">
      <template #header><span>操作参数</span></template>
      <slot :config="config" />
      <div style="margin-top:12px; display:flex; gap:8px">
        <el-button type="primary" @click="handleGenerate" :loading="generating">
          生成模型
        </el-button>
        <el-button v-if="sessionReady" @click="regenerate" :loading="generating">
          重新生成
        </el-button>
      </div>
    </el-card>

    <!-- Result -->
    <el-card v-if="sessionReady" class="section-card">
      <template #header><span>生成结果</span></template>
      <el-descriptions :column="2" border size="small" style="margin-bottom:12px">
        <el-descriptions-item label="顶点数">{{ resultInfo.vertices?.toLocaleString() }}</el-descriptions-item>
        <el-descriptions-item label="面数">{{ resultInfo.faces?.toLocaleString() }}</el-descriptions-item>
      </el-descriptions>

      <!-- 3D Preview — operations with paired models use two viewers -->
      <div v-if="props.operation === 'shaping'">
        <el-tabs v-model="activePreviewTab" style="margin-top:8px">
          <el-tab-pane label="外径形腔" name="outer">
            <div class="viewer-wrap">
              <StlViewer ref="outerViewerRef" :key="outerPreviewKey" :url="outerPreviewUrl" height="380" />
            </div>
          </el-tab-pane>
          <el-tab-pane label="实心内径" name="inner">
            <div class="viewer-wrap">
              <StlViewer ref="innerViewerRef" :key="innerPreviewKey" :url="innerPreviewUrl" height="380" />
            </div>
          </el-tab-pane>
        </el-tabs>
      </div>
      <div v-else-if="props.operation === 'belling'">
        <el-tabs v-model="activePreviewTab" style="margin-top:8px">
          <el-tab-pane label="扩口芯轴" name="mandrel">
            <div class="viewer-wrap">
              <StlViewer ref="viewerRef" :key="previewKey" :url="previewUrl" height="380" />
            </div>
          </el-tab-pane>
          <el-tab-pane label="扩口腔体" name="cavity">
            <div class="viewer-wrap">
              <StlViewer ref="cavityViewerRef" :key="cavityPreviewKey" :url="cavityPreviewUrl" height="380" />
            </div>
          </el-tab-pane>
        </el-tabs>
      </div>
      <div v-else class="viewer-wrap">
        <StlViewer ref="viewerRef" :key="previewKey" :url="previewUrl" height="380" />
      </div>

      <div style="display:flex; gap:8px; flex-wrap:wrap; margin-top:12px">
        <el-button type="primary" @click="handleSave" :loading="saving">保存</el-button>
        <el-button type="warning" @click="handleDownload">{{ primaryDownloadText }}</el-button>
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

const props = defineProps({
  operation: { type: String, required: true },
  showParams: { type: Boolean, default: true },
})

const emit = defineEmits(['generated'])

const rfmStore = useRfmStore()
const generating = ref(false)
const saving = ref(false)
const sessionReady = ref(false)
const hasInnerMold = ref(false)
const hasCavityModel = ref(false)
const resultInfo = ref({ vertices: 0, faces: 0 })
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
const config = reactive({})
const _configInitialized = ref(false)

const primaryDownloadText = computed(() => {
  if (props.operation === 'belling') return '下载扩口芯轴STEP'
  if (props.operation === 'shaping') return '下载外径形腔STEP'
  return '下载STEP'
})

watch(
  () => rfmStore.designParams,
  (params) => {
    if (!params || Object.keys(params).length === 0) return
    // Only reset config on first load; don't reset if user already modified it
    if (_configInitialized.value) return
    _configInitialized.value = true
    if (props.operation === 'belling') {
      config.belling_length = rfmStore.L1 > 0 ? rfmStore.L1 : 200
      config.length_allowance = 0
      config.wall_thickness = rfmStore.T3 > 0 ? rfmStore.T3 : 2.0
    } else if (props.operation === 'flattening') {
      config.flattening_length = rfmStore.L1 > 0 ? rfmStore.L1 : 200
      config.flattening_allowance = 0
      config.transition_length = 150.0
    } else if (props.operation === 'bending') {
      config.num_sections = 152
      config.flattening_executed = false
    }
  },
  { immediate: true }
)

async function handleGenerate() {
  if (!rfmStore.hasSession) {
    ElMessage.warning('请先加载数据')
    return
  }
  generating.value = true
  sessionReady.value = false
    hasInnerMold.value = false
    hasCavityModel.value = false
  try {
    const designId = rfmStore.designRecord?.id
    const initRes = await rfmApi.initFromDesign(designId, props.operation)
    if (!initRes.data.success) {
      ElMessage.error(initRes.data.message || '初始化失败')
      return
    }
    const sid = initRes.data.session_id
    await rfmApi.process(sid, { ...config })

    const genRes = await rfmApi.generate(sid)
    if (!genRes.data.success) {
      ElMessage.error(genRes.data.message || '生成失败')
      return
    }

    resultInfo.value = {
      vertices: genRes.data.vertices,
      faces: genRes.data.faces,
    }
    rfmSessionId.value = sid

    if (props.operation === 'shaping') {
      activePreviewTab.value = 'outer'
      const outerCacheKey = Date.now()
      outerPreviewUrl.value = rfmApi.previewUrl(sid, outerCacheKey)
      outerPreviewKey.value++
      sessionReady.value = true

      try {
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
    } else if (props.operation === 'belling') {
      activePreviewTab.value = 'mandrel'
      previewUrl.value = rfmApi.previewUrl(sid, Date.now())
      previewKey.value++
      sessionReady.value = true

      try {
        const cavityRes = await rfmApi.generateCavity(sid)
        if (!cavityRes.data.success) {
          throw new Error(cavityRes.data.message || '扩口腔体生成失败')
        }
        hasCavityModel.value = true
        cavityPreviewUrl.value = rfmApi.previewCavityUrl(sid, Date.now())
        cavityPreviewKey.value++
      } catch (e) {
        hasCavityModel.value = false
        cavityPreviewUrl.value = ''
        ElMessage.error(e.response?.data?.message || e.message || '扩口腔体生成失败')
      }
      rfmSessionId.value = sid
    } else {
      previewUrl.value = rfmApi.previewUrl(sid, Date.now())
      previewKey.value++
      rfmSessionId.value = sid
    }

    sessionReady.value = true
    emit('generated')
    ElMessage.success('模型生成成功')
  } catch (e) {
    ElMessage.error(e.message || '生成失败')
  } finally {
    generating.value = false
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

function handleDownload() {
  if (!rfmSessionId.value) return
  window.open(rfmApi.downloadUrl(rfmSessionId.value), '_blank')
}

function handleDownloadInner() {
  if (!rfmSessionId.value) return
  window.open(rfmApi.downloadInnerUrl(rfmSessionId.value), '_blank')
}

function handleDownloadCavity() {
  if (!rfmSessionId.value) return
  window.open(rfmApi.downloadCavityUrl(rfmSessionId.value), '_blank')
}
</script>

<style scoped>
.rfm-shell { display: flex; flex-direction: column; gap: 16px; }
.section-card { max-width: 1000px; }
.viewer-wrap { margin-bottom: 12px; }
</style>
