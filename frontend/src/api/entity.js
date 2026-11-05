import api from './index'

/** 一体化流水线 API 封装（后端蓝图 /api/entity） */

export function getStatus() {
  return api.get('/api/entity/status').then((res) => res.data)
}

export function getParts() {
  return api.get('/api/entity/parts').then((res) => res.data)
}

export function getPartProfile(part) {
  return api.get(`/api/entity/parts/${encodeURIComponent(part)}/profile`).then((res) => res.data)
}

export function getPartFlow(part) {
  return api.get('/api/entity/parts/' + encodeURIComponent(part)).then((res) => res.data)
}

/** 补算该件的上游工艺设计（幂等：已登记直接返回；不可行时返回 infeasible + 原因）。 */
export function createDesign(part, payload = {}) {
  return api
    .post(`/api/entity/parts/${encodeURIComponent(part)}/design`, payload)
    .then((res) => res.data)
}

export function getPlan(params = {}) {
  return api.get('/api/entity/plan', { params }).then((res) => res.data)
}

export function runPipeline(payload) {
  return api.post('/api/entity/run', payload).then((res) => res.data)
}

export function stopPipeline() {
  return api.post('/api/entity/stop').then((res) => res.data)
}

export function getJobs(limit = 20) {
  return api.get('/api/entity/jobs', { params: { limit } }).then((res) => res.data)
}

export function getJob(jobId) {
  return api.get(`/api/entity/jobs/${encodeURIComponent(jobId)}`).then((res) => res.data)
}

export function getJobFiles(jobId) {
  return api
    .get(`/api/entity/jobs/${encodeURIComponent(jobId)}/files`)
    .then((res) => res.data)
}

export function downloadUrl(relPath) {
  return `/api/entity/download?path=${encodeURIComponent(relPath)}`
}

/**
 * 下载 out_root 内的 STEP / 报告。
 * 走 axios 以携带 X-Auth-Token，再用 blob 触发浏览器保存。
 */
export async function downloadFile(relPath, name = '') {
  const params = { path: relPath }
  if (name) params.name = name
  const res = await api.get('/api/entity/download', {
    params,
    responseType: 'blob',
  })

  let filename = name || String(relPath || '').split('/').pop() || 'download'
  const disposition = res.headers?.['content-disposition'] || ''
  const match = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(disposition)
  if (match && match[1]) {
    try {
      filename = decodeURIComponent(match[1])
    } catch (e) {
      filename = match[1]
    }
  }

  const blobUrl = window.URL.createObjectURL(new Blob([res.data]))
  const link = document.createElement('a')
  link.href = blobUrl
  link.download = filename
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  window.URL.revokeObjectURL(blobUrl)
  return filename
}

export default {
  getStatus,
  getParts,
  getPartFlow,
  getPlan,
  runPipeline,
  stopPipeline,
  getJobs,
  getJob,
  getJobFiles,
  downloadUrl,
  downloadFile,
}
