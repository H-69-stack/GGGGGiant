<template>
  <div class="gpu-plugin-bar" :class="{ 'is-compact': isCompact, 'is-collapsible': collapsible }">
    <!-- 紧凑折叠摘要条（仅 collapsible=true 时显示） -->
    <div v-if="collapsible" class="gpu-summary-row" @click="expanded = !expanded">
      <div class="gpu-summary-left">
        <span class="gpu-label">计算后端</span>
        <span class="gpu-summary-backend">{{ backendLabel(selected) }}</span>
        <el-tag :type="tagType" size="small" effect="light">
          {{ statusText }}
        </el-tag>
      </div>
      <el-button
        size="small"
        text
        type="primary"
        class="gpu-toggle-btn"
        data-press-only="true"
        @click.stop="expanded = !expanded"
      >
        {{ expanded ? '收起' : '切换 / 详情' }}
      </el-button>
    </div>

    <template v-if="!collapsible || expanded">
      <div class="gpu-main">
        <span v-if="!collapsible" class="gpu-label">计算后端</span>
        <el-radio-group
          v-model="selected"
          class="gpu-mode-group"
          size="small"
          :disabled="switching"
          @change="onModeChange"
        >
          <el-radio value="local_ocp">本地 OCP (CPU)</el-radio>
          <el-radio value="local_gpu" :disabled="localGpuDisabled">本地 GPU</el-radio>
          <el-radio value="cloud_gpu" :disabled="cloudGpuDisabled">云端 GPU</el-radio>
        </el-radio-group>
        <el-tag v-if="!collapsible" :type="tagType" size="small" effect="light">
          {{ statusText }}
        </el-tag>
        <el-button
          size="small"
          text
          type="primary"
          class="gpu-refresh"
          :loading="probing"
          @click="refresh(true)"
        >
          {{ probing ? '检测中...' : '刷新检测' }}
        </el-button>
      </div>
      <div class="gpu-meta">
        <div class="gpu-desc-row" :class="{ 'is-active': selected === 'local_ocp', 'is-warn': localOcp.available === false }">
          <span class="gpu-desc-name">本地 OCP (CPU)</span>
          <span class="gpu-desc-text">{{ localOcpText }}</span>
        </div>
        <div class="gpu-desc-row" :class="{ 'is-active': selected === 'local_gpu', 'is-warn': localGpu.available === false }">
          <span class="gpu-desc-name">本地 GPU</span>
          <span class="gpu-desc-text">{{ localGpuText }}</span>
        </div>
        <div class="gpu-desc-row" :class="{ 'is-active': selected === 'cloud_gpu', 'is-warn': !cloudGpu.installed || cloudGpu.reachable === false }">
          <span class="gpu-desc-name">云端 GPU</span>
          <span class="gpu-desc-text">{{ cloudStatusText }}</span>
        </div>
        <div v-if="cloudGpu.installed && (cloudGpu.url || cloudSlotSummary)" class="gpu-desc cloud-detail">
          <span v-if="cloudGpu.url" class="gpu-url">服务：{{ cloudGpu.url }}</span>
          <span v-if="cloudSlotSummary" class="gpu-slots">{{ cloudGpu.url ? ' · ' : '' }}卡槽：{{ cloudSlotSummary }}</span>
        </div>
        <div v-if="loadError" class="gpu-err">状态获取失败：{{ loadError }}</div>
        <div class="gpu-tip">
          仅对 STP 生效；本地 GPU / 云端 GPU 失败时仅回退本地 OCP，不自动切换云端，免重启即时生效
        </div>
      </div>
    </template>
  </div>
</template>

