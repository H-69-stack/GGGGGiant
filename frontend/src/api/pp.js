import api from './index'

export const ppApi = {
  upload(formData) {
    return api.post('/api/pp/upload', formData, { headers: { 'Content-Type': 'multipart/form-data' } })
  },
  uploadStatus(id) {
    return api.get(`/api/pp/upload-status?id=${encodeURIComponent(id)}`)
  },
  clearSession(id) {
    return api.post('/api/pp/clear-session', { session_id: id })
  },
  sessionInfo(id) {
    return api.get(`/api/pp/session-info?id=${encodeURIComponent(id)}`)
  },
  thicknessData(id) {
    return api.get(`/api/pp/thickness-data/${encodeURIComponent(id)}`)
  },
  sectionAt(id, pos) {
    return api.post('/api/pp/section-at', { session_id: id, position_mm: pos })
  },
  regeneratePerimeter(id, step) {
    return api.post('/api/pp/regenerate-perimeter', { session_id: id, sample_interval_mm: step })
  },
  formline(id, opts = {}) {
    return api.post('/api/pp/formline', { session_id: id, ...opts })
  },
  engineerBending(id, decision) {
    return api.post('/api/pp/engineer-bending', { session_id: id, decision })
  },
  viz3d(id) {
    return api.get(`/api/pp/viz/3d?id=${encodeURIComponent(id)}`)
  },
  applyToOptimization(id) {
    return api.post('/api/pp/apply-to-optimization', { session_id: id })
  },
  clearMeshCache() {
    return api.post('/api/pp/clear-mesh-cache')
  },
  // DB
  listTubes(search = '') {
    return api.get(`/api/pp/tubes?search=${encodeURIComponent(search)}`)
  },
  loadTube(id) {
    return api.post('/api/pp/tubes/load', { tube_id: id })
  },
  deleteTubes(ids) {
    return api.post('/api/pp/tubes/delete', { ids })
  },
  saveTube(id, displayName = '', manualSegments = null) {
    return api.post('/api/pp/tubes/save', {
      session_id: id,
      display_name: displayName,
      manual_segments: manualSegments,
    })
  },
  renameTube(id, name) {
    return api.post('/api/pp/tubes/rename', { tube_id: id, name })
  },
  // TAB2: Manual Input
  thicknessSegments(sessionId) {
    return api.get(`/api/pp/thickness-segments?id=${encodeURIComponent(sessionId)}`)
  },
  saveManualParams(sessionId, params) {
    return api.post('/api/pp/save-manual-params', { session_id: sessionId, ...params })
  },
  uploadManualFile(formData) {
    return api.post('/api/pp/upload-manual-file', formData, { headers: { 'Content-Type': 'multipart/form-data' } })
  },
  applyToTab3(sessionId) {
    return api.post('/api/pp/apply-to-tab3', { session_id: sessionId })
  },
  // TAB3: Optimization
  optimize(data) {
    return api.post('/api/pp/optimize', data)
  },
  optimizeMethods() {
    return api.get('/api/pp/optimize-methods')
  },
  optimizeRecalc(data) {
    return api.post('/api/pp/optimize-recalc', data)
  },
  optimizeStatus(taskId) {
    return api.get(`/api/pp/optimize-status?task_id=${encodeURIComponent(taskId)}`)
  },
  optimizeResult(taskId) {
    return api.get(`/api/pp/optimize-result?task_id=${encodeURIComponent(taskId)}`)
  },
  optimizeRecommend(sessionId) {
    return api.get(`/api/pp/optimize/recommend?session_id=${encodeURIComponent(sessionId)}`)
  },
  // 工艺设计数据库
  designParamMeta() {
    return api.get('/api/pp/design/param-meta')
  },
  designFeatureFlagsGet() {
    return api.get('/api/pp/design/feature-flags')
  },
  designFeatureFlagsSet(payload) {
    return api.post('/api/pp/design/feature-flags', payload)
  },
  designPreview(payload) {
    return api.post('/api/pp/design/preview', payload)
  },
  saveDesign(payload) {
    return api.post('/api/pp/design/save', payload)
  },
  listDesigns() {
    return api.get('/api/pp/design/list')
  },
  getDesign(id) {
    return api.get(`/api/pp/design/${encodeURIComponent(id)}`)
  },
  renameDesign(id, name) {
    return api.post('/api/pp/design/rename', { design_id: id, name })
  },
  deleteDesigns(ids) {
    return api.post('/api/pp/design/delete', { ids })
  },
}

export default ppApi
