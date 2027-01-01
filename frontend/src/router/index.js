import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import { userCanAccessRoute } from '../utils/workrole'
import axios from 'axios'

const routes = [
  {
    path: '/activate',
    name: 'Activate',
    component: () => import('../views/Activate.vue'),
  },
  {
    path: '/login',
    name: 'Login',
    component: () => import('../views/Login.vue'),
    meta: { guest: true }
  },
  {
    path: '/signup',
    name: 'Signup',
    component: () => import('../views/Signup.vue'),
    meta: { guest: true }
  },
  {
    path: '/',
    component: () => import('../components/layout/AppLayout.vue'),
    meta: { requiresAuth: true },
    children: [
      {
        path: '',
        name: 'Dashboard',
        component: () => import('../views/Dashboard.vue'),
        meta: { title: '工作台' }
      },
      // Account
      {
        path: 'account',
        name: 'Account',
        component: () => import('../views/Account.vue'),
        meta: { title: '个人信息' }
      },
      // Upload / 上传分析
      {
        path: 'upload/introduction',
        name: 'UploadIntroduction',
        component: () => import('../views/upload/Introduction.vue'),
        meta: { group: '上传分析', groupPath: '/upload/model', title: '模块介绍' }
      },
      {
        path: 'upload/model',
        name: 'ModelUpload',
        component: () => import('../views/upload/ModelUpload.vue'),
        meta: { group: '上传分析', groupPath: '/upload/model', title: '模型文件上传' }
      },
      {
        path: 'upload/batch',
        name: 'BatchUpload',
        component: () => import('../views/upload/BatchUpload.vue'),
        meta: { group: '上传分析', groupPath: '/upload/model', title: '批量排队测量' }
      },
      // Process Planning / 工艺优化
      {
        path: 'pp/introduction',
        name: 'PPIntroduction',
        component: () => import('../views/pp/Introduction.vue'),
        meta: { group: '工艺优化', groupPath: '/pp/optimization', title: '模块介绍' }
      },
      {
        path: 'pp/optimization',
        name: 'ProcessOptimization',
        component: () => import('../views/pp/Optimization.vue'),
        meta: { group: '工艺优化', groupPath: '/pp/optimization', title: '工艺参数优化' }
      },
      {
        path: 'pp/designs',
        name: 'PPDesignDatabase',
        component: () => import('../views/pp/DesignDatabase.vue'),
        meta: { group: '工艺优化', groupPath: '/pp/optimization', title: '工艺设计数据库' }
      },
      // Normal
      {
        path: 'normal/introduction',
        name: 'NormalIntroduction',
        component: () => import('../views/normal/Introduction.vue'),
        meta: { group: '普通抽', groupPath: '/normal/calculate', title: '模块介绍' }
      },
      {
        path: 'normal/calculate',
        name: 'NormalCalculate',
        component: () => import('../views/normal/Calculate.vue'),
        meta: { group: '普通抽', groupPath: '/normal/calculate', title: '普通抽计算' }
      },
      {
        path: 'normal/search',
        name: 'NormalSearch',
        component: () => import('../views/normal/Search.vue'),
        meta: { group: '普通抽', groupPath: '/normal/calculate', title: '查找数据' }
      },
      // TP
      {
        path: 'tp/introduction',
        name: 'TPIntroduction',
        component: () => import('../views/tp/Introduction.vue'),
        meta: { group: 'TP抽', groupPath: '/tp/calculate', title: '模块介绍' }
      },
      {
        path: 'tp/calculate',
        name: 'TPCalculate',
        component: () => import('../views/tp/Calculate.vue'),
        meta: { group: 'TP抽', groupPath: '/tp/calculate', title: 'TP抽计算' }
      },
      {
        path: 'tp/search',
        name: 'TPSearch',
        component: () => import('../views/tp/Search.vue'),
        meta: { group: 'TP抽', groupPath: '/tp/calculate', title: '查找数据' }
      },
      // Taper
      {
        path: 'taper/introduction',
        name: 'TaperIntroduction',
        component: () => import('../views/taper/Introduction.vue'),
        meta: { group: 'Taper', groupPath: '/taper/calculate', title: '模块介绍' }
      },
      {
        path: 'taper/calculate',
        name: 'TaperCalculate',
        component: () => import('../views/taper/Calculate.vue'),
        meta: { group: 'Taper', groupPath: '/taper/calculate', title: 'Taper计算' }
      },
      {
        path: 'taper/search',
        name: 'TaperSearch',
        component: () => import('../views/taper/Search.vue'),
        meta: { group: 'Taper', groupPath: '/taper/calculate', title: '查找数据' }
      },
      // RFM
      {
        path: 'rfm/introduction',
        name: 'RFMIntroduction',
        component: () => import('../views/rfm/Introduction.vue'),
        meta: { group: '硬模成型', groupPath: '/rfm/load-data', title: '模块介绍' }
      },
      {
        path: 'rfm/load-data',
        name: 'RFMLoadData',
        component: () => import('../views/rfm/LoadData.vue'),
        meta: { group: '硬模成型', groupPath: '/rfm/load-data', title: '加载数据' }
      },
      {
        path: 'rfm/belling',
        name: 'RFMBelling',
        component: () => import('../views/rfm/Belling.vue'),
        meta: { group: '硬模成型', groupPath: '/rfm/load-data', title: '扩口' }
      },
      {
        path: 'rfm/bending',
        name: 'RFMBending',
        component: () => import('../views/rfm/Bending.vue'),
        meta: { group: '硬模成型', groupPath: '/rfm/load-data', title: '压弯' }
      },
      {
        path: 'rfm/flattening',
        name: 'RFMFlattening',
        component: () => import('../views/rfm/Flattening.vue'),
        meta: { group: '硬模成型', groupPath: '/rfm/load-data', title: '压扁' }
      },
      {
        path: 'rfm/shaping',
        name: 'RFMShaping',
        component: () => import('../views/rfm/Shaping.vue'),
        meta: { group: '硬模成型', groupPath: '/rfm/load-data', title: '成型' }
      },
      // Admin
      {
        path: 'admin/users',
        name: 'AdminUsers',
        component: () => import('../views/admin/Users.vue'),
        meta: { group: '管理', groupPath: '/admin/users', title: '用户管理', requiresAdmin: true }
      },
      {
        path: 'admin/register',
        name: 'AdminRegister',
        component: () => import('../views/admin/Register.vue'),
        meta: { group: '管理', groupPath: '/admin/users', title: '注册用户', requiresAdmin: true }
      },
      {
        path: 'admin/deployment',
        name: 'AdminDeployment',
        component: () => import('../views/admin/Deployment.vue'),
        meta: { group: '管理', groupPath: '/admin/users', title: '部署设置', requiresAdmin: true }
      },
    ]
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

const LICENSE_CHECK_TTL_MS = 60 * 1000
let lastLicenseCheckAt = 0

export function invalidateLicenseCache() {
  lastLicenseCheckAt = 0
}

if (typeof window !== 'undefined') {
  window.addEventListener('gtapp:license-invalid', () => {
    lastLicenseCheckAt = 0
  })
}

// Navigation guards
router.beforeEach(async (to, from, next) => {
  const authStore = useAuthStore()

  let licenseValid = authStore.licenseValid
  const mustCheckLicense = (
    to.path === '/activate' ||
    from.path === '/activate' ||
    to.path === '/login' ||
    !authStore.licenseValid ||
    (Date.now() - lastLicenseCheckAt > LICENSE_CHECK_TTL_MS)
  )
  if (mustCheckLicense) {
    try {
      const res = await axios.get('/api/auth/license-status')
      const lic = res.data.license || {}
      licenseValid = !!lic.valid
      authStore.setLicenseState(
        licenseValid,
        licenseValid ? { start: lic.issued_at, end: lic.expires_at } : lic.reason,
      )
      lastLicenseCheckAt = Date.now()
    } catch (e) {
      licenseValid = authStore.licenseValid
    }
  }

  if (!licenseValid && to.path !== '/activate') {
    next('/activate')
    return
  }
  if (licenseValid && to.path === '/activate') {
    next('/login')
    return
  }

  if (to.meta.requiresAuth && !authStore.isLoggedIn) {
    next('/login')
    return
  }
  if (to.meta.guest && authStore.isLoggedIn) {
    next('/')
    return
  }
  if (to.meta.requiresAdmin && authStore.user?.authority !== 'admin') {
    next('/')
    return
  }

  if (to.meta.requiresAuth && authStore.isLoggedIn && !userCanAccessRoute(authStore.user, to.path)) {
    next('/')
    return
  }

  next()
})

export default router
