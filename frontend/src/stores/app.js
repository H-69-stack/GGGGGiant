import { defineStore } from 'pinia'

export const useAppStore = defineStore('app', {
  state: () => ({
    sidebarCollapsed: false,
    loading: false,
    uploadConfigSignal: 0,
  }),

  actions: {
    toggleSidebar() {
      this.sidebarCollapsed = !this.sidebarCollapsed
    },
    setLoading(val) {
      this.loading = val
    },
    requestUploadConfigPanel() {
      this.uploadConfigSignal += 1
    },
  },
})
