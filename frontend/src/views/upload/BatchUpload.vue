<template>
  <div class="page-content batch-upload-page">
    <div class="page-head">
      <div>
        <h2 class="page-title">批量排队测量</h2>
        <p class="page-desc">
          一次选择多个 .stp / .step / .stl 管件，可按件独立勾选 A / B / C 测量算法并配置大径端直管段分离，
          排队测量完成后自动写入管件分析数据库（保留原始 STEP 模型供后续成型使用）。
        </p>
      </div>
    </div>

    <GpuPluginBar scope="pp" compact />

    <!-- 1. 待测管件配置队列 -->
    <el-card shadow="never" class="section-card">
      <template #header>
        <div class="card-head">
          <span>待测量管件配置</span>
          <div class="card-head-actions">
            <el-upload
              multiple
              :auto-upload="false"
              :show-file-list="false"
              accept=".stp,.step,.stl"
              :disabled="submitting"
              :on-change="onPickFile"
            >
              <el-button type="primary" plain size="small" :disabled="submitting">
                添加管件文件（可多选）
              </el-button>
            </el-upload>
            <el-button
              size="small"
              :disabled="!pendingFiles.length || submitting"
              @click="clearPending"
            >
              清空待测列表
            </el-button>
          </div>
        </div>
      </template>

      <!-- 拖拽区 -->
      <el-upload
        drag
        multiple
        :auto-upload="false"
        :show-file-list="false"
        accept=".stp,.step,.stl"
        :disabled="submitting"
        :on-change="onPickFile"
        class="batch-dropzone"
      >
        <div class="drop-inner">
          <span class="drop-title">将多个 .stp / .step / .stl 文件拖拽到此处，或点击选择</span>
          <span class="drop-sub">支持分批追加文件；同一管件可同时勾选多种算法进行对照测量</span>
        </div>
      </el-upload>

      <!-- 批量快捷勾选 -->
      <div v-if="pendingFiles.length" class="bulk-toolbar">
        <div class="bulk-group">
          <span class="bulk-label">一键批量勾选算法：</span>
          <el-button size="small" @click="toggleBulkAlg('A', true)">全选 A (STEP)</el-button>
          <el-button size="small" @click="toggleBulkAlg('B', true)">全选 B</el-button>
          <el-button size="small" @click="toggleBulkAlg('C', true)">全选 C</el-button>
          <el-button size="small" @click="setAllAlgOnlyA">恢复默认（STEP→A / STL→C）</el-button>
        </div>
        <div class="bulk-group">
          <span class="bulk-label">一键直管段分离：</span>
          <el-button size="small" @click="setAllTrimStraight(true)">全部开启</el-button>
          <el-button size="small" @click="setAllTrimStraight(false)">全部关闭</el-button>
          <span class="bulk-label" style="margin-left: 8px">A 算法参考线：</span>
          <el-select
            v-model="bulkProfileRef"
            size="small"
            style="width: 138px"
            @change="applyBulkProfileRef"
          >
            <el-option label="自动较短（默认）" value="shorter" />
            <el-option label="上型线 (+Y)" value="upper" />
            <el-option label="下型线 (-Y)" value="lower" />
          </el-select>
        </div>
      </div>

      <!-- 待测列表 -->
      <el-table
        v-if="pendingFiles.length"
        :data="pendingFiles"
        size="small"
        border
        stripe
        class="pending-table"
      >
        <el-table-column label="文件名" min-width="210">
          <template #default="{ row }">
            <div class="file-cell">
              <span class="mono">{{ row.name }}</span>
              <el-tag size="small" :type="row.isStl ? 'warning' : 'info'" effect="plain">
                {{ row.isStl ? 'STL' : 'STEP' }}
              </el-tag>
              <span class="size-hint">{{ fmtSize(row.size) }}</span>
            </div>
          </template>
        </el-table-column>

        <el-table-column label="测量算法（可多选）" min-width="290">
          <template #default="{ row }">
            <el-checkbox-group v-model="row.algorithms" size="small">
              <el-checkbox value="A" :disabled="row.isStl">A：型线法向</el-checkbox>
              <el-checkbox value="B">B：+X向切片</el-checkbox>
              <el-checkbox value="C">C：中心线法向</el-checkbox>
            </el-checkbox-group>
          </template>
        </el-table-column>

        <el-table-column label="A 算法基准型线" width="155">
          <template #default="{ row }">
            <el-select
              v-if="row.algorithms.includes('A')"
              v-model="row.profileReference"
              size="small"
              style="width: 132px"
            >
              <el-option label="自动较短（默认）" value="shorter" />
              <el-option label="上型线 (+Y)" value="upper" />
              <el-option label="下型线 (-Y)" value="lower" />
            </el-select>
            <span v-else class="muted-text">—</span>
          </template>
        </el-table-column>

        <el-table-column label="大径端直管段分离" width="145" align="center">
          <template #default="{ row }">
            <el-switch v-model="row.trimLargeStraight" size="small" />
          </template>
        </el-table-column>

        <el-table-column label="操作" width="80" align="center">
          <template #default="{ $index }">
            <el-button link type="danger" size="small" :disabled="submitting" @click="removePending($index)">
              移除
            </el-button>
          </template>
        </el-table-column>
      </el-table>

      <div v-if="pendingFiles.length" class="submit-bar">
        <span class="submit-summary">
          已选 <b>{{ pendingFiles.length }}</b> 个管件，将生成 <b>{{ totalPlannedTasks }}</b> 个排队测量任务
        </span>
        <el-button
          type="primary"
          :loading="submitting"
          :disabled="totalPlannedTasks === 0"
          @click="submitBatch"
        >
          {{ submitting ? '提交排队中...' : `开始排队测量（${totalPlannedTasks} 个任务）` }}
        </el-button>
      </div>
    </el-card>

    <!-- 2. 排队进度与入库结果 -->
    <el-card shadow="never" class="section-card">
      <template #header>
        <div class="card-head">
          <div class="queue-title-wrap">
            <span>排队测量队列</span>
            <el-tag size="small" type="info" effect="plain">并发路数：{{ parallelCount }}</el-tag>
            <el-tag v-if="statusCounts.running" size="small" type="warning">测量中 {{ statusCounts.running }}</el-tag>
            <el-tag v-if="statusCounts.queued" size="small" type="info">排队中 {{ statusCounts.queued }}</el-tag>
            <el-tag v-if="statusCounts.done" size="small" type="success">已入库 {{ statusCounts.done }}</el-tag>
            <el-tag v-if="alarmTaskCount" size="small" type="danger" effect="dark" data-testid="batch-alarm-count">
              含报警需复核 {{ alarmTaskCount }}
            </el-tag>
            <el-tag v-if="statusCounts.failed" size="small" type="danger">失败 {{ statusCounts.failed }}</el-tag>
          </div>
          <div class="card-head-actions">
            <label class="auto-refresh-toggle" title="有排队或测量中任务时每 2.5 秒后台静默更新进度">
              <span class="auto-refresh-label">自动刷新</span>
              <el-switch v-model="autoRefresh" size="small" />
            </label>
            <el-button size="small" :loading="refreshing" @click="fetchTasks({ manual: true })">{{ refreshing ? '刷新中...' : '刷新' }}</el-button>
            <el-button
              size="small"
              type="warning"
              plain
              :disabled="!statusCounts.queued"
              @click="cancelAllQueued"
            >
              取消全部排队
            </el-button>
            <el-button
              size="small"
              :disabled="!(statusCounts.done + statusCounts.failed + statusCounts.cancelled)"
              @click="clearFinishedTasks"
            >
              清空已结束记录
            </el-button>
          </div>
        </div>
      </template>

      <el-table v-if="tasks.length" :data="tasks" size="small" border stripe>
        <el-table-column label="文件名" min-width="175">
          <template #default="{ row }">
            <div class="file-cell">
              <span class="mono">{{ row.filename }}</span>
              <el-tag size="small" effect="plain" type="info">
                {{ String(row.file_type || '').toUpperCase() }}
              </el-tag>
            </div>
          </template>
        </el-table-column>

        <el-table-column label="算法" width="95" align="center">
          <template #default="{ row }">
            <el-tag size="small" :type="algTagType(row.algorithm)">
              {{ row.algorithm }} 算法
            </el-tag>
          </template>
        </el-table-column>

        <el-table-column label="状态" width="100" align="center">
          <template #default="{ row }">
            <el-tag size="small" :type="statusTagType(row.status)">
              {{ statusText(row.status) }}
            </el-tag>
          </template>
        </el-table-column>

        <el-table-column label="进度" width="145">
          <template #default="{ row }">
            <el-progress
              :percentage="Number(row.pct || 0)"
              :stroke-width="8"
              :status="row.status === 'failed' ? 'exception' : row.status === 'done' ? 'success' : undefined"
            />
          </template>
        </el-table-column>

        <el-table-column label="测量与入库摘要" min-width="250">
          <template #default="{ row }">
            <span v-if="row.status === 'failed'" class="err-text">
              {{ row.error || row.message || '测量失败' }}
            </span>
            <span v-else-if="row.status === 'done'" class="done-summary">
              {{ row.display_name }} · L {{ Number(row.centerline_length || 0).toFixed(1) }} mm ·
              {{ row.sections_count || 0 }} 截面
              <template v-if="row.recommended_segments"> · 推荐 {{ row.recommended_segments }} 段壁厚</template>
              <span
                v-if="row.alarm_count"
                class="batch-alarm-chip"
                role="alert"
                :data-testid="`batch-alarm-${row.task_id}`"
              >报警 {{ row.alarm_count }} 条 · 需复核</span>
              <template v-if="row.alarm_count">
                <span
                  v-for="(reason, idx) in (row.alarm_reasons || [])"
                  :key="idx"
                  class="batch-alarm-reason"
                >{{ row.alarm_titles?.[idx] ? `【${row.alarm_titles[idx]}】` : '' }}{{ reason }}</span>
              </template>
            </span>
            <span v-else class="muted-text">{{ row.message || '—' }}</span>
          </template>
        </el-table-column>

        <el-table-column label="后续操作" width="225" align="center">
          <template #default="{ row }">
            <template v-if="row.status === 'done' && row.tube_id">
              <el-button
                link
                type="primary"
                size="small"
                @click="goModelUpload(row.tube_id)"
              >
                查看/确认壁厚
              </el-button>
              <el-button
                link
                type="success"
                size="small"
                @click="goOptimization(row.tube_id)"
              >
                去工艺优化
              </el-button>
            </template>
            <el-button
              v-else-if="row.status === 'queued'"
              link
              type="warning"
              size="small"
              @click="cancelOne(row.task_id)"
            >
              取消排队
            </el-button>
            <span v-else class="muted-text">—</span>
          </template>
        </el-table-column>
      </el-table>

      <el-empty v-else description="暂无排队测量任务，请先在上方添加管件并开始测量" :image-size="90" />
    </el-card>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import GpuPluginBar from '@/components/GpuPluginBar.vue'
