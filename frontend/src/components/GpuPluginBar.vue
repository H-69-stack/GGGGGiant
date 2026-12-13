<template>
  <div class="gpu-plugin-bar" :class="{ 'is-compact': compact }">
    <div class="gpu-main">
      <span class="gpu-label">GPU 加速测量</span>
      <el-switch
        v-model="enabled"
        :loading="toggling"
        :disabled="!status.installed"
        inline-prompt
        active-text="开"
        inactive-text="关"
        @change="onToggle"
      />
      <el-tag :type="tagType" size="small" effect="light">
        {{ statusText }}
      </el-tag>
      <el-button
        size="small"
        text
        type="primary"
        :loading="probing"
        :disabled="!status.installed"
        @click="refresh(true)"
      >
        检测连接
      </el-button>
    </div>
    <div class="gpu-meta">
      <span v-if="status.url" class="gpu-url">服务：{{ status.url }}</span>
      <span v-if="slotSummary" class="gpu-slots"> · 卡槽：{{ slotSummary }}</span>
      <span v-if="status.enabled && status.reachable === false && status.health_error" class="gpu-err">
        · {{ status.health_error }}
      </span>
      <span class="gpu-tip">
        · 仅对 STP 生效；服务不可达或开启直线段预测量时自动回退本地 OCP，免重启即时生效
      </span>
    </div>
  </div>
</template>

<script setup>
import { computed, onActivated, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '@/api/index'

const props = defineProps({
  /** 'pp' 走 /api/pp/gpu-*，'entity' 走 /api/entity/gpu-*（按角色权限匹配） */
  scope: { type: String, default: 'pp' },
  compact: { type: Boolean, default: false },
})

const emit = defineEmits(['change'])

const enabled = ref(true)
const probing = ref(false)
const toggling = ref(false)
const status = reactive({
  installed: true,
  enabled: true,
  source: 'default',
  url: '',
  has_token: false,
  fallback: true,
  version: '',
  reachable: null,
  service_version: null,
  slots: [],
  health_error: null,
})

const prefix = computed(() => (props.scope === 'entity' ? '/api/entity' : '/api/pp'))

const slotSummary = computed(() => {
  if (!Array.isArray(status.slots) || !status.slots.length) return ''
  return status.slots
    .map((item) => (typeof item === 'string' ? item : item?.gpu || item?.id || ''))
    .filter(Boolean)
    .join(' / ')
})

const tagType = computed(() => {
  if (!status.installed) return 'danger'
  if (!status.enabled) return 'info'
  if (status.reachable === true) return 'success'
  if (status.reachable === false) return 'warning'
  return 'info'
})

const statusText = computed(() => {
  if (!status.installed) return '未安装插件'
  if (!status.enabled) return '已关闭（本地 OCP）'
  if (probing.value) return '检测连接中…'
  if (status.reachable === true) {
    return status.service_version ? `在线 · v${status.service_version}` : '在线'
  }
  if (status.reachable === false) {
    return status.fallback ? '服务离线（自动回退 OCP）' : '服务离线'
  }
  return '已开启'
})

function applyStatus(gpu) {
  if (!gpu || typeof gpu !== 'object') return
  Object.assign(status, gpu)
  enabled.value = Boolean(gpu.enabled)
  emit('change', { ...status })
}

async function refresh(probe = true) {
  probing.value = true
  try {
    const res = await api.get(`${prefix.value}/gpu-status`, {
      params: { probe: probe ? '1' : '0' },
      timeout: 6000,
    })
    if (res.data?.success && res.data.gpu) {
      applyStatus(res.data.gpu)
    }
  } catch (e) {
    status.reachable = false
    status.health_error = e?.response?.data?.message || e?.message || '状态获取失败'
  } finally {
    probing.value = false
  }
}

async function onToggle(val) {
  const next = Boolean(val)
  toggling.value = true
  try {
    const res = await api.post(`${prefix.value}/gpu-toggle`, { enabled: next, probe: next }, { timeout: 8000 })
    if (!res.data?.success) {
      throw new Error(res.data?.message || '切换失败')
    }
    applyStatus(res.data.gpu)
    ElMessage.success(res.data.message || (next ? '已开启 GPU 加速' : '已关闭 GPU 加速'))
  } catch (e) {
    enabled.value = !next
    ElMessage.error(e?.response?.data?.message || e?.message || '切换 GPU 加速开关失败')
  } finally {
    toggling.value = false
  }
}

onMounted(() => refresh(true))
onActivated(() => refresh(false))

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
.gpu-main {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.gpu-label {
  font-size: 13px;
  font-weight: 600;
  color: #303133;
}
.gpu-meta {
  font-size: 12px;
  color: #606266;
  line-height: 1.5;
  word-break: break-all;
}
.gpu-url {
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
}
.gpu-err {
  color: #e6a23c;
}
.gpu-tip {
  color: #909399;
}
</style>
