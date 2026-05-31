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
    return api.post('/api/rfm/generate', { session_id: sessionId })
  },

  /** Generate inner mold (shaping only) */
  generateInner(sessionId) {
    return api.post('/api/rfm/generate-inner', { session_id: sessionId })
  },

  /** Save to database */
  save(sessionId) {
    return api.post('/api/rfm/save', { session_id: sessionId })
  },

  /** Download generated model as STEP */
  downloadUrl(sessionId) {
    return `/api/rfm/download/${sessionId}`
  },

  /** Download inner mold as STEP (shaping only) */
  downloadInnerUrl(sessionId) {
    return `/api/rfm/download-inner/${sessionId}`
  },

  /** Preview generated STL (for iframe / quick view) */
  previewUrl(sessionId) {
    return `/api/rfm/preview/${sessionId}`
  },

  /** Preview inner mold STL (shaping) */
  previewInnerUrl(sessionId) {
    return `/api/rfm/preview-inner/${sessionId}`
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
