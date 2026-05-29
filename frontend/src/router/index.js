import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '../stores/auth'

const routes = [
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
        component: () => import('../views/Dashboard.vue')
      },
      // Account
      {
        path: 'account',
        name: 'Account',
        component: () => import('../views/Account.vue')
      },
      // Upload / 上传分析
      {
        path: 'upload/introduction',
        name: 'UploadIntroduction',
        component: () => import('../views/upload/Introduction.vue')
      },
      {
        path: 'upload/model',
        name: 'ModelUpload',
        component: () => import('../views/upload/ModelUpload.vue')
      },
      // Process Planning / 工艺优化
      {
        path: 'pp/introduction',
        name: 'PPIntroduction',
        component: () => import('../views/pp/Introduction.vue')
      },
      {
        path: 'pp/optimization',
        name: 'ProcessOptimization',
        component: () => import('../views/pp/Optimization.vue')
      },
      // Normal
      {
        path: 'normal/introduction',
        name: 'NormalIntroduction',
        component: () => import('../views/normal/Introduction.vue')
      },
      {
        path: 'normal/calculate',
        name: 'NormalCalculate',
        component: () => import('../views/normal/Calculate.vue')
      },
      {
        path: 'normal/search',
        name: 'NormalSearch',
        component: () => import('../views/normal/Search.vue')
      },
      // TP
      {
        path: 'tp/introduction',
        name: 'TPIntroduction',
        component: () => import('../views/tp/Introduction.vue')
      },
      {
        path: 'tp/calculate',
        name: 'TPCalculate',
        component: () => import('../views/tp/Calculate.vue')
      },
      {
        path: 'tp/search',
        name: 'TPSearch',
        component: () => import('../views/tp/Search.vue')
      },
      // Taper
      {
        path: 'taper/introduction',
        name: 'TaperIntroduction',
        component: () => import('../views/taper/Introduction.vue')
      },
      {
        path: 'taper/calculate',
        name: 'TaperCalculate',
        component: () => import('../views/taper/Calculate.vue')
      },
      {
        path: 'taper/search',
        name: 'TaperSearch',
        component: () => import('../views/taper/Search.vue')
      },
      // RFM
      {
        path: 'rfm/introduction',
        name: 'RFMIntroduction',
        component: () => import('../views/rfm/Introduction.vue')
      },
      {
        path: 'rfm/load-data',
        name: 'RFMLoadData',
        component: () => import('../views/rfm/LoadData.vue')
      },
      {
        path: 'rfm/belling',
        name: 'RFMBelling',
        component: () => import('../views/rfm/Belling.vue')
      },
      {
        path: 'rfm/bending',
        name: 'RFMBending',
        component: () => import('../views/rfm/Bending.vue')
      },
      {
        path: 'rfm/flattening',
        name: 'RFMFlattening',
        component: () => import('../views/rfm/Flattening.vue')
      },
      {
        path: 'rfm/shaping',
        name: 'RFMShaping',
        component: () => import('../views/rfm/Shaping.vue')
      },
      {
        path: 'rfm/shaping-debug',
        name: 'RFMShapingDebug',
        component: () => import('../views/rfm/ShapingDebug.vue')
      },
      // Admin
      {
        path: 'admin/users',
        name: 'AdminUsers',
        component: () => import('../views/admin/Users.vue'),
        meta: { requiresAdmin: true }
      },
      {
        path: 'admin/register',
        name: 'AdminRegister',
        component: () => import('../views/admin/Register.vue')
      },
      // Tools
      {
        path: 'tools/rotation',
        name: 'RotationTool',
        component: () => import('../views/tools/Rotation.vue')
      },
      {
        path: 'tools/stl-reader',
        name: 'StlReader',
        component: () => import('../views/tools/StlReader.vue')
      },
    ]
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

// Navigation guards
router.beforeEach((to, from, next) => {
  const authStore = useAuthStore()

  if (to.meta.requiresAuth && !authStore.isLoggedIn) {
    next('/login')
  } else if (to.meta.guest && authStore.isLoggedIn) {
    next('/')
  } else if (to.meta.requiresAdmin && authStore.user?.authority !== 'admin') {
    next('/')
  } else if (to.meta.requiresAuth && authStore.isLoggedIn && !authStore.licenseValid && to.path !== '/account') {
    // Redirect users with invalid license to account page
    next('/account')
  } else {
    next()
  }
})

export default router
