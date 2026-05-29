<template>
  <div style="padding: 16px; max-width: 900px; margin: 0 auto;">
    <h3>Shaping Debug</h3>
    <el-button type="primary" @click="runFullFlow" :loading="loading">
      完整测试（init→process→generate→generateInner→预览）
    </el-button>
    <el-button @click="testStlLoader" :loading="testingLoader">
      测试 STLLoader（直接下载 STL 文件）
    </el-button>

    <div v-if="steps.length" style="margin-top:12px">
      <el-tag v-for="s in steps" :key="s.label" :type="s.ok ? 'success' : 'danger'" style="margin:4px">
        {{ s.label }}: {{ s.value }} {{ s.ok ? '✓' : '✗' }}
      </el-tag>
    </div>

    <div v-if="outerSize" style="margin-top:8px; color:green; font-weight:bold">
      外模STL: {{ outerSize }} bytes ✓
    </div>
    <div v-if="innerSize" style="margin-top:4px; color:green; font-weight:bold">
      内模STL: {{ innerSize }} bytes ✓
    </div>
    <div v-if="error" style="margin-top:8px; color:red">
      错误: {{ error }}
    </div>

    <div v-if="debugInfo" style="margin-top:16px; background:#f5f5f5; padding:12px; border-radius:4px; font-family:monospace; font-size:12px; white-space:pre-wrap">
      {{ debugInfo }}
    </div>

    <div style="margin-top:24px">
      <h4>内模 STL 数据预览（直接加载）</h4>
      <StlViewer ref="directViewerRef" :height="400" color="#ff6600" />
    </div>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import { rfmApi } from '@/api/rfm'
import StlViewer from '@/components/StlViewer.vue'
import * as THREE from 'three'
import { STLLoader } from 'three/examples/jsm/loaders/STLLoader.js'

const loading = ref(false)
const testingLoader = ref(false)
const steps = ref([])
const outerSize = ref(0)
const innerSize = ref(0)
const error = ref('')
const debugInfo = ref('')
const directViewerRef = ref(null)
const designRecord = ref(null)

// Try to get from rfmStore
try {
  const { useRfmStore } = await import('@/stores/rfm')
  const store = useRfmStore()
  designRecord.value = store.designRecord
  debugInfo.value += `rfmStore.designRecord: ${JSON.stringify(store.designRecord)}\n`
  debugInfo.value += `rfmStore.hasSession: ${store.hasSession}\n`
} catch(e) {
  debugInfo.value += `rfmStore import error: ${e}\n`
}

async function testStlLoader() {
  testingLoader.value = true
  debugInfo.value = 'Loading STL directly from server...\n'
  try {
    const sid = 'rfm_design_5_shaping'
    // Try to re-generate first
    await rfmApi.process(sid, {}).catch(() => {})
    await rfmApi.generate(sid).catch(() => {})
    await rfmApi.generateInner(sid).catch(() => {})

    const url = rfmApi.previewInnerUrl(sid)
    debugInfo.value += `URL: ${url}\n`

    const r = await fetch(url)
    debugInfo.value += `Status: ${r.status}\n`
    debugInfo.value += `Content-Length: ${r.headers.get('content-length')}\n`
    const buf = await r.arrayBuffer()
    debugInfo.value += `ArrayBuffer byteLength: ${buf.byteLength}\n`

    // Test STLLoader
    const loader = new STLLoader()
    debugInfo.value += 'STLLoader instantiated\n'
    try {
      const geom = loader.parse(buf)
      debugInfo.value += `Parsed! Vertices: ${geom.attributes?.position?.count}\n`
      directViewerRef.value?.loadFromData(buf)
    } catch(e) {
      debugInfo.value += `Parse error: ${e}\n`
    }
  } catch(e) {
    debugInfo.value += `Error: ${e.message}\n`
  } finally {
    testingLoader.value = false
  }
}

async function runFullFlow() {
  loading.value = true
  steps.value = []
  error.value = ''
  outerSize.value = 0
  innerSize.value = 0
  debugInfo.value = ''

  try {
    const designId = 5

    const r1 = await rfmApi.initFromDesign(designId, 'shaping')
    steps.value.push({ label: 'init', value: r1.data.success ? 'OK' : r1.data.message, ok: !!r1.data.success })
    if (!r1.data.success) throw new Error(r1.data.message)
    const sid = r1.data.session_id
    debugInfo.value = `Session: ${sid}\n`

    const r2 = await rfmApi.process(sid, {})
    steps.value.push({ label: 'process', value: r2.data.success ? 'OK' : r2.data.message, ok: !!r2.data.success })

    const r3 = await rfmApi.generate(sid)
    steps.value.push({
      label: 'generate(外模)',
      value: `${r3.data.success ? 'OK' : r3.data.message} (${r3.data.vertices || 0} verts)`,
      ok: !!r3.data.success
    })
    if (!r3.data.success) throw new Error(r3.data.message)

    const r4 = await rfmApi.generateInner(sid)
    steps.value.push({
      label: 'generateInner(内模)',
      value: `${r4.data.success ? 'OK' : r4.data.message} (${r4.data.vertices || 0} verts)`,
      ok: !!r4.data.success
    })
    if (!r4.data.success) throw new Error(r4.data.message)

    const r5 = await fetch(rfmApi.previewUrl(sid))
    if (!r5.ok) {
      const err = await r5.json().catch(() => ({}))
      throw new Error(`外模预览失败: ${err.message || r5.status}`)
    }
    const outerBuf = await r5.arrayBuffer()
    outerSize.value = outerBuf.byteLength
    debugInfo.value += `外模 buf: ${outerBuf.byteLength} bytes\n`

    const r6 = await fetch(rfmApi.previewInnerUrl(sid))
    if (!r6.ok) {
      const err = await r6.json().catch(() => ({}))
      throw new Error(`内模预览失败: ${err.message || r6.status}`)
    }
    const innerBuf = await r6.arrayBuffer()
    innerSize.value = innerBuf.byteLength
    debugInfo.value += `内模 buf: ${innerBuf.byteLength} bytes\n`

    steps.value.push({ label: '外模preview', value: `${r5.status} (${outerBuf.byteLength} bytes)`, ok: true })
    steps.value.push({ label: '内模preview', value: `${r6.status} (${innerBuf.byteLength} bytes)`, ok: true })

  } catch (e) {
    error.value = e.message
    debugInfo.value += `ERROR: ${e.message}\n`
  } finally {
    loading.value = false
  }
}
</script>