import { ppApi } from '@/api/pp'

const router = useRouter()

const pendingFiles = ref([])
const bulkProfileRef = ref('shorter')
const submitting = ref(false)
const refreshing = ref(false)
const autoRefresh = ref(true)
const tasks = ref([])
const parallelCount = ref(1)
let pollTimer = null
let inFlight = false
let unmounted = false

const totalPlannedTasks = computed(() =>
  pendingFiles.value.reduce((acc, item) => acc + (item.algorithms?.length || 0), 0),
)

const statusCounts = computed(() => {
  const counts = { queued: 0, running: 0, done: 0, failed: 0, cancelled: 0 }
  for (const t of tasks.value) {
    if (Object.prototype.hasOwnProperty.call(counts, t.status)) {
      counts[t.status] += 1
    }
  }
  return counts
})

const alarmTaskCount = computed(() =>
  tasks.value.filter((t) => t.status === 'done' && Number(t.alarm_count || 0) > 0).length,
)

function fmtSize(bytes) {
  const n = Number(bytes || 0)
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / (1024 * 1024)).toFixed(2)} MB`
}

function onPickFile(uploadFile) {
  const raw = uploadFile?.raw
  if (!raw) return
  const name = raw.name || ''
  const ext = name.split('.').pop()?.toLowerCase() || ''
  if (!['stp', 'step', 'stl'].includes(ext)) {
    ElMessage.warning(`不支持的文件格式：${name}（仅支持 .stp / .step / .stl）`)
    return
  }
  const dup = pendingFiles.value.some((p) => p.name === name && p.size === raw.size)
  if (dup) return
  const isStl = ext === 'stl'
  pendingFiles.value.push({
    key: `${name}_${raw.size}_${Date.now()}_${Math.random()}`,
    raw,
    name,
    size: raw.size,
    isStl,
    algorithms: isStl ? ['C'] : ['A'],
    profileReference: bulkProfileRef.value || 'shorter',
    trimLargeStraight: true,
  })
  if (isStl) {
    ElMessage.info('STL 不支持算法 A（型线法向），已自动切换为算法 C（中心线法向）')
  }
}

function removePending(index) {
  pendingFiles.value.splice(index, 1)
}

function clearPending() {
  pendingFiles.value = []
}

function toggleBulkAlg(alg, checked) {
  for (const item of pendingFiles.value) {
    if (alg === 'A' && item.isStl) continue
    const set = new Set(item.algorithms || [])
    if (checked) set.add(alg)
    else set.delete(alg)
    item.algorithms = ['A', 'B', 'C'].filter((k) => set.has(k))
  }
}

function setAllAlgOnlyA() {
  for (const item of pendingFiles.value) {
    item.algorithms = item.isStl ? ['C'] : ['A']
  }
}

function setAllTrimStraight(enabled) {
  for (const item of pendingFiles.value) {
    item.trimLargeStraight = Boolean(enabled)
  }
}

function applyBulkProfileRef(val) {
  for (const item of pendingFiles.value) {
    item.profileReference = val
  }
}

async function submitBatch() {
  if (!pendingFiles.value.length) return
  const emptyRows = pendingFiles.value.filter((item) => !item.algorithms || !item.algorithms.length)
  if (emptyRows.length) {
    ElMessage.warning(`「${emptyRows[0].name}」未勾选任何测量算法`)
    return
  }

  submitting.value = true
  try {
    const fd = new FormData()
    const specs = []
    pendingFiles.value.forEach((item, idx) => {
      fd.append('files', item.raw, item.name)
      specs.push({
        file_index: idx,
        filename: item.name,
        algorithms: item.algorithms,
        trim_large_straight: item.trimLargeStraight,
        profile_reference: item.profileReference,
      })
    })
    fd.append('specs', JSON.stringify(specs))

    const res = await ppApi.batchMeasureSubmit(fd)
    if (!res.data?.success) {
      ElMessage.error(res.data?.message || '提交批量测量失败')
      return
    }
    ElMessage.success(`已提交 ${res.data.tasks?.length || 0} 个排队测量任务`)
    pendingFiles.value = []
    await fetchTasks({ manual: false })
  } catch (e) {
    ElMessage.error(e.response?.data?.message || e.message || '提交失败')
  } finally {
    submitting.value = false
  }
}

function hasActiveTasks() {
  return tasks.value.some((t) => t.status === 'queued' || t.status === 'running')
}

async function fetchTasks({ manual = false } = {}) {
  if (!manual && inFlight) return
  stopPolling()
  inFlight = true
  if (manual) refreshing.value = true
  try {
    const res = await ppApi.batchMeasureTasks()
    if (res.data?.success) {
      tasks.value = res.data.tasks || []
      if (res.data.parallel) parallelCount.value = res.data.parallel
    }
  } catch {
    // quiet on background poll
  } finally {
    inFlight = false
    if (manual) refreshing.value = false
    if (!unmounted && autoRefresh.value && hasActiveTasks()) {
      scheduleNextPoll()
    }
  }
}

function scheduleNextPoll() {
  stopPolling()
  pollTimer = setTimeout(() => {
    fetchTasks({ manual: false })
  }, 2500)
}

function stopPolling() {
  if (pollTimer) {
    clearTimeout(pollTimer)
    pollTimer = null
  }
}

watch(autoRefresh, (enabled) => {
  if (enabled) fetchTasks({ manual: false })
  else stopPolling()
})

async function cancelOne(taskId) {
  try {
    const res = await ppApi.batchMeasureCancel(taskId)
    if (res.data?.success) {
      ElMessage.success('已取消该排队任务')
      await fetchTasks({ manual: false })
    }
  } catch {
    ElMessage.error('取消失败')
  }
}

async function cancelAllQueued() {
  try {
    const res = await ppApi.batchMeasureCancel('')
    if (res.data?.success) {
      ElMessage.success(`已取消 ${res.data.cancelled || 0} 个排队任务`)
      await fetchTasks({ manual: false })
    }
  } catch {
    ElMessage.error('取消排队失败')
  }
}

async function clearFinishedTasks() {
  try {
    const res = await ppApi.batchMeasureClear()
    if (res.data?.success) {
      ElMessage.success(`已清空 ${res.data.removed || 0} 条已结束记录`)
      await fetchTasks({ manual: false })
    }
  } catch {
    ElMessage.error('清空记录失败')
  }
}

function goModelUpload(tubeId) {
  router.push({ path: '/upload/model', query: { tube_id: String(tubeId) } })
}

function goOptimization(tubeId) {
  router.push({ path: '/pp/optimization', query: { tube_id: String(tubeId) } })
}

function algTagType(alg) {
  if (alg === 'B') return 'success'
  if (alg === 'C') return 'warning'
  return ''
}

function statusTagType(st) {
  if (st === 'done') return 'success'
  if (st === 'running') return 'warning'
  if (st === 'failed') return 'danger'
  return 'info'
}

function statusText(st) {
  switch (st) {
    case 'queued': return '排队中'
    case 'running': return '测量中'
    case 'done': return '已入库'
    case 'failed': return '失败'
    case 'cancelled': return '已取消'
    default: return st || '—'
  }
}

onMounted(() => {
  fetchTasks({ manual: false })
})

onUnmounted(() => {
  unmounted = true
  stopPolling()
})
</script>

<style scoped>
.batch-upload-page {
  padding: 0;
}
.page-head {
  margin-bottom: 12px;
}
.page-title {
  margin: 0 0 6px;
  font-size: 20px;
  font-weight: 600;
  color: #303133;
}
.page-desc {
  margin: 0;
  font-size: 13px;
  color: #606266;
  line-height: 1.5;
}
.section-card {
  margin-bottom: 16px;
}
.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.card-head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.auto-refresh-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-right: 4px;
  cursor: pointer;
}
.auto-refresh-label {
  font-size: 12px;
  color: #606266;
}
.queue-title-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.batch-dropzone :deep(.el-upload-dragger) {
  padding: 18px 16px;
}
.drop-inner {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.drop-title {
  font-size: 14px;
  font-weight: 500;
  color: #303133;
}
.drop-sub {
  font-size: 12px;
  color: #909399;
}
.bulk-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 12px;
  padding: 10px 12px;
  background: #fafafa;
  border: 1px solid #ebeef5;
  border-radius: 6px;
}
.bulk-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.bulk-label {
  font-size: 12px;
  color: #606266;
}
.pending-table {
  margin-top: 12px;
}
.file-cell {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.mono {
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
}
.size-hint {
  font-size: 12px;
  color: #909399;
}
.submit-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid #ebeef5;
}
.submit-summary {
  font-size: 13px;
  color: #606266;
}
.muted-text {
  color: #909399;
  font-size: 12px;
}
.err-text {
  color: #f56c6c;
  font-size: 12px;
}
.done-summary {
  color: #303133;
  font-size: 12px;
}
.batch-alarm-chip {
  display: inline-block;
  margin-left: 6px;
  padding: 1px 7px;
  border-radius: 4px;
  border: 1px solid #d92d20;
  background: #d92d20;
  color: #fff;
  font-size: 11px;
  font-weight: 700;
  line-height: 1.6;
  white-space: nowrap;
}
.batch-alarm-reason {
  display: block;
  margin-top: 4px;
  padding: 4px 6px;
  border-left: 3px solid #d92d20;
  background: #fff4f2;
  color: #912018;
  font-size: 11px;
  line-height: 1.55;
  white-space: normal;
  word-break: break-word;
}
</style>
