<template>
  <div class="auth-page">
    <div class="auth-card">
      <div class="auth-brand">
        <div class="auth-logo">{{ initials }}</div>
        <div>
          <h1 class="auth-title">{{ site.site_name }}</h1>
          <p class="auth-sub">{{ site.site_description || '登录以继续' }}</p>
        </div>
      </div>

      <el-form ref="formRef" :model="form" :rules="rules" label-position="top" @submit.prevent="submit">
        <el-form-item label="账号" prop="account">
          <el-input
            v-model="form.account"
            size="large"
            placeholder="用户名 / 昵称 / 邮箱 / 手机号"
            autocomplete="username"
            :prefix-icon="User"
          />
        </el-form-item>
        <el-form-item label="密码" prop="password">
          <el-input
            v-model="form.password"
            type="password"
            size="large"
            show-password
            placeholder="请输入密码"
            autocomplete="current-password"
            :prefix-icon="Lock"
            @keyup.enter="submit"
          />
        </el-form-item>
        <el-button type="primary" size="large" class="submit-btn" :loading="loading" @click="submit">
          登 录
        </el-button>
      </el-form>

      <div class="auth-footer">
        还没有账号？
        <router-link v-if="site.allow_register" to="/register">立即注册</router-link>
        <span v-else>当前未开放注册</span>
      </div>
    </div>

    <el-dialog v-model="picker.visible" title="选择企业" width="380px" :close-on-click-modal="false">
      <p class="picker-tip">该账号加入了多个企业，请选择要登录的企业：</p>
      <div
        v-for="t in picker.tenants"
        :key="t.user_id"
        class="picker-item"
        @click="chooseTenant(t)"
      >
        <div class="picker-name">{{ t.tenant_name }}</div>
        <div class="picker-role">{{ t.nickname }} · {{ roleLabel(t.role) }}</div>
      </div>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Lock, User } from '@element-plus/icons-vue'
import { useAuthStore } from '../stores/auth'
import api from '../utils/api'

const router = useRouter()
const route = useRoute()
const auth = useAuthStore()

const formRef = ref()
const loading = ref(false)
const site = reactive({ site_name: 'MX_Agent', site_description: '', allow_register: true })
const form = reactive({ account: '', password: '' })
const picker = reactive({ visible: false, token: '', tenants: [] })

function roleLabel(role) {
  return { super_admin: '管理员', admin: '主管', user: '成员' }[role] || role
}

async function chooseTenant(t) {
  loading.value = true
  try {
    await auth.selectTenant(picker.token, t.tenant_id)
    picker.visible = false
    ElMessage.success('登录成功')
    router.replace(route.query.redirect || '/dashboard')
  } catch {
    /* 错误提示由拦截器统一处理 */
  } finally {
    loading.value = false
  }
}

const rules = {
  account: [{ required: true, message: '请输入账号', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }]
}

const initials = computed(() => (site.site_name || 'AS').slice(0, 2).toUpperCase())

onMounted(async () => {
  try {
    const data = await api.get('/public/site')
    Object.assign(site, data)
    document.title = data.site_name || 'MX_Agent'
  } catch {
    /* 后端未启动时保持默认文案 */
  }
})

async function submit() {
  if (loading.value) return
  try {
    await formRef.value.validate()
  } catch {
    return
  }
  loading.value = true
  try {
    const data = await auth.login(form.account.trim(), form.password)
    if (data.need_select) {
      picker.token = data.selection_token
      picker.tenants = data.tenants || []
      picker.visible = true
      return
    }
    ElMessage.success('登录成功')
    router.replace(route.query.redirect || '/dashboard')
  } catch {
    /* 错误提示由拦截器统一处理 */
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.submit-btn {
  width: 100%;
  margin-top: 6px;
}
.picker-tip {
  margin: 0 0 12px;
  color: var(--el-text-color-secondary);
  font-size: 13px;
}
.picker-item {
  padding: 12px 14px;
  border: 1px solid var(--el-border-color);
  border-radius: 8px;
  margin-bottom: 10px;
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}
.picker-item:hover {
  border-color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
}
.picker-name {
  font-weight: 600;
}
.picker-role {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  margin-top: 2px;
}
</style>
