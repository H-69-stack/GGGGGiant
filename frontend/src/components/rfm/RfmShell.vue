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

      <!-- 3D Preview — shape operation has two viewers (outer + inner) -->
      <div v-if="props.operation === 'shaping'">
        <el-tabs v-model="activePreviewTab" style="margin-top:8px">
          <el-tab-pane label="外径形腔" name="outer">
            <div class="viewer-wrap">
              <StlViewer ref="outerViewerRef" :key="outerPreviewKey" height="380" />
            </div>
          </el-tab-pane>
          <el-tab-pane label="实心内壁" name="inner">
            <div class="viewer-wrap">
              <StlViewer ref="innerViewerRef" :key="innerPreviewKey" height="380" />
            </div>
          </el-tab-pane>
        </el-tabs>
      </div>
      <div v-else class="viewer-wrap">
        <StlViewer ref="viewerRef" :key="previewKey" height="380" />
      </div>

      <div style="display:flex; gap:8px; flex-wrap:wrap; margin-top:12px">
        <el-button type="primary" @click="handleSave" :loading="saving">保存</el-button>
        <el-button type="warning" @click="handleDownload">下载STL</el-button>
        <el-button v-if="hasInnerMold" type="info" @click="handleDownloadInner">下载内模STL</el-button>
      </div>
    </el-card>
  </div>
</template>

<script setup>
import { ref, reactive, watch, nextTick } from 'vue'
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
const resultInfo = ref({ vertices: 0, faces: 0 })
const previewKey = ref(0)
const outerPreviewKey = ref(0)
const innerPreviewKey = ref(0)
const activePreviewTab = ref('outer')
const rfmSessionId = ref('')
const viewerRef = ref(null)
const outerViewerRef = ref(null)
const innerViewerRef = ref(null)
const config = reactive({})

watch(
  () => rfmStore.designParams,
  (params) => {
    if (!params || Object.keys(params).length === 0) return
    if (props.operation === 'belling') {
      config.belling_length = rfmStore.L1 > 0 ? rfmStore.L1 : 200
      config.length_allowance = 0
      config.wall_thickness = rfmStore.T3 > 0 ? rfmStore.T3 : 2.0
    } else if (props.operation === 'flattening') {
      config.flattening_length = rfmStore.L1 > 0 ? rfmStore.L1 : 200
      config.flattening_allowance = 0
      config.transition_length = 5.0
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
      try {
        await rfmApi.generateInner(sid)
        hasInnerMold.value = true
      } catch { /* optional */ }

      // Fetch both outer and inner STL data before remounting viewers
      const [outerRes, innerRes] = await Promise.all([
        fetch(rfmApi.previewUrl(sid)),
        fetch(rfmApi.previewInnerUrl(sid)),
      ])
      if (!outerRes.ok) throw new Error(`外模预览加载失败: HTTP ${outerRes.status}`)
      if (!innerRes.ok) throw new Error(`内模预览加载失败: HTTP ${innerRes.status}`)
      const outerBuf = await outerRes.arrayBuffer()
      const innerBuf = await innerRes.arrayBuffer()

      rfmSessionId.value = sid
      outerPreviewKey.value++
      innerPreviewKey.value++
      sessionReady.value = true
      await nextTick()
      if (outerViewerRef.value) outerViewerRef.value.loadFromData(outerBuf)
      if (innerViewerRef.value) innerViewerRef.value.loadFromData(innerBuf)
      activePreviewTab.value = 'outer'
    } else {
      // Original single-viewer flow
      const previewRes = await fetch(rfmApi.previewUrl(sid))
      if (!previewRes.ok) {
        const errBody = await previewRes.json().catch(() => ({}))
        throw new Error(errBody.message || `预览加载失败: HTTP ${previewRes.status}`)
      }
      const buffer = await previewRes.arrayBuffer()
      rfmSessionId.value = sid
      previewKey.value++
      sessionReady.value = true
      await nextTick()
      if (viewerRef.value) viewerRef.value.loadFromData(buffer)
    }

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
  window.open(rfmApi.previewInnerUrl(rfmSessionId.value), '_blank')
}
</script>

<style scoped>
.rfm-shell { display: flex; flex-direction: column; gap: 16px; }
.section-card { max-width: 1000px; }
.viewer-wrap { margin-bottom: 12px; }
</style>