<script setup>
import { computed, onActivated, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '@/api/index'

const props = defineProps({
  /** 兼容保留；统一走 /api/pp/gpu-* */
  scope: { type: String, default: 'pp' },
  compact: { type: Boolean, default: false },
  collapsible: { type: Boolean, default: false },
  defaultExpanded: { type: Boolean, default: false },
})

const emit = defineEmits(['change'])

const expanded = ref(props.defaultExpanded)

const API_PREFIX = '/api/pp'
// props 仅用于模板中的 compact / 兼容 scope；前缀统一固定 /api/pp
const isCompact = computed(() => Boolean(props.compact))
const BACKEND_LABELS = {
  local_ocp: '本地 OCP (CPU)',
  local_gpu: '本地 GPU',
  cloud_gpu: '云端 GPU',
}

const selected = ref('local_ocp')
const probing = ref(false)
const switching = ref(false)
const loadError = ref('')

const status = reactive({
  // 旧字段保留兼容
  installed: true,
  enabled: false,
  source: 'default',
  url: '',
  has_token: false,
  fallback: true,
  version: '',
  reachable: null,
  service_version: null,
  slots: [],
  health_error: null,
  // 三态字段
  active_backend: 'local_ocp',
  local_ocp: { available: true, workers: null },
  local_gpu: {
    available: null,
    gpu_name: '',
    vram_mb: null,
    compute_cap: null,
    driver_version: null,
    dll_loaded: false,
    native_dir: '',
    reason: null,
  },
  cloud_gpu: {
    installed: null,
    url: '',
    reachable: null,
    service_version: null,
    capabilities: [],
    slots: [],
    health_error: null,
  },
})

// ── 归一化读取（后端字段暂缺时回退到旧顶层字段/默认值，避免白屏）──
const localOcp = computed(() => {
  const raw = status.local_ocp && typeof status.local_ocp === 'object' ? status.local_ocp : {}
  const workers = Number(raw.workers)
  return {
    available: raw.available !== false,
    workers: Number.isFinite(workers) && workers > 0 ? Math.round(workers) : null,
  }
})

const localGpu = computed(() => {
  const raw = status.local_gpu && typeof status.local_gpu === 'object' ? status.local_gpu : {}
  const vram = Number(raw.vram_mb)
  return {
    available: raw.available === true ? true : raw.available === false ? false : null,
    gpu_name: raw.gpu_name || '',
    vram_mb: Number.isFinite(vram) && vram > 0 ? vram : null,
    compute_cap: raw.compute_cap || null,
    driver_version: raw.driver_version || null,
    dll_loaded: Boolean(raw.dll_loaded),
    native_dir: raw.native_dir || '',
    reason: raw.reason || null,
  }
})

const cloudGpu = computed(() => {
  const raw = status.cloud_gpu && typeof status.cloud_gpu === 'object' ? status.cloud_gpu : {}
  const installed = raw.installed === undefined || raw.installed === null
    ? status.installed !== false
    : Boolean(raw.installed)
  const rawReachable = raw.reachable !== undefined
    ? raw.reachable
    : (status.reachable !== undefined ? status.reachable : null)
  const capabilities = Array.isArray(raw.capabilities)
    ? raw.capabilities
    : (Array.isArray(status.capabilities) ? status.capabilities : [])
  const slots = Array.isArray(raw.slots)
    ? raw.slots
    : (Array.isArray(status.slots) ? status.slots : [])
  return {
    installed,
    url: raw.url || status.url || '',
    reachable: rawReachable === true ? true : rawReachable === false ? false : null,
    service_version: raw.service_version ?? status.service_version ?? null,
    capabilities,
    slots,
    health_error: raw.health_error ?? status.health_error ?? null,
  }
})

const localGpuDisabled = computed(() => localGpu.value.available === false)
const cloudGpuDisabled = computed(() => cloudGpu.value.installed === false)

const cloudSlotSummary = computed(() => {
  const slots = cloudGpu.value.slots
  if (!Array.isArray(slots) || !slots.length) return ''
  return slots
    .map((item) => (typeof item === 'string' ? item : item?.gpu || item?.id || ''))
    .filter(Boolean)
    .join(' / ')
})

const cloudCapabilityText = computed(() => {
  const caps = cloudGpu.value.capabilities
  if (!Array.isArray(caps) || !caps.length) return ''
  const normalized = caps.map((cap) => String(cap || '').toLowerCase())
  const hasAlgorithmA = normalized.includes('algorithm_a')
  const hasCustomPlanes = normalized.includes('custom_planes')
  if (hasAlgorithmA && hasCustomPlanes) return 'A/B/C 就绪'
  if (hasCustomPlanes) return 'A/B 就绪'
  if (hasAlgorithmA) return 'C 就绪'
  return `能力：${caps.join(' / ')}`
})

function formatVram(mb) {
  if (!mb) return ''
  if (mb >= 1024) {
    const gb = mb / 1024
    return `${Number.isInteger(gb) ? gb : gb.toFixed(1)} GB`
  }
  return `${mb} MB`
}

const localOcpText = computed(() => {
  const workers = localOcp.value.workers
  return workers ? `本地多进程 OCP · ${workers} 进程` : '本地多进程 OCP'
})

const localGpuText = computed(() => {
  const gpu = localGpu.value
  if (gpu.available === false) {
    const prefix = gpu.gpu_name ? `${gpu.gpu_name} · ` : ''
    return `${prefix}不可用${gpu.reason ? `：${gpu.reason}` : ''}`
  }
  const parts = []
  if (gpu.gpu_name) parts.push(gpu.gpu_name)
  const vram = formatVram(gpu.vram_mb)
  if (vram) parts.push(vram)
  if (gpu.available === true) {
    parts.push('就绪')
    return parts.join(' · ')
  }
  if (!parts.length) return '未检测到本地 GPU（点击刷新检测）'
  parts.push('未检测')
  return parts.join(' · ')
})

const cloudStatusText = computed(() => {
  const cloud = cloudGpu.value
  if (!cloud.installed) {
    return `未安装云端 GPU 插件${cloud.health_error ? `：${cloud.health_error}` : ''}`
  }
  if (cloud.reachable === true) {
    const parts = ['在线']
    if (cloud.service_version) parts.push(`v${cloud.service_version}`)
    if (cloudCapabilityText.value) parts.push(cloudCapabilityText.value)
    return parts.join(' · ')
  }
  if (cloud.reachable === false) {
    return `服务离线${cloud.health_error ? `：${cloud.health_error}` : ''}`
  }
  if (probing.value) return '检测中…'
  return '未检测（点击刷新检测）'
})

const tagType = computed(() => {
  if (selected.value === 'local_gpu') {
    if (localGpu.value.available === true) return 'success'
    if (localGpu.value.available === false) return 'warning'
    return 'info'
  }
  if (selected.value === 'cloud_gpu') {
    if (!cloudGpu.value.installed) return 'danger'
    if (cloudGpu.value.reachable === true) return 'success'
    if (cloudGpu.value.reachable === false) return 'warning'
    return 'info'
  }
  return localOcp.value.available === false ? 'danger' : 'success'
})

const statusText = computed(() => {
  if (probing.value) return '检测中…'
  if (selected.value === 'local_gpu') {
    if (localGpu.value.available === true) return '就绪'
    if (localGpu.value.available === false) return '不可用'
    return '未检测'
  }
  if (selected.value === 'cloud_gpu') {
    if (!cloudGpu.value.installed) return '未安装插件'
    if (cloudGpu.value.reachable === true) return '在线'
    if (cloudGpu.value.reachable === false) return '离线'
    return '未检测'
  }
  return localOcp.value.available === false ? '不可用' : '就绪'
})

function backendLabel(backend) {
  return BACKEND_LABELS[backend] || backend || ''
}

function applyStatus(gpu) {
  if (!gpu || typeof gpu !== 'object') return
  Object.assign(status, gpu)
  if (!status.active_backend) status.active_backend = 'local_ocp'
  selected.value = status.active_backend
  emit('change', { ...status })
}

let lastRefreshAt = 0
let refreshInFlight = null

async function refresh(probe = true, force = false) {
  const now = Date.now()
  if (!force && refreshInFlight) return refreshInFlight
  if (!force && now - lastRefreshAt < 800 && status.active_backend) return
  probing.value = true
  loadError.value = ''
  refreshInFlight = (async () => {
    try {
      const res = await api.get(`${API_PREFIX}/gpu-status`, {
        params: { probe: probe ? '1' : '0' },
        timeout: 8000,
      })
      if (res.data?.success && res.data.gpu) {
        applyStatus(res.data.gpu)
        lastRefreshAt = Date.now()
      } else if (res.data?.message) {
        loadError.value = res.data.message
      }
    } catch (e) {
      loadError.value = e?.response?.data?.message || e?.message || '状态获取失败'
    } finally {
      probing.value = false
      refreshInFlight = null
    }
  })()
  return refreshInFlight
}

async function onModeChange(next) {
  if (switching.value) return
  if (!next || next === status.active_backend) return
  const prev = status.active_backend || 'local_ocp'
  switching.value = true
  try {
    const res = await api.post(
      `${API_PREFIX}/gpu-mode`,
      { backend: next, probe: true },
      { timeout: 8000 },
    )
    if (!res.data?.success) {
      throw new Error(res.data?.message || '切换计算后端失败')
    }
    const gpu = res.data.gpu && typeof res.data.gpu === 'object' ? res.data.gpu : {}
    applyStatus({
      ...gpu,
      active_backend: gpu.active_backend || res.data.active_backend || next,
    })
    ElMessage.success(res.data.message || `已切换为${backendLabel(next)}`)
  } catch (e) {
    selected.value = prev
    ElMessage.error(e?.response?.data?.message || e?.message || '切换计算后端失败')
  } finally {
    switching.value = false
  }
}

onMounted(() => refresh(true, true))
onActivated(() => refresh(false, false))

defineExpose({ refresh, status })
</script>

<style scoped>
.gpu-plugin-bar {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 14px;
  margin-bottom: 12px;
  border-radius: 6px;
  background: #f5f9ff;
  border: 1px solid #d9ecff;
}
.gpu-plugin-bar.is-compact {
  padding: 8px 12px;
  margin-bottom: 10px;
}
.gpu-plugin-bar.is-collapsible {
  margin-bottom: 0;
  gap: 8px;
}
.gpu-summary-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  cursor: pointer;
  user-select: none;
}
.gpu-summary-left {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex-wrap: wrap;
}
.gpu-summary-backend {
  font-size: 12px;
  color: #303133;
  font-weight: 500;
}
.gpu-toggle-btn {
  flex-shrink: 0;
  padding: 2px 4px;
  height: auto;
}
.gpu-main {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.gpu-label {
  font-size: 13px;
  font-weight: 600;
  color: #303133;
}
.gpu-mode-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 2px 10px;
}
.gpu-mode-group :deep(.el-radio) {
  margin-right: 0;
  height: 24px;
}
.gpu-refresh {
  margin-left: auto;
}
.gpu-meta {
  font-size: 12px;
  color: #606266;
  line-height: 1.5;
  word-break: break-all;
}
.gpu-desc-row {
  display: flex;
  align-items: baseline;
  gap: 6px;
  color: #606266;
}
.gpu-desc-row.is-active {
  color: #303133;
}
.gpu-desc-row.is-warn {
  color: #e6a23c;
}
.gpu-desc-name {
  flex-shrink: 0;
  min-width: 96px;
  color: #909399;
}
.gpu-desc-row.is-active .gpu-desc-name {
  color: #409eff;
  font-weight: 600;
}
.gpu-desc-row.is-warn .gpu-desc-name {
  color: #e6a23c;
}
.gpu-desc-text {
  flex: 1;
}
.cloud-detail {
  padding-left: 102px;
  color: #909399;
}
.gpu-desc {
  color: #606266;
}
.gpu-url {
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
}
.gpu-slots {
  color: #606266;
}
.gpu-err {
  color: #e6a23c;
}
.gpu-tip {
  color: #909399;
}
</style>
