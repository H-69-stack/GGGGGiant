import api from './index'

export const rfmApi = {
  /** Initialize from a pp_design.db record (loads design params + tube geometry) */
  initFromDesign(designId, operation) {
    return api.post('/api/rfm/init-from-design', { design_id: designId, operation })
  },

  /** Initialize from an active in-memory PP session (e.g. after upload) */
  initFromPP(ppSessionId, operation) {
    return api.post('/api/rfm/init-from-pp', { pp_session_id: ppSessionId, operation })
  },

  /** Set operation config */
  process(sessionId, config) {
    return api.post('/api/rfm/process', { session_id: sessionId, config })
  },

  /** 预计算压扁/先压扁的压弯默认长轴、默认 K、扩口陡增区提示与等效圆报警 */
  flatteningDefaults(designId, perimeterOffsetMm, sessionId = '', excludeLargeEndStraight = false, flatteningLength = null) {
    const body = {}
    if (sessionId) body.session_id = sessionId
    else if (designId !== undefined && designId !== null && designId !== '') body.design_id = designId
    if (perimeterOffsetMm !== undefined && perimeterOffsetMm !== null && perimeterOffsetMm !== '') {
      body.perimeter_offset_mm = Number(perimeterOffsetMm)
    }
    if (excludeLargeEndStraight !== undefined && excludeLargeEndStraight !== null) {
      body.exclude_large_end_straight = Boolean(excludeLargeEndStraight)
    }
    if (flatteningLength !== undefined && flatteningLength !== null && flatteningLength !== '' && Number(flatteningLength) > 0) {
      body.flattening_length = Number(flatteningLength)
    }
    return api.post('/api/rfm/flattening-defaults', body)
  },

  /** Generate 3D model */
  generate(sessionId, extra = {}) {
    return api.post('/api/rfm/generate', { session_id: sessionId, ...extra }, { timeout: 300000 })
  },

  /** Query shaping pre-generation / persistent cache status */
  shapingCacheStatus(params = {}) {
    return api.get('/api/rfm/shaping/cache-status', { params })
  },

  /** Upload STEP directly for shaping outer envelope */
  uploadShapingStep(file, sessionId = '') {
    const formData = new FormData()
    formData.append('file', file)
    if (sessionId) formData.append('session_id', sessionId)
    return api.post('/api/rfm/shaping/upload-step', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 120000,
    })
  },

  /** Fetch Three.js preview payload for shaping outer envelope */
  shapingPreview(sessionId) {
    return api.get(`/api/rfm/shaping-preview/${encodeURIComponent(sessionId)}`)
  },

  /** Fetch Three.js preview payload for shaping mandrel */
  shapingMandrelPreview(sessionId) {
    return api.get(`/api/rfm/shaping-mandrel-preview/${encodeURIComponent(sessionId)}`)
  },

  /** Generate belling cavity model (belling only) */
  generateCavity(sessionId, extra = {}) {
    return api.post('/api/rfm/generate-cavity', { session_id: sessionId, ...extra }, { timeout: 300000 })
  },

  generateMandrel(sessionId, extra = {}) {
    return api.post('/api/rfm/generate-mandrel', { session_id: sessionId, ...extra }, { timeout: 300000 })
  },

  /** 成型 121：准备 v1 测量缓存（缺失时后台测量；已有缓存直接复用） */
  prepareV1(sessionId, force = false) {
    return api.post('/api/rfm/v1/prepare', { session_id: sessionId, force })
  },

  v1Status(taskId) {
    return api.get(`/api/rfm/v1/status/${taskId}`)
  },

  v1Cancel(taskId) {
    return api.post(`/api/rfm/v1/cancel/${taskId}`)
  },

  /** 成型 c1：准备 c1 测量缓存（缺失时后台测量；已有缓存直接复用） */
  prepareC1(sessionId, force = false) {
    return api.post('/api/rfm/c1/prepare', { session_id: sessionId, force })
  },

  c1Status(taskId) {
    return api.get(`/api/rfm/c1/status/${taskId}`)
  },

  c1Cancel(taskId) {
    return api.post(`/api/rfm/c1/cancel/${taskId}`)
  },

  downloadMandrel(sessionId) {
    return api.get(`/api/rfm/download-mandrel/${sessionId}`, { responseType: 'blob' })
  },

  previewMandrelUrl(sessionId, cacheKey = '') {
    return `/api/rfm/preview-mandrel/${sessionId}${cacheKey ? `?v=${encodeURIComponent(cacheKey)}` : ''}`
  },

  /** Save to database */
  save(sessionId) {
    return api.post('/api/rfm/save', { session_id: sessionId })
  },

  /** Download generated model as STEP */
  download(sessionId) {
    return api.get(`/api/rfm/download/${sessionId}`, { responseType: 'blob' })
  },

  /** Download belling cavity as STEP */
  downloadCavity(sessionId) {
    return api.get(`/api/rfm/download-cavity/${sessionId}`, { responseType: 'blob' })
  },

  /** Preview generated STL (for iframe / quick view) */
  previewUrl(sessionId, cacheKey = '') {
    const suffix = cacheKey ? `?v=${encodeURIComponent(cacheKey)}` : ''
    return `/api/rfm/preview/${sessionId}${suffix}`
  },

  /** Preview belling cavity STL */
  previewCavityUrl(sessionId, cacheKey = '') {
    const suffix = cacheKey ? `?v=${encodeURIComponent(cacheKey)}` : ''
    return `/api/rfm/preview-cavity/${sessionId}${suffix}`
  },

  /** Legacy: list tubes from tube_analysis.db */
  listDbTubes() {
    return api.get('/api/rfm/db-tubes')
  },

  /** Legacy: load tube from tube_analysis.db */
  loadDbTube(tubeId, operation) {
    return api.post('/api/rfm/db-tubes/load', { tube_id: tubeId, operation })
  },
}
