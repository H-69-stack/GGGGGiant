<template>
  <div class="signup-container">
    <el-card class="signup-card">
      <template #header>
        <div class="card-header">
          <h2>用户注册</h2>
        </div>
      </template>

      <el-alert
        title="密码要求：至少8位，包含大小写字母、数字、特殊字符（!@#$%^&*等）"
        type="info"
        :closable="false"
        style="margin-bottom: 20px;"
      />

      <el-form :model="form" label-width="180px" style="max-width: 500px; margin: 0 auto;">
        <el-form-item label="账号（只能使用数字）">
          <el-input-number v-model="form.id" :min="1" :step="1" style="width: 100%;" />
        </el-form-item>

        <el-form-item label="密码">
          <el-input v-model="form.password" type="password" show-password />
        </el-form-item>

        <el-form-item label="姓名">
          <el-input v-model="form.name" />
        </el-form-item>

        <el-form-item label="许可证">
          <el-input v-model="form.license" />
        </el-form-item>

        <el-form-item label="用户类型">
          <el-radio-group v-model="form.workrole">
            <el-radio label="工艺规划">工艺规划</el-radio>
            <el-radio label="模具设计">模具设计</el-radio>
            <el-radio label="硬膜成型">硬膜成型</el-radio>
            <el-radio label="ALL">ALL</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item>
          <el-button type="primary" @click="handleSignup" :loading="loading" style="width: 100%;">
            注册
          </el-button>
        </el-form-item>

        <el-form-item>
          <router-link to="/login" class="back-link">返回登录</router-link>
        </el-form-item>
      </el-form>
    </el-card>
  </div>
</template>

<script setup>
import { reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import axios from 'axios'

const router = useRouter()
const loading = ref(false)

const form = reactive({
  id: 1,
  password: '',
  name: '',
  license: '',
  workrole: '工艺规划'
})

async function handleSignup() {
  if (!form.password || !form.name || !form.license) {
    ElMessage.error('输入信息不能为空')
    return
  }

  loading.value = true
  try {
    const res = await axios.post('/api/auth/signup', {
      id: form.id,
      name: form.name,
      password: form.password,
      license: form.license,
      workrole: form.workrole,
      authority: 'user'
    })
    if (res.data.success) {
      ElMessage.success('注册成功，请登录')
      router.push('/login')
    } else {
      ElMessage.error(res.data.message || '注册失败')
    }
  } catch (e) {
    ElMessage.error(e.response?.data?.message || '注册失败')
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.signup-container {
  display: flex;
  justify-content: center;
  align-items: center;
  min-height: 100vh;
  background: var(--el-fill-color-lighter);
}
.signup-card {
  width: 600px;
}
.card-header h2 {
  margin: 0;
  color: var(--el-color-primary);
}
.back-link {
  color: var(--el-color-primary);
  text-decoration: none;
}
</style>
