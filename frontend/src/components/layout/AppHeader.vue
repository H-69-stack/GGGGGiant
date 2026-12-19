<template>
  <header class="app-header">
    <div class="header-left">
      <el-button
        :icon="appStore.sidebarCollapsed ? 'Expand' : 'Fold'"
        text
        @click="appStore.toggleSidebar"
      />
      <el-breadcrumb separator="/">
        <el-breadcrumb-item :to="{ path: '/' }">首页</el-breadcrumb-item>
        <el-breadcrumb-item
          v-if="$route.meta.group"
          :to="$route.meta.groupPath && $route.meta.groupPath !== $route.path ? { path: $route.meta.groupPath } : undefined"
        >
          {{ $route.meta.group }}
        </el-breadcrumb-item>
        <el-breadcrumb-item v-if="$route.meta.title && $route.path !== '/'">
          {{ $route.meta.title }}
        </el-breadcrumb-item>
      </el-breadcrumb>
    </div>
    <div class="header-right">
      <el-tooltip
        v-if="rfmStore.hasSession"
        content="当前已加载硬模成型工艺设计，点击前往切换"
        placement="bottom"
      >
        <button type="button" class="design-pill" @click="router.push('/rfm/load-data')">
          <span class="design-pill-dot"></span>
          <span class="design-pill-name">当前设计：{{ rfmStore.displayName }}</span>
          <span v-if="rfmStore.centerlineLength > 0" class="design-pill-len">
            （{{ rfmStore.centerlineLength.toFixed(1) }} mm）
          </span>
        </button>
      </el-tooltip>
      <el-tag v-if="authStore.licenseValid" type="success" size="small">
        许可有效
      </el-tag>
      <el-tag v-else type="danger" size="small">
        许可无效
      </el-tag>
      <el-dropdown @command="handleCommand">
        <span class="user-info">
          <el-icon><UserFilled /></el-icon>
          {{ authStore.userName }}
        </span>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item disabled>
              角色: {{ authStore.workrole }}
            </el-dropdown-item>
            <el-dropdown-item divided command="logout">
              退出登录
            </el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </div>
  </header>
</template>

<script setup>
import { useRouter } from 'vue-router'
import { useAppStore } from '../../stores/app'
import { useAuthStore } from '../../stores/auth'
import { useRfmStore } from '../../stores/rfm'

const router = useRouter()
const appStore = useAppStore()
const authStore = useAuthStore()
const rfmStore = useRfmStore()

function handleCommand(command) {
  if (command === 'logout') {
    authStore.logout()
    router.push('/login')
  }
}
</script>

<style scoped>
.app-header {
  height: 64px;
  background: #fff;
  border-bottom: 1px solid var(--border-color);
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 24px;
  box-shadow: var(--shadow-sm);
}
.header-left {
  display: flex;
  align-items: center;
  gap: 12px;
}
.header-right {
  display: flex;
  align-items: center;
  gap: 12px;
}
.design-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 14px;
  border: 1px solid #b3e0ff;
  background: #f0f8ff;
  color: #096dd9;
  font-size: 12px;
  cursor: pointer;
  transition: background-color 0.2s, border-color 0.2s;
}
.design-pill:hover {
  background: #e6f7ff;
  border-color: #69b1ff;
}
.design-pill-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: #52c41a;
  flex-shrink: 0;
}
.design-pill-name {
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.design-pill-len {
  color: #595959;
  white-space: nowrap;
}
@media (max-width: 960px) {
  .design-pill-name {
    max-width: 120px;
  }
}
.user-info {
  display: flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  color: var(--text-primary);
  font-size: 14px;
}
</style>
