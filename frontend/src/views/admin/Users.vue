<template>
  <div class="page-container">
    <el-card class="page-card">
      <template #header>
        <div class="card-header">
          <span>用户管理</span>
        </div>
      </template>

      <el-table :data="users" border stripe v-loading="loading" style="width: 100%">
        <el-table-column prop="id" label="账号" width="120" />
        <el-table-column prop="name" label="姓名" width="120" />
        <el-table-column prop="workrole" label="工作角色" width="120">
          <template #default="{ row }">
            <el-tag :type="getRoleTagType(row.workrole)">{{ row.workrole }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="authority" label="权限" width="100">
          <template #default="{ row }">
            <el-tag :type="row.authority === 'admin' ? 'danger' : 'info'" size="small">{{ row.authority }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="license" label="授权码" show-overflow-tooltip />
        <el-table-column label="操作" width="200">
          <template #default="{ row }">
            <el-button size="small" @click="handleEdit(row)">编辑</el-button>
            <el-popconfirm title="确定删除该用户?" @confirm="handleDelete(row)">
              <template #reference>
                <el-button size="small" type="danger">删除</el-button>
              </template>
            </el-popconfirm>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <!-- Edit Dialog -->
    <el-dialog v-model="editDialogVisible" title="编辑用户" width="450px">
      <el-form :model="editForm" label-width="90px">
        <el-form-item label="账号">
          <el-input v-model="editForm.id" disabled />
        </el-form-item>
        <el-form-item label="姓名">
          <el-input v-model="editForm.name" />
        </el-form-item>
        <el-form-item label="工作角色">
          <el-select v-model="editForm.workrole">
            <el-option label="ALL" value="ALL" />
            <el-option label="工艺规划" value="工艺规划" />
            <el-option label="模具设计" value="模具设计" />
            <el-option label="硬膜成型" value="硬膜成型" />
          </el-select>
        </el-form-item>
        <el-form-item label="权限">
          <el-select v-model="editForm.authority">
            <el-option label="user" value="user" />
            <el-option label="admin" value="admin" />
          </el-select>
        </el-form-item>
        <el-form-item label="新密码">
          <el-input v-model="editForm.password" type="password" placeholder="留空则不修改" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editDialogVisible = false">取消</el-button>
        <el-button type="primary" @click="handleUpdate" :loading="updating">确认</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted } from 'vue'
import { ElMessage } from 'element-plus'
import axios from 'axios'

const users = ref([])
const loading = ref(false)
const editDialogVisible = ref(false)
const updating = ref(false)

const editForm = reactive({
  id: '',
  name: '',
  workrole: '',
  authority: '',
  password: ''
})

let editingUserId = null

onMounted(() => {
  fetchUsers()
})

async function fetchUsers() {
  loading.value = true
  try {
    const res = await axios.get('/api/auth/users')
    if (res.data.success) {
      users.value = res.data.users || []
    }
  } catch (e) {
    ElMessage.error('获取用户列表失败')
  } finally {
    loading.value = false
  }
}

function getRoleTagType(role) {
  const map = { 'ALL': '', '工艺规划': 'success', '模具设计': 'warning', '硬膜成型': 'danger' }
  return map[role] || 'info'
}

function handleEdit(row) {
  editingUserId = row.id
  editForm.id = row.id
  editForm.name = row.name || ''
  editForm.workrole = row.workrole || 'ALL'
  editForm.authority = row.authority || 'user'
  editForm.password = ''
  editDialogVisible.value = true
}

async function handleUpdate() {
  updating.value = true
  try {
    const payload = {
      name: editForm.name,
      workrole: editForm.workrole,
      authority: editForm.authority
    }
    if (editForm.password) payload.password = editForm.password
    const res = await axios.put(`/api/auth/users/${editingUserId}`, payload)
    if (res.data.success) {
      ElMessage.success('更新成功')
      editDialogVisible.value = false
      fetchUsers()
    } else {
      ElMessage.error(res.data.message || '更新失败')
    }
  } catch (e) { ElMessage.error('更新失败') }
  finally { updating.value = false }
}

async function handleDelete(row) {
  try {
    const res = await axios.delete(`/api/auth/users/${row.id}`)
    if (res.data.success) {
      ElMessage.success('删除成功')
      fetchUsers()
    } else {
      ElMessage.error(res.data.message || '删除失败')
    }
  } catch (e) { ElMessage.error('删除失败') }
}
</script>

<style scoped>
.card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
</style>
