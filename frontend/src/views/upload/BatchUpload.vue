<template>
  <div class="page-content batch-upload-page">
    <div class="page-head">
      <div>
        <h2 class="page-title">批量排队测量</h2>
        <p class="page-desc">
          一次选择多个 .stp / .step / .stl 管件，可按件独立勾选 A / B / C 测量算法并配置大径端直管段分离，
          排队测量完成后保存为「待确认测量记录」（不会进入工艺优化库），需点击「查看/确认壁厚」完成壁厚与形线确认并保存后才进入工艺优化库。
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

      <!-- 重名冲突横幅 -->
      <el-alert
        v-if="pendingConflictState.conflicts.length"
        type="warning"
        :closable="false"
        show-icon
        class="conflict-alert"
      >
        <template #title>
          <div class="conflict-alert-inner">
            <span>
              检测到 <b>{{ pendingConflictState.conflicts.length }}</b> 个待测任务存在重名冲突（数据库已存在、测量队列中或待测列表重复），不会开始测量。
            </span>
            <el-button size="small" type="warning" plain @click="removeAllConflicts">
              一键清除冲突项
            </el-button>
          </div>
        </template>
      </el-alert>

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
              <el-tag v-if="rowAllConflict(row)" size="small" type="danger">
                重名冲突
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
            <div v-if="rowConflicts(row).length" class="row-conflict-list">
              <span
                v-for="item in rowConflicts(row)"
                :key="item.alg"
                class="row-conflict-chip"
                :title="`目标入库名：${item.displayName}`"
              >
                {{ item.alg }}算法：{{ item.label }}
              </span>
            </div>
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
          已选 <b>{{ pendingFiles.length }}</b> 个管件，共 <b>{{ totalPlannedTasks }}</b> 个任务
          <template v-if="pendingConflictState.conflicts.length">
            （其中 <b class="conflict-num">{{ pendingConflictState.conflicts.length }}</b> 个重名冲突，可正常测量 <b>{{ pendingConflictState.validTaskCount }}</b> 个）
          </template>
          <template v-else>
            ，将生成 <b>{{ totalPlannedTasks }}</b> 个排队测量任务
          </template>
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
            <el-tag v-if="statusCounts.done" size="small" type="primary">待确认 {{ statusCounts.done }}</el-tag>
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

        <el-table-column label="测量结果摘要" min-width="250">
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

        <el-table-column label="后续操作" width="140" align="center">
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
import { computed, onActivated, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import GpuPluginBar from '@/components/GpuPluginBar.vue'
import { ppApi } from '@/api/pp'

const router = useRouter()

const pendingFiles = ref([])
const existingTubeNames = ref(new Set())
const bulkProfileRef = ref('shorter')
const submitting = ref(false)
const refreshing = ref(false)
const autoRefresh = ref(true)
const tasks = ref([])
const parallelCount = ref(1)
let pollTimer = null
let inFlight = false
let unmounted = false
let lastDoneCount = 0

function expectedBatchDisplayName(filename, alg) {
  const raw = String(filename || '').trim()
  const dotIdx = raw.lastIndexOf('.')
  const stem = (dotIdx > 0 ? raw.slice(0, dotIdx) : raw) || raw
  return `${stem} [${String(alg || '').trim().toUpperCase()}算法]`
}

const totalPlannedTasks = computed(() =>
  pendingFiles.value.reduce((acc, item) => acc + (item.algorithms?.length || 0), 0),
)

const activeQueueDisplayNames = computed(() => {
  const set = new Set()
  for (const t of tasks.value) {
    if (t.status === 'queued' || t.status === 'running') {
      set.add(expectedBatchDisplayName(t.filename, t.algorithm))
    }
  }
  return set
})

const pendingConflictState = computed(() => {
  const byRowKey = {}
  const conflicts = []
  const seenInBatch = new Set()
  let validTaskCount = 0

  for (const row of pendingFiles.value) {
    const rowItems = []
    const algMap = {}
    for (const alg of row.algorithms || []) {
      const displayName = expectedBatchDisplayName(row.name, alg)
      let reason = ''
      let label = ''
      if (existingTubeNames.value.has(displayName)) {
        reason = 'db'
        label = '数据库已存在'
      } else if (activeQueueDisplayNames.value.has(displayName)) {
        reason = 'queue'
        label = '测量队列中'
      } else if (seenInBatch.has(displayName)) {
        reason = 'batch'
        label = '待测列表重复'
      }
      if (reason) {
        const entry = { rowKey: row.key, filename: row.name, alg, displayName, reason, label }
        rowItems.push(entry)
        algMap[alg] = entry
        conflicts.push(entry)
      } else {
        seenInBatch.add(displayName)
        validTaskCount += 1
      }
    }
    byRowKey[row.key] = { items: rowItems, algMap }
  }

  return { byRowKey, conflicts, validTaskCount }
})

function rowConflicts(row) {
  return pendingConflictState.value.byRowKey[row?.key]?.items || []
}

function rowAllConflict(row) {
  const algs = row?.algorithms || []
  if (!algs.length) return false
  return rowConflicts(row).length >= algs.length
}

function removeAllConflicts() {
  const next = []
  let removed = 0
  for (const row of pendingFiles.value) {
    const conflictMap = pendingConflictState.value.byRowKey[row.key]?.algMap || {}
    const keptAlgs = (row.algorithms || []).filter((alg) => {
      if (conflictMap[alg]) {
        removed += 1
        return false
      }
      return true
    })
    if (keptAlgs.length) {
      row.algorithms = keptAlgs
      next.push(row)
    }
  }
  pendingFiles.value = next
  if (removed > 0) {
    ElMessage.success(`已清除 ${removed} 个重名冲突项`)
  }
}

async function fetchExistingTubeNames() {
  try {
    const res = await ppApi.listTubes('')
    if (res.data?.success && Array.isArray(res.data.tubes)) {
      const nextSet = new Set()
      for (const t of res.data.tubes) {
        const norm = String(t.显示名称 || t.文件名 || '').trim()
        if (norm) nextSet.add(norm)
      }
      existingTubeNames.value = nextSet
    }
  } catch {
    // 预检拉取失败时不阻塞页面；后端提交与启动前仍会强制校验
  }
}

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

function formatConflictLines(conflicts, maxShow = 6) {
  const lines = conflicts.slice(0, maxShow).map((c) => `• ${c.displayName}（${c.label}）`)
  if (conflicts.length > maxShow) {
    lines.push(`• 其余 ${conflicts.length - maxShow} 项未逐一列出`)
  }
  return lines.join('\n')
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
    // 提交前先刷新一次最新数据库记录与队列状态，防止页面停留过久导致预检陈旧
    await Promise.all([fetchExistingTubeNames(), fetchTasks({ manual: false })])
    const { byRowKey, conflicts, validTaskCount } = pendingConflictState.value

    if (conflicts.length > 0 && validTaskCount === 0) {
      await ElMessageBox.alert(
        `以下 ${conflicts.length} 个任务均存在重名冲突，已阻止开始测量：\n${formatConflictLines(conflicts, 8)}\n\n请先删除数据库旧记录、等待当前队列完成或更换算法后再测。`,
        '无法开始测量（全部重名）',
        { confirmButtonText: '知道了', type: 'warning', customStyle: { whiteSpace: 'pre-line' } },
      )
      return
    }

    let skipConflicts = false
    if (conflicts.length > 0) {
      try {
        await ElMessageBox.confirm(
          `检测到以下 ${conflicts.length} 个任务存在重名冲突：\n${formatConflictLines(conflicts, 6)}\n\n是否跳过冲突项，仅测量其余 ${validTaskCount} 个正常任务？（冲突项将保留在待测列表中）`,
          '发现重名冲突',
          {
            confirmButtonText: `跳过冲突项，仅测其余 ${validTaskCount} 个`,
            cancelButtonText: '取消',
            type: 'warning',
            customStyle: { whiteSpace: 'pre-line' },
          },
        )
        skipConflicts = true
      } catch {
        return
      }
    }

    const fd = new FormData()
    const specs = []
    const submittedByRow = {}
    let fileIdx = 0
    for (const item of pendingFiles.value) {
      const conflictMap = byRowKey[item.key]?.algMap || {}
      const sendAlgs = skipConflicts
        ? (item.algorithms || []).filter((alg) => !conflictMap[alg])
        : [...(item.algorithms || [])]
      if (!sendAlgs.length) continue
      fd.append('files', item.raw, item.name)
      specs.push({
        file_index: fileIdx,
        filename: item.name,
        algorithms: sendAlgs,
        trim_large_straight: item.trimLargeStraight,
        profile_reference: item.profileReference,
      })
      submittedByRow[item.key] = new Set(sendAlgs)
      fileIdx += 1
    }
    fd.append('specs', JSON.stringify(specs))

    const res = await ppApi.batchMeasureSubmit(fd)
    if (!res.data?.success) {
      ElMessage.error(res.data?.message || '提交批量测量失败')
      return
    }

    const queuedCount = Number(res.data.queued_count ?? res.data.tasks?.length ?? 0)
    const rejectedCount = Number(res.data.rejected_count || 0)

    if (skipConflicts) {
      const remaining = []
      for (const item of pendingFiles.value) {
        const sentSet = submittedByRow[item.key]
        if (!sentSet) {
          remaining.push(item)
          continue
        }
        const leftAlgs = (item.algorithms || []).filter((alg) => !sentSet.has(alg))
        if (leftAlgs.length) {
          item.algorithms = leftAlgs
          remaining.push(item)
        }
      }
      pendingFiles.value = remaining
      if (rejectedCount > 0) {
        ElMessage.warning(`已提交 ${queuedCount} 个任务；已跳过 ${conflicts.length} 个本地冲突项，另有 ${rejectedCount} 项被后端拦截`)
      } else {
        ElMessage.success(`已提交 ${queuedCount} 个正常任务，已跳过 ${conflicts.length} 个重名冲突项（仍保留在待测列表）`)
      }
    } else {
      pendingFiles.value = []
      if (rejectedCount > 0) {
        ElMessage.warning(`已提交 ${queuedCount} 个排队测量任务，另有 ${rejectedCount} 项被拦截（请查看队列状态）`)
      } else {
        ElMessage.success(`已提交 ${queuedCount} 个排队测量任务`)
      }
    }
    await fetchTasks({ manual: false })
  } catch (e) {
    if (e?.response?.status === 409) {
      ElMessage.warning(e.response?.data?.message || '存在重名冲突，已阻止开始测量')
      await Promise.all([fetchExistingTubeNames(), fetchTasks({ manual: false })])
    } else {
      ElMessage.error(e.response?.data?.message || e.message || '提交失败')
    }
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
      const nextTasks = res.data.tasks || []
      tasks.value = nextTasks
      if (res.data.parallel) parallelCount.value = res.data.parallel
      const nextDone = nextTasks.filter((t) => t.status === 'done').length
      if (manual || nextDone !== lastDoneCount) {
        lastDoneCount = nextDone
        fetchExistingTubeNames()
      }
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

function algTagType(alg) {
  if (alg === 'B') return 'success'
  if (alg === 'C') return 'warning'
  return ''
}

function statusTagType(st) {
  if (st === 'done') return 'primary'
  if (st === 'running') return 'warning'
  if (st === 'failed') return 'danger'
  return 'info'
}

function statusText(st) {
  switch (st) {
    case 'queued': return '排队中'
    case 'running': return '测量中'
    case 'done': return '待确认'
    case 'failed': return '失败'
    case 'cancelled': return '已取消'
    default: return st || '—'
  }
}

onMounted(() => {
  fetchExistingTubeNames()
  fetchTasks({ manual: false })
})

onActivated(() => {
  fetchExistingTubeNames()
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
.conflict-alert {
  margin-top: 12px;
}
.conflict-alert-inner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.row-conflict-list {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 4px;
}
.row-conflict-chip {
  display: inline-block;
  padding: 0 6px;
  border-radius: 3px;
  border: 1px solid #f5c2c7;
  background: #fff2f0;
  color: #cf1322;
  font-size: 11px;
  line-height: 1.6;
}
.conflict-num {
  color: #cf1322;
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
