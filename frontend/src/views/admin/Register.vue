<template>
  <div class="page-container">
    <el-card class="page-card" style="max-width: 500px; margin: 0 auto;">
      <template #header>
        <span>注册新用户</span>
      </template>

      <el-form
        ref="formRef"
        :model="form"
        :rules="rules"
        label-width="80px"
      >
        <el-form-item label="账号" prop="id">
          <el-input-number v-model="form.id" :min="1" :step="1" style="width: 100%;" />
        </el-form-item>

        <el-form-item label="姓名" prop="name">
          <el-input v-model="form.name" placeholder="请输入姓名" />
        </el-form-item>

        <el-form-item label="密码" prop="password">
          <el-input v-model="form.password" type="password" show-password placeholder="请输入密码" />
        </el-form-item>

        <el-form-item label="确认密码" prop="confirmPassword">
          <el-input v-model="form.confirmPassword" type="password" show-password placeholder="请再次输入密码" />
        </el-form-item>

        <el-form-item label="许可证" prop="license">
          <el-input v-model="form.license" placeholder="请输入许可证" />
        </el-form-item>

        <el-form-item label="工作角色" prop="workrole">
          <el-select v-model="form.workrole" placeholder="选择工作角色">
            <el-option label="ALL (全部权限)" value="ALL" />
            <el-option label="工艺规划" value="工艺规划" />
            <el-option label="模具设计" value="模具设计" />
            <el-option label="硬膜成型" value="硬膜成型" />
          </el-select>
        </el-form-item>

        <el-form-item label="权限" prop="authority">
          <el-select v-model="form.authority" placeholder="选择权限">
            <el-option label="user" value="user" />
            <el-option label="admin" value="admin" />
          </el-select>
        </el-form-item>

        <el-form-item>
          <el-button type="primary" @click="handleRegister" :loading="loading" style="width: 100%;">
            注册
          </el-button>
        </el-form-item>
      </el-form>
    </el-card>
  </div>
</template>

<script setup>
import { ref, reactive } from 'vue'
import { ElMessage } from 'element-plus'
import axios from 'axios'

const formRef = ref()
const loading = ref(false)

const form = reactive({
  id: 1,
  name: '',
  password: '',
  confirmPassword: '',
  license: '',
  workrole: 'ALL',
  authority: 'user'
})

const validateConfirm = (rule, value, callback) => {
  if (value !== form.password) {
    callback(new Error('两次输入的密码不一致'))
  } else {
    callback()
  }
}

const rules = {
  id: [{ required: true, message: '请输入账号', trigger: 'blur' }],
  name: [{ required: true, message: '请输入姓名', trigger: 'blur' }],
  password: [
    { required: true, message: '请输入密码', trigger: 'blur' },
    { min: 8, message: '密码长度至少8位', trigger: 'blur' }
  ],
  license: [{ required: true, message: '请输入许可证', trigger: 'blur' }],
  confirmPassword: [
    { required: true, message: '请确认密码', trigger: 'blur' },
    { validator: validateConfirm, trigger: 'blur' }
  ],
  workrole: [{ required: true, message: '请选择工作角色', trigger: 'change' }],
  authority: [{ required: true, message: '请选择权限', trigger: 'change' }]
}

async function handleRegister() {
  const valid = await formRef.value.validate().catch(() => false)
  if (!valid) return

  loading.value = true
  try {
    const res = await axios.post('/api/auth/register', {
      id: form.id,
      name: form.name,
      password: form.password,
      license: form.license,
      workrole: form.workrole,
      authority: form.authority
    })
    if (res.data.success) {
      ElMessage.success('注册成功')
      formRef.value.resetFields()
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
