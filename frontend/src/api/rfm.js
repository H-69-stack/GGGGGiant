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

  /** Generate 3D model */
  generate(sessionId) {
    return api.post('/api/rfm/generate', { session_id: sessionId }, { timeout: 300000 })
  },

  /**
   * Generate inner mold (shaping only).
   * 内径模型对长管件做 1mm 切片 + 192 角点重采样 + 多重平滑 + Taubin，
   * 大网格上仍可能跑 1~2 分钟，单独把 timeout 放宽到 5 分钟，避免在
   * 默认 120s 上误判为失败。STEP 已改为下载时再算。
   */
  generateInner(sessionId) {
    return api.post('/api/rfm/generate-inner', { session_id: sessionId }, { timeout: 300000 })
  },

  /** Generate belling cavity model (belling only) */
  generateCavity(sessionId) {
    return api.post('/api/rfm/generate-cavity', { session_id: sessionId }, { timeout: 300000 })
  },

  /** Save to database */
  save(sessionId) {
    return api.post('/api/rfm/save', { session_id: sessionId })
  },

  /** Download generated model as STEP */
  download(sessionId) {
    return api.get(`/api/rfm/download/${sessionId}`, { responseType: 'blob' })
  },

  /** Download inner mold as STEP (shaping only) */
  downloadInner(sessionId) {
    return api.get(`/api/rfm/download-inner/${sessionId}`, { responseType: 'blob' })
  },

  /** Download belling cavity as STEP */
  downloadCavity(sessionId) {
    return api.get(`/api/rfm/download-cavity/${sessionId}`, { responseType: 'blob' })
  },

  /** @deprecated use download() — kept for any legacy callers */
  downloadUrl(sessionId) {
    return `/api/rfm/download/${sessionId}`
  },

  /** Download inner mold as STEP (shaping only) */
  downloadInnerUrl(sessionId) {
    return `/api/rfm/download-inner/${sessionId}`
  },

  /** Download belling cavity as STEP */
  downloadCavityUrl(sessionId) {
    return `/api/rfm/download-cavity/${sessionId}`
  },

  /** Preview generated STL (for iframe / quick view) */
  previewUrl(sessionId, cacheKey = '') {
    const suffix = cacheKey ? `?v=${encodeURIComponent(cacheKey)}` : ''
    return `/api/rfm/preview/${sessionId}${suffix}`
  },

  /** Preview inner mold STL (shaping) */
  previewInnerUrl(sessionId, cacheKey = '') {
    const suffix = cacheKey ? `?v=${encodeURIComponent(cacheKey)}` : ''
    return `/api/rfm/preview-inner/${sessionId}${suffix}`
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
