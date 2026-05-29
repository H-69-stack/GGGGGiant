<template>
  <div class="page-content">
    <!-- Header banner -->
    <div class="page-banner">
      <div class="banner-left">
        <h1 class="banner-title">捷安特抽管软件</h1>
        <p class="banner-subtitle">欢迎回来，{{ authStore.user?.username || '用户' }}</p>
      </div>
      <div class="banner-right">
        <el-tag v-if="authStore.licenseValid" type="success" size="large">
          <el-icon><CircleCheck /></el-icon>
          许可有效 至 {{ authStore.licenseInfo?.end }}
        </el-tag>
        <el-tag v-else type="danger" size="large">
          <el-icon><CircleClose /></el-icon>
          许可证无效或已过期
        </el-tag>
      </div>
    </div>

    <!-- Module grid: 3 columns -->
    <div class="module-grid">
      <!-- 1. 上传分析 -->
      <div class="module-card" @click="$router.push('/upload/model')">
        <div class="module-header">
          <div class="module-icon" style="background: linear-gradient(135deg, #667eea 0%, #764ba2 100%)">
            <el-icon size="28"><Upload /></el-icon>
          </div>
          <div class="module-meta">
            <h3>上传分析</h3>
            <span class="module-tag">Module 1</span>
          </div>
        </div>
        <p class="module-desc">上传 STEP/STL 模型文件，系统自动识别管件类型并完成三维重建、中心线提取、壁厚分析等处理</p>
        <div class="module-actions">
          <el-button type="primary" plain size="small" @click.stop="$router.push('/upload/model')">
            开始上传 <el-icon><ArrowRight /></el-icon>
          </el-button>
          <el-button size="small" text @click.stop="$router.push('/upload/introduction')">模块介绍</el-button>
        </div>
      </div>

      <!-- 2. 工艺优化 -->
      <div class="module-card" @click="$router.push('/pp/optimization')">
        <div class="module-header">
          <div class="module-icon" style="background: linear-gradient(135deg, #f093fb 0%, #f5576c 100%)">
            <el-icon size="28"><DataAnalysis /></el-icon>
          </div>
          <div class="module-meta">
            <h3>工艺优化</h3>
            <span class="module-tag">Module 2</span>
          </div>
        </div>
        <p class="module-desc">基于壁厚数据优化抽管工艺参数，支持普通抽、TP抽、Taper 三种抽管方式的工艺参数计算与比选</p>
        <div class="module-actions">
          <el-button type="primary" plain size="small" @click.stop="$router.push('/pp/optimization')">
            参数优化 <el-icon><ArrowRight /></el-icon>
          </el-button>
          <el-button size="small" text @click.stop="$router.push('/pp/introduction')">模块介绍</el-button>
        </div>
      </div>

      <!-- 3. 模具设计 -->
      <div class="module-card module-card-wide">
        <div class="module-header">
          <div class="module-icon" style="background: linear-gradient(135deg, #4facfe 0%, #00f2fe 100%)">
            <el-icon size="28"><Grid /></el-icon>
          </div>
          <div class="module-meta">
            <h3>模具设计</h3>
            <span class="module-tag">Module 3</span>
          </div>
        </div>
        <p class="module-desc">普通抽、TP抽、Taper 三种抽管方式的模具参数计算与 DXF 图纸导出</p>
        <div class="die-modules">
          <div class="die-item" @click.stop="$router.push('/normal/calculate')">
            <el-icon><SetUp /></el-icon>
            <span>普通抽</span>
          </div>
          <div class="die-item" @click.stop="$router.push('/tp/calculate')">
            <el-icon><Operation /></el-icon>
            <span>TP抽</span>
          </div>
          <div class="die-item" @click.stop="$router.push('/taper/calculate')">
            <el-icon><Aim /></el-icon>
            <span>Taper</span>
          </div>
        </div>
      </div>

      <!-- 4. 硬模成型 -->
      <div class="module-card" @click="$router.push('/rfm/belling')">
        <div class="module-header">
          <div class="module-icon" style="background: linear-gradient(135deg, #43e97b 0%, #38f9d7 100%)">
            <el-icon size="28"><MagicStick /></el-icon>
          </div>
          <div class="module-meta">
            <h3>硬模成型</h3>
            <span class="module-tag">Module 4</span>
          </div>
        </div>
        <p class="module-desc">从工艺设计数据出发，依次完成扩口、压弯、压扁、成型四道工序的模具生成与三维预览</p>
        <div class="rfm-steps">
          <el-tag size="small" :type="rfmStore.hasSession ? 'success' : 'info'" @click.stop="$router.push('/rfm/load-data')">
            1. 加载数据
          </el-tag>
          <el-tag size="small" :type="currentStep >= 1 ? 'success' : 'info'" @click.stop="rfmStore.hasSession && $router.push('/rfm/flattening')">
            2. 压扁
          </el-tag>
          <el-tag size="small" :type="currentStep >= 2 ? 'success' : 'info'" @click.stop="rfmStore.hasSession && $router.push('/rfm/bending')">
            3. 压弯
          </el-tag>
          <el-tag size="small" :type="currentStep >= 3 ? 'success' : 'info'" @click.stop="rfmStore.hasSession && $router.push('/rfm/belling')">
            4. 扩口
          </el-tag>
          <el-tag size="small" :type="currentStep >= 4 ? 'success' : 'info'" @click.stop="rfmStore.hasSession && $router.push('/rfm/shaping')">
            5. 成型
          </el-tag>
        </div>
        <div class="module-actions">
          <el-button type="primary" plain size="small" @click.stop="$router.push('/rfm/load-data')">
            {{ rfmStore.hasSession ? '继续' : '开始' }} <el-icon><ArrowRight /></el-icon>
          </el-button>
          <el-button size="small" text @click.stop="$router.push('/rfm/introduction')">模块介绍</el-button>
        </div>
      </div>

      <!-- 5. 用户与设置 -->
      <div class="module-card" @click="$router.push('/account')">
        <div class="module-header">
          <div class="module-icon" style="background: linear-gradient(135deg, #fa709a 0%, #fee140 100%)">
            <el-icon size="28"><User /></el-icon>
          </div>
          <div class="module-meta">
            <h3>用户与设置</h3>
            <span class="module-tag">Module 5</span>
          </div>
        </div>
        <p class="module-desc">个人信息管理、许可证状态查看、管理员可进行用户管理与注册</p>
        <div class="module-actions">
          <el-button type="primary" plain size="small" @click.stop="$router.push('/account')">
            个人信息 <el-icon><ArrowRight /></el-icon>
          </el-button>
          <el-button v-if="authStore.isAdmin" size="small" text @click.stop="$router.push('/admin/users')">用户管理</el-button>
        </div>
      </div>
    </div>

    <!-- Bottom: tools & version info -->
    <div class="page-footer">
      <el-divider />
      <div class="footer-row">
        <span class="version-tag">v2026-5-29</span>
        <div class="footer-links">
          <el-button size="small" text @click="$router.push('/tools/stl-reader')">
            <el-icon><Document /></el-icon> STL读取工具
          </el-button>
          <el-button size="small" text @click="$router.push('/tools/rotation')">
            <el-icon><RefreshRight /></el-icon> 模型旋转工具
          </el-button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import { useRfmStore } from '../stores/rfm'
