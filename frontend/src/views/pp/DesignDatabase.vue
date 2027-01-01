<template>
  <div class="page-content design-db-page">
    <div class="page-head">
      <div class="page-head-left">
        <div class="title-row">
          <h2 class="page-title">工艺设计数据库</h2>
          <el-tag size="small" type="info" effect="plain">共 {{ designs.length }} 条</el-tag>
          <el-tag v-if="isFiltered" size="small" type="primary" effect="plain">当前筛选 {{ filteredDesigns.length }} 条</el-tag>
          <el-tag v-if="selectedIds.length" size="small" type="warning">已选 {{ selectedIds.length }} 条</el-tag>
        </div>
        <p class="page-desc">
          管理在「工艺参数优化」中保存的最终工艺设计记录，支持按条件筛选、批量或单条导出（Excel / CSV）及删除记录。
        </p>
      </div>
      <div class="page-head-actions">
        <el-button size="small" :loading="loading" @click="loadDesigns">刷新</el-button>
      </div>
    </div>

    <el-card shadow="never" class="toolbar-card">
      <div class="toolbar">
        <div class="filter-group">
          <el-input
            v-model="keyword"
            placeholder="搜索设计名称 / 车种号 / 管件号 / 来源模型"
            clearable
            class="search-input"
          />
          <el-select v-model="methodFilter" placeholder="抽管方式" clearable style="width: 170px">
            <el-option label="全部抽管方式" value="" />
            <el-option v-for="m in methodOptions" :key="m" :label="m" :value="m" />
          </el-select>
          <el-select v-model="sortKey" style="width: 140px">
            <el-option label="最新优先" value="created_desc" />
            <el-option label="最早优先" value="created_asc" />
            <el-option label="名称 A→Z" value="name_asc" />
            <el-option label="适应度 ↓" value="fitness_desc" />
          </el-select>
        </div>

        <div class="action-group">
          <el-button
            type="primary"
            plain
            size="small"
            :loading="exportingKey === 'batch-xlsx'"
            :disabled="!targetExportIds.length || !!exportingKey"
            @click="handleExportSummary('xlsx')"
          >
            {{ selectedIds.length ? `导出勾选 Excel (${selectedIds.length})` : '导出当前全部 Excel' }}
          </el-button>
          <el-button
            type="success"
            plain
            size="small"
            :loading="exportingKey === 'batch-csv'"
            :disabled="!targetExportIds.length || !!exportingKey"
            @click="handleExportSummary('csv')"
          >
            {{ selectedIds.length ? `导出勾选 CSV (${selectedIds.length})` : '导出当前全部 CSV' }}
          </el-button>
          <el-button
            type="danger"
            plain
            size="small"
            :loading="deleting"
            :disabled="!selectedIds.length || deleting"
            @click="handleBatchDelete"
          >
            {{ selectedIds.length ? `批量删除 (${selectedIds.length})` : '批量删除' }}
          </el-button>
        </div>
      </div>

      <el-table
        ref="tableRef"
        v-loading="loading"
        :data="filteredDesigns"
        row-key="id"
        border
        stripe
        size="small"
        class="design-table"
        @selection-change="onSelectionChange"
      >
        <el-table-column type="selection" width="46" align="center" />
        <el-table-column prop="id" label="ID" width="66" align="center" />
        <el-table-column prop="display_name" label="设计名称" min-width="150" show-overflow-tooltip />
        <el-table-column prop="vehicle_spec" label="车种号" min-width="110" show-overflow-tooltip>
          <template #default="{ row }">{{ row.vehicle_spec || '—' }}</template>
        </el-table-column>
        <el-table-column prop="tube_number" label="管件号" min-width="110" show-overflow-tooltip>
          <template #default="{ row }">{{ row.tube_number || '—' }}</template>
        </el-table-column>
        <el-table-column prop="pp_method" label="抽管方式" min-width="135" align="center">
          <template #default="{ row }">
            <el-tag v-if="row.pp_method" size="small" effect="plain">{{ row.pp_method }}</el-tag>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>
        <el-table-column label="核心工艺参数" min-width="245">
          <template #default="{ row }">
            <span class="params-preview">{{ formatParamsPreview(row.params_summary) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="适应度" width="100" align="right">
          <template #default="{ row }">
            <span class="mono">{{ formatFitness(row.fitness) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="保存时间" width="160" align="center">
          <template #default="{ row }">
            <span class="mono muted">{{ formatTime(row.created_at) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="145" align="center" fixed="right">
          <template #default="{ row }">
            <el-button
              link
              type="primary"
              size="small"
              :loading="exportingKey === `row-${row.id}`"
              :disabled="!!exportingKey"
              @click="handleExportDetail(row)"
            >
              导出 Excel
            </el-button>
            <el-button
              link
              type="danger"
              size="small"
              :disabled="deleting"
              @click="handleDeleteOne(row)"
            >
              删除
            </el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty
            :description="designs.length ? '当前筛选条件下无匹配记录' : '工艺设计数据库暂无记录，请先在「工艺参数优化」页保存设计'"
            :image-size="88"
          />
        </template>
      </el-table>
    </el-card>
  </div>
</template>

<script setup>
import { computed, onActivated, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ppApi } from '@/api/pp'
import { exportErrorMessage, saveBlob } from '@/utils/download'

const designs = ref([])
const loading = ref(false)
const deleting = ref(false)
const exportingKey = ref('')
const keyword = ref('')
const methodFilter = ref('')
const sortKey = ref('created_desc')
const selectedRows = ref([])
const tableRef = ref(null)

const selectedIds = computed(() => selectedRows.value.map((r) => r.id))

const methodOptions = computed(() => {
  const set = new Set()
  for (const row of designs.value) {
    if (row.pp_method) set.add(row.pp_method)
  }
  return Array.from(set).sort((a, b) => a.localeCompare(b))
})

const isFiltered = computed(() =>
  Boolean(keyword.value.trim() || methodFilter.value),
)

const filteredDesigns = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  const method = methodFilter.value
  const list = designs.value.filter((row) => {
    if (method && row.pp_method !== method) return false
    if (!kw) return true
    const haystack = [
      row.display_name,
      row.vehicle_spec,
      row.tube_number,
      row.source_file_name,
      row.pp_method,
    ].map((v) => String(v || '').toLowerCase()).join(' ')
    return haystack.includes(kw)
  })
  const sorted = [...list]
  switch (sortKey.value) {
    case 'created_asc':
      sorted.sort((a, b) => String(a.created_at || '').localeCompare(String(b.created_at || '')))
      break
    case 'name_asc':
      sorted.sort((a, b) => String(a.display_name || '').localeCompare(String(b.display_name || '')))
      break
    case 'fitness_desc':
      sorted.sort((a, b) => Number(b.fitness || 0) - Number(a.fitness || 0))
      break
    default:
      sorted.sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')))
  }
  return sorted
})

const targetExportIds = computed(() =>
  selectedIds.value.length ? selectedIds.value : filteredDesigns.value.map((r) => r.id),
)

function onSelectionChange(rows) {
  selectedRows.value = rows || []
}

function formatTime(value) {
  if (!value) return '—'
  return String(value).replace('T', ' ').slice(0, 19)
}

function formatFitness(value) {
  const n = Number(value)
  return Number.isFinite(n) ? n.toFixed(4) : '—'
}

function formatParamsPreview(summary) {
  if (!summary || typeof summary !== 'object') return '—'
  const parts = []
  for (const key of ['D0', 'T0', 'L0', 'LL']) {
    const val = summary[key]
    if (val !== undefined && val !== null && val !== '') {
      parts.push(`${key}=${val}`)
    }
  }
  return parts.length ? parts.join(' · ') : '—'
}

function safeFilePart(name, fallback = 'design') {
  const cleaned = String(name || '').trim().replace(/[\\/:*?"<>|\r\n]+/g, '_').replace(/^[ ._]+|[ ._]+$/g, '')
  return cleaned || fallback
}

function timestampTag() {
  const d = new Date()
  const pad = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}_${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`
}

async function loadDesigns() {
  loading.value = true
  try {
    const res = await ppApi.listDesigns()
    if (res.data?.success) {
      designs.value = res.data.designs || []
      selectedRows.value = []
      tableRef.value?.clearSelection?.()
    } else {
      ElMessage.error(res.data?.message || '读取工艺设计数据库失败')
    }
  } catch (e) {
    ElMessage.error(e.response?.data?.message || e.message || '读取工艺设计数据库失败')
  } finally {
    loading.value = false
  }
}

async function handleExportSummary(format) {
  const ids = targetExportIds.value
  if (!ids.length) {
    ElMessage.warning('当前没有可导出的工艺设计记录')
    return
  }
  exportingKey.value = `batch-${format}`
  try {
    const res = await ppApi.exportDesigns({ ids, format, mode: 'summary' })
    const ext = format === 'csv' ? 'csv' : 'xlsx'
    saveBlob(res.data, `工艺设计数据库导出_${timestampTag()}.${ext}`)
    ElMessage.success(`已导出 ${ids.length} 条工艺设计记录（.${ext}）`)
  } catch (e) {
    ElMessage.error(await exportErrorMessage(e, '导出失败'))
  } finally {
    exportingKey.value = ''
  }
}

async function handleExportDetail(row) {
  if (!row?.id) return
  exportingKey.value = `row-${row.id}`
  try {
    const res = await ppApi.exportDesigns({ ids: [row.id], format: 'xlsx', mode: 'detail' })
    const stem = safeFilePart(row.display_name || `ID_${row.id}`, `ID_${row.id}`)
    saveBlob(res.data, `工艺设计_${stem}.xlsx`)
    ElMessage.success(`已导出「${row.display_name || row.id}」明细 Excel`)
  } catch (e) {
    ElMessage.error(await exportErrorMessage(e, '导出失败'))
  } finally {
    exportingKey.value = ''
  }
}

async function handleDeleteOne(row) {
  if (!row?.id) return
  try {
    await ElMessageBox.confirm(
      `确定删除工艺设计「${row.display_name || row.id}」？此操作不可撤销。`,
      '删除确认',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  deleting.value = true
  try {
    const res = await ppApi.deleteDesigns([row.id])
    if (res.data?.success) {
      ElMessage.success('已删除该工艺设计')
      await loadDesigns()
    } else {
      ElMessage.error(res.data?.message || '删除失败')
    }
  } catch (e) {
    ElMessage.error(e.response?.data?.message || e.message || '删除失败')
  } finally {
    deleting.value = false
  }
}

async function handleBatchDelete() {
  const ids = [...selectedIds.value]
  if (!ids.length) return
  const preview = selectedRows.value
    .slice(0, 5)
    .map((r) => r.display_name || `ID ${r.id}`)
    .join('、')
  const suffix = ids.length > 5 ? ` 等 ${ids.length} 条记录` : `（共 ${ids.length} 条）`
  try {
    await ElMessageBox.confirm(
      `确定批量删除选中的工艺设计：${preview}${suffix}？此操作不可撤销。`,
      '批量删除确认',
      { confirmButtonText: '确认删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  deleting.value = true
  try {
    const res = await ppApi.deleteDesigns(ids)
    if (res.data?.success) {
      ElMessage.success(`已删除 ${res.data.deleted ?? ids.length} 条工艺设计`)
      await loadDesigns()
    } else {
      ElMessage.error(res.data?.message || '批量删除失败')
    }
  } catch (e) {
    ElMessage.error(e.response?.data?.message || e.message || '批量删除失败')
  } finally {
    deleting.value = false
  }
}

onMounted(() => {
  loadDesigns()
})

onActivated(() => {
  loadDesigns()
})
</script>

<style scoped>
.design-db-page {
  padding: 0;
}
.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}
.title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.page-title {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  color: #303133;
}
.page-desc {
  margin: 6px 0 0;
  font-size: 13px;
  color: #606266;
  line-height: 1.5;
}
.toolbar-card {
  margin-bottom: 16px;
}
.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 14px;
}
.filter-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.search-input {
  width: 280px;
}
.action-group {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.design-table {
  width: 100%;
}
.params-preview {
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 12px;
  color: #303133;
}
.mono {
  font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  font-size: 12px;
}
.muted {
  color: #909399;
}
</style>
