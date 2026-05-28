<template>
  <div class="page-content">
    <div class="page-card">
      <h2 class="page-title">工作台 <span class="version-tag">v2026-5-26</span></h2>
      <el-alert
        v-if="authStore.licenseValid && authStore.licenseInfo"
        type="success"
        :closable="false"
        style="margin-bottom: 20px"
      >
        许可有效期：{{ authStore.licenseInfo.start }} 至 {{ authStore.licenseInfo.end }}
      </el-alert>
      <el-alert
        v-else
        type="error"
        :closable="false"
        style="margin-bottom: 20px"
      >
        许可证无效或已过期，请联系管理员
      </el-alert>
    </div>

    <!-- Quick navigation cards -->
    <el-row :gutter="20">
      <el-col :span="8" v-if="canAccess('工艺规划')">
        <div class="nav-card" @click="$router.push('/pp/planning')">
          <el-icon size="36" color="#1890ff"><DataAnalysis /></el-icon>
          <h3>总体工艺规划</h3>
          <p>STL分析与工艺参数优化</p>
        </div>
      </el-col>
      <el-col :span="8" v-if="canAccess('模具设计')">
        <div class="nav-card" @click="$router.push('/normal/calculate')">
          <el-icon size="36" color="#1890ff"><SetUp /></el-icon>
          <h3>普通抽</h3>
          <p>普通抽管模具参数计算</p>
        </div>
      </el-col>
      <el-col :span="8" v-if="canAccess('模具设计')">
        <div class="nav-card" @click="$router.push('/tp/calculate')">
          <el-icon size="36" color="#1890ff"><Operation /></el-icon>
          <h3>TP抽</h3>
          <p>TP抽管模具参数计算</p>
        </div>
      </el-col>
    </el-row>

    <el-row :gutter="20" style="margin-top: 20px">
      <el-col :span="8" v-if="canAccess('模具设计')">
        <div class="nav-card" @click="$router.push('/taper/calculate')">
          <el-icon size="36" color="#1890ff"><Aim /></el-icon>
          <h3>Taper</h3>
          <p>Taper模具参数计算</p>
        </div>
      </el-col>
      <el-col :span="8" v-if="canAccess('硬膜成型')">
        <div class="nav-card" @click="$router.push('/rfm/belling')">
          <el-icon size="36" color="#1890ff"><MagicStick /></el-icon>
          <h3>硬膜成型</h3>
          <p>扩口/压弯/压扁/成型</p>
        </div>
      </el-col>
      <el-col :span="8" v-if="authStore.isAdmin">
        <div class="nav-card" @click="$router.push('/admin/users')">
          <el-icon size="36" color="#1890ff"><UserFilled /></el-icon>
          <h3>用户管理</h3>
          <p>管理系统用户</p>
        </div>
      </el-col>
    </el-row>
  </div>
</template>

<script setup>
import { useAuthStore } from '../stores/auth'

const authStore = useAuthStore()

function canAccess(role) {
  if (authStore.isAdmin) return true
  return authStore.workrole === 'ALL' || authStore.workrole === role
}
</script>

<style scoped>
.page-content {
  padding: 20px;
}
.nav-card {
  background: #fff;
  border-radius: 8px;
  padding: 28px 24px;
  text-align: center;
  cursor: pointer;
  border: 1px solid var(--border-color);
  transition: all 0.3s;
  box-shadow: var(--shadow-sm);
}
.nav-card:hover {
  transform: translateY(-4px);
  box-shadow: var(--shadow-md);
  border-color: var(--primary-color);
}
.nav-card h3 {
  margin: 12px 0 6px;
  font-size: 16px;
  color: var(--text-primary);
}
.nav-card p {
  color: var(--text-light);
  font-size: 13px;
}
.version-tag {
  font-size: 12px;
  color: var(--text-light);
  font-weight: normal;
  margin-left: 8px;
}
</style>
