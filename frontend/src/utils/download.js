/** 触发浏览器保存已获取的二进制响应（需调用方用带鉴权的 api/axios 请求）。 */
export function saveBlob(data, filename) {
  const blob = data instanceof Blob ? data : new Blob([data])
  const url = window.URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.setAttribute('download', filename)
  document.body.appendChild(link)
  link.click()
  link.remove()
  window.URL.revokeObjectURL(url)
}

/** 将表格行数据导出为 CSV（带 UTF-8 BOM，Excel 可直接打开）。 */
export function saveCsv(filename, rows) {
  if (!rows?.length) return
  const headers = Object.keys(rows[0])
  const lines = rows.map((row) => headers.map((h) => {
    const val = String(row[h] ?? '')
    return val.includes(',') || val.includes('"') ? `"${val.replace(/"/g, '""')}"` : val
  }))
  const csv = [headers.join(','), ...lines.map((r) => r.join(','))].join('\n')
  saveBlob(new Blob(['\ufeff' + csv], { type: 'text/csv;charset=utf-8;' }), filename)
}

async function readBlobJsonMessage(data) {
  const blob = data instanceof Blob ? data : new Blob([data])
  const text = await blob.text()
  try {
    const json = JSON.parse(text)
    if (json && typeof json === 'object') {
      return json.message || json.detail || null
    }
  } catch {
    /* not JSON */
  }
  return null
}

function contentType(res) {
  const headers = res?.headers || {}
  return String(headers['content-type'] || headers['Content-Type'] || '')
}

function getHeaderIgnoreCase(res, target) {
  const headers = res?.headers || {}
  const lower = target.toLowerCase()
  for (const key of Object.keys(headers)) {
    if (key.toLowerCase() === lower) {
      return headers[key]
    }
  }
  return undefined
}

/** 解析后端通过响应头返回的双套图纸导出状态（X-DWG-*）。 */
export function parseDwgExportMeta(res) {
  const status = getHeaderIgnoreCase(res, 'x-dwg-status')
  if (!status) return null
  const engine = getHeaderIgnoreCase(res, 'x-dwg-engine') || ''
  const version = getHeaderIgnoreCase(res, 'x-dwg-version') || ''
  const dwgCount = Number(getHeaderIgnoreCase(res, 'x-dwg-count') || 0)
  const dxfCount = Number(getHeaderIgnoreCase(res, 'x-dwg-total') || 0)
  const rawWarning = getHeaderIgnoreCase(res, 'x-dwg-warning')
  let warning = ''
  if (rawWarning) {
    try {
      warning = decodeURIComponent(String(rawWarning))
    } catch {
      warning = String(rawWarning)
    }
  }
  return {
    status: String(status),
    engine: String(engine),
    version: String(version),
    dwgCount: Number.isFinite(dwgCount) ? dwgCount : 0,
    dxfCount: Number.isFinite(dxfCount) ? dxfCount : 0,
    warning,
  }
}

/** 统一展示 ZIP 双套图纸导出结果提示。 */
export function notifyZipExportResult(ElMessage, meta) {
  if (meta?.status === 'ok' && meta.dwgCount > 0) {
    ElMessage.success(`导出成功（已包含 ${meta.dxfCount} 份 DXF 与 ${meta.dwgCount} 份 DWG 图纸）`)
    return
  }
  if (meta?.warning) {
    ElMessage.warning({
      message: `DXF 已导出，但 ${meta.warning}`,
      duration: 6000,
    })
    return
  }
  ElMessage.success('导出成功')
}

/** 若响应是 JSON 错误则抛出，否则保存为 zip 并返回 DWG 转换元信息。 */
export async function saveZipResponse(res, filename) {
  const raw = res?.data
  const blob = raw instanceof Blob ? raw : new Blob([raw])
  const ctype = contentType(res)
  const looksJson = ctype.includes('json')
  if (looksJson) {
    const msg = await readBlobJsonMessage(blob)
    throw new Error(msg || '导出失败')
  }
  const head = await blob.slice(0, 1).text()
  if (head === '{' || head === '[') {
    const msg = await readBlobJsonMessage(blob)
    throw new Error(msg || '导出失败')
  }
  saveBlob(blob, filename)
  return parseDwgExportMeta(res)
}

/** axios blob 失败时取出后端 message。 */
export async function exportErrorMessage(error, fallback = '导出失败') {
  const data = error?.response?.data
  if (data instanceof Blob) {
    const msg = await readBlobJsonMessage(data)
    if (msg) return msg
  } else if (data && typeof data === 'object' && data.message) {
    return data.message
  }
  if (error?.message && error.message !== 'Error') return error.message
  return fallback
}
