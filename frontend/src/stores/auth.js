import { defineStore } from 'pinia'
import api from '../api'

export const useAuthStore = defineStore('auth', {
  state: () => ({
    user: JSON.parse(localStorage.getItem('user') || 'null'),
    licenseValid: JSON.parse(localStorage.getItem('licenseValid') || 'false'),
    licenseInfo: JSON.parse(localStorage.getItem('licenseInfo') || 'null'),
  }),

  getters: {
    isLoggedIn: (state) => !!state.user,
    userName: (state) => state.user?.name || '',
    workrole: (state) => state.user?.workrole || '',
    isAdmin: (state) => state.user?.authority === 'admin',
  },

  actions: {
    async login(id, password) {
      const res = await api.post('/api/auth/login', { id, password })
      if (res.data.success) {
        this.user = res.data.user
        this.licenseValid = res.data.license_valid
        this.licenseInfo = res.data.license_info
        localStorage.setItem('user', JSON.stringify(this.user))
        localStorage.setItem('licenseValid', JSON.stringify(this.licenseValid))
        localStorage.setItem('licenseInfo', JSON.stringify(this.licenseInfo))
        return { success: true }
      }
      return { success: false, message: res.data.message }
    },

    logout() {
      this.user = null
      this.licenseValid = false
      this.licenseInfo = null
      localStorage.removeItem('user')
      localStorage.removeItem('licenseValid')
      localStorage.removeItem('licenseInfo')
    },

    async register(data) {
      const res = await api.post('/api/auth/register', data)
      return res.data
    },

    setUser(userData) {
      this.user = userData
      localStorage.setItem('user', JSON.stringify(userData))
    },
  },
})