import {
  Upload, DataAnalysis, Grid, SetUp, Operation, Aim,
  MagicStick, User, ArrowRight, CircleCheck, CircleClose,
  Document, RefreshRight
} from '@element-plus/icons-vue'

const authStore = useAuthStore()
const rfmStore = useRfmStore()
const route = useRoute()

const currentStep = computed(() => {
  if (!rfmStore.hasSession) return 0
  const path = route.path
  if (path.includes('shaping')) return 4
  if (path.includes('belling')) return 3
  if (path.includes('bending')) return 2
  if (path.includes('flattening')) return 1
  if (path.includes('load-data')) return 1
  return 0
})
</script>

<style scoped>
.page-content {
  padding: 24px;
  max-width: 1400px;
  margin: 0 auto;
}

/* Banner */
.page-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: linear-gradient(135deg, #e6f4ff 0%, #f0f7ff 50%, #e6f0ff 100%);
  border-radius: 12px;
  padding: 24px 32px;
  margin-bottom: 24px;
  border: 1px solid #d9e8f7;
}
.banner-title {
  font-size: 24px;
  font-weight: 700;
  color: #096dd9;
  margin: 0 0 4px;
}
.banner-subtitle {
  color: #595959;
  margin: 0;
  font-size: 14px;
}
.banner-right .el-tag {
  font-size: 13px;
  padding: 8px 16px;
}

/* Module grid */
.module-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 20px;
}
@media (max-width: 1200px) {
  .module-grid { grid-template-columns: repeat(2, 1fr); }
}
@media (max-width: 768px) {
  .module-grid { grid-template-columns: 1fr; }
}

/* Module card */
.module-card {
  background: #fff;
  border-radius: 12px;
  padding: 24px;
  border: 1px solid #e4e7ed;
  box-shadow: 0 2px 8px rgba(24, 144, 255, 0.06);
  transition: all 0.3s ease;
  cursor: pointer;
  display: flex;
  flex-direction: column;
}
.module-card:hover {
  transform: translateY(-4px);
  box-shadow: 0 8px 24px rgba(24, 144, 255, 0.14);
  border-color: #1890ff;
}

.module-header {
  display: flex;
  align-items: center;
  gap: 14px;
  margin-bottom: 14px;
}
.module-icon {
  width: 52px;
  height: 52px;
  border-radius: 12px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #fff;
  flex-shrink: 0;
}
.module-meta h3 {
  font-size: 17px;
  font-weight: 600;
  color: #262626;
  margin: 0 0 4px;
}
.module-tag {
  font-size: 11px;
  color: #8c8c8c;
  background: #f5f7fa;
  padding: 2px 8px;
  border-radius: 4px;
}
.module-desc {
  font-size: 13px;
  color: #595959;
  line-height: 1.7;
  margin: 0 0 16px;
  flex: 1;
}
.module-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

/* Die modules (模具设计) */
.die-modules {
  display: flex;
  gap: 10px;
  margin-bottom: 16px;
}
.die-item {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 14px 8px;
  background: #f5f7fa;
  border-radius: 8px;
  border: 1px solid #e4e7ed;
  cursor: pointer;
  transition: all 0.2s;
  font-size: 13px;
  color: #595959;
}
.die-item:hover {
  background: #e6f7ff;
  border-color: #1890ff;
  color: #1890ff;
}
.die-item .el-icon {
  font-size: 20px;
}

/* RFM steps */
.rfm-steps {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 14px;
}
.rfm-steps .el-tag {
  cursor: pointer;
}

/* Footer */
.page-footer {
  margin-top: 8px;
}
.footer-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.footer-links {
  display: flex;
  gap: 8px;
}
.version-tag {
  font-size: 12px;
  color: #8c8c8c;
}
</style>
