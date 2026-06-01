import axios from 'axios'

const api = axios.create({
  baseURL: '',
  timeout: 120000,
  headers: {
    'Content-Type': 'application/json',
  },
})

function attachRequestAuth(instance) {
  instance.interceptors.request.use((config) => {
    const token = localStorage.getItem('authToken')
    if (token) {
      config.headers = config.headers || {}
      config.headers['X-Auth-Token'] = token
    }
    return config
  })
}

function attachResponseHandler(instance) {
  instance.interceptors.response.use(
    (response) => response,
    (error) => {
      const requestUrl = error.config?.url || ''
      const isLoginRequest = requestUrl.includes('/api/auth/login')
      const isOnLoginPage = window.location.pathname === '/login'

      if (error.response?.status === 401 && !isLoginRequest && !isOnLoginPage) {
        localStorage.removeItem('user')
        localStorage.removeItem('authToken')
        localStorage.removeItem('licenseValid')
        localStorage.removeItem('licenseInfo')
        window.location.href = '/login'
      }
      return Promise.reject(error)
    }
  )
}

attachRequestAuth(api)
attachRequestAuth(axios)
attachResponseHandler(api)
attachResponseHandler(axios)

export default api
