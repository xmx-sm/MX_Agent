<template>
  <div class="panel" v-loading="loading">
    <div class="panel-head">
      <div>
        <h3 class="section-title">系统默认凭证配置（可配置多份）</h3>
        <p class="muted">
          每个类别可保存多份系统默认配置并指定默认项；跟随系统默认的用户将使用默认项。
          开启「允许 AI 读取」的配置也会出现在主智能体/子智能体工具可选列表中。
        </p>
      </div>
      <div class="head-actions">
        <el-select v-model="category" style="width: 150px" @change="load">
          <el-option label="邮箱" value="email" />
          <el-option label="数据库" value="db" />
          <el-option label="Embedding" value="embedding" />
        </el-select>
        <el-button type="primary" @click="openCreate">新增系统凭证配置</el-button>
      </div>
    </div>

    <el-table :data="profiles" size="small" stripe>
      <el-table-column prop="name" label="名称" min-width="130" />
      <el-table-column prop="description" label="备注" min-width="180" />
      <el-table-column label="AI 读取" width="90">
        <template #default="{ row }">
          <el-tag size="small" :type="row.ai_readable ? 'success' : 'info'" effect="plain">
            {{ row.ai_readable ? '允许' : '关闭' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="默认" width="90">
        <template #default="{ row }">
          <el-tag v-if="row.is_default" size="small" type="warning" effect="plain">系统默认</el-tag>
          <span v-else class="muted">-</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="200" fixed="right">
        <template #default="{ row }">
          <el-button v-if="!row.is_default" link type="primary" @click="setDefault(row)">设为默认</el-button>
          <el-button link type="primary" @click="openEdit(row)">编辑</el-button>
          <el-button link type="danger" @click="remove(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>
    <el-empty v-if="!profiles.length && !loading" description="暂无系统凭证配置" :image-size="60" />

    <el-dialog v-model="dialogVisible" :title="editing ? '编辑系统凭证配置' : '新增系统凭证配置'" :width="isMobile ? '94%' : '700px'">
      <el-form label-position="top">
        <div class="form-grid">
          <el-form-item label="名称"><el-input v-model="form.name" maxlength="100" /></el-form-item>
          <el-form-item label="备注（选填）"><el-input v-model="form.description" maxlength="500" /></el-form-item>
        </div>
        <div class="form-grid">
          <el-form-item label="允许 AI 读取选择"><el-switch v-model="form.ai_readable" /></el-form-item>
          <el-form-item label="设为该类别系统默认"><el-switch v-model="form.is_default" /></el-form-item>
        </div>

        <template v-if="category === 'email'">
          <div class="form-grid">
            <el-form-item label="SMTP 服务器"><el-input v-model="form.smtp_host" /></el-form-item>
            <el-form-item label="SMTP 端口"><el-input-number v-model="form.smtp_port" :min="1" :max="65535" /></el-form-item>
            <el-form-item label="邮箱账号"><el-input v-model="form.host_user" /></el-form-item>
            <el-form-item label="授权码 / 密码"><el-input v-model="form.password" type="password" show-password /></el-form-item>
            <el-form-item label="IMAP 服务器"><el-input v-model="form.imap_host" /></el-form-item>
            <el-form-item label="IMAP 端口"><el-input-number v-model="form.imap_port" :min="1" :max="65535" /></el-form-item>
            <el-form-item label="发件地址"><el-input v-model="form.from_address" /></el-form-item>
            <el-form-item label="发件人名称"><el-input v-model="form.from_name" /></el-form-item>
            <el-form-item label="启用 TLS"><el-switch v-model="form.use_tls" /></el-form-item>
          </div>
        </template>
        <template v-else-if="category === 'db'">
          <div class="form-grid">
            <el-form-item label="数据库类型">
              <el-select v-model="form.db_type" style="width: 100%">
                <el-option label="PostgreSQL" value="postgresql" />
                <el-option label="MySQL" value="mysql" />
                <el-option label="MongoDB" value="mongodb" />
                <el-option label="SQLite" value="sqlite" />
              </el-select>
            </el-form-item>
            <el-form-item v-if="form.db_type !== 'sqlite'" label="主机"><el-input v-model="form.host" /></el-form-item>
            <el-form-item v-if="form.db_type !== 'sqlite'" label="端口"><el-input-number v-model="form.port" :min="0" :max="65535" /></el-form-item>
            <el-form-item v-if="form.db_type !== 'sqlite'" label="账号"><el-input v-model="form.user" /></el-form-item>
            <el-form-item v-if="form.db_type !== 'sqlite'" label="密码"><el-input v-model="form.password" type="password" show-password /></el-form-item>
            <el-form-item v-if="form.db_type !== 'sqlite'" label="数据库名"><el-input v-model="form.database" /></el-form-item>
            <el-form-item v-if="form.db_type === 'sqlite'" label="SQLite 文件"><el-input v-model="form.path" /></el-form-item>
            <el-form-item v-if="form.db_type === 'sqlite'" label="SQLite 文件夹"><el-input v-model="form.dir" /></el-form-item>
          </div>
        </template>
        <template v-else>
          <div class="form-grid">
            <el-form-item label="服务商"><el-input v-model="form.provider" placeholder="openai-compatible" /></el-form-item>
            <el-form-item label="模型"><el-input v-model="form.model" /></el-form-item>
            <el-form-item label="API 地址"><el-input v-model="form.base_url" /></el-form-item>
            <el-form-item label="API Key"><el-input v-model="form.api_key" type="password" show-password /></el-form-item>
            <el-form-item label="维度"><el-input-number v-model="form.dimensions" :min="0" /></el-form-item>
          </div>
        </template>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '../utils/api'

const category = ref('email')
const loading = ref(false)
const saving = ref(false)
const profiles = ref([])
const dialogVisible = ref(false)
const editing = ref(false)
const isMobile = ref(window.innerWidth < 768)
const form = reactive(emptyConfig())

function emptyConfig() {
  return {
    smtp_host: '', smtp_port: 465, host_user: '', password: '', imap_host: '', imap_port: 993,
    from_address: '', from_name: 'MX_Agent', use_tls: true,
    db_type: 'postgresql', host: '', port: 0, user: '', database: '', path: '', dir: '',
    provider: '', model: '', base_url: '', api_key: '', dimensions: 0
  }
}

function emptyForm() {
  return { id: '', name: '', description: '', ai_readable: true, is_default: false, ...emptyConfig() }
}

async function load() {
  loading.value = true
  try {
    profiles.value = await api.get('/admin/credential-profiles', { params: { category: category.value } })
  } catch { /* ignore */ } finally { loading.value = false }
}

function openCreate() {
  editing.value = false
  Object.assign(form, emptyForm())
  Object.assign(form, emptyConfig())
  if (category.value === 'db') form.db_type = 'postgresql'
  dialogVisible.value = true
}

function openEdit(row) {
  editing.value = true
  Object.assign(form, emptyForm(), row.config || {})
  form.id = row.id
  form.name = row.name
  form.description = row.description || ''
  form.ai_readable = row.ai_readable !== false
  form.is_default = Boolean(row.is_default)
  dialogVisible.value = true
}

function configPayload() {
  if (category.value === 'email') {
    return {
      smtp_host: form.smtp_host, smtp_port: form.smtp_port, host_user: form.host_user,
      password: form.password, imap_host: form.imap_host, imap_port: form.imap_port,
      from_address: form.from_address, from_name: form.from_name, use_tls: form.use_tls
    }
  }
  if (category.value === 'db') {
    return {
      db_type: form.db_type, host: form.host, port: form.port, user: form.user,
      password: form.password, database: form.database, path: form.path, dir: form.dir
    }
  }
  return {
    provider: form.provider, model: form.model, base_url: form.base_url,
    api_key: form.api_key, dimensions: form.dimensions
  }
}

async function save() {
  if (!String(form.name || '').trim()) { ElMessage.warning('请填写名称'); return }
  saving.value = true
  try {
    await api.post('/admin/credential-profiles', {
      id: form.id || '',
      category: category.value,
      name: String(form.name || '').trim(),
      description: String(form.description || '').trim(),
      ai_readable: Boolean(form.ai_readable),
      is_default: Boolean(form.is_default),
      config: configPayload()
    })
    ElMessage.success('系统凭证配置已保存')
    dialogVisible.value = false
    await load()
  } catch { /* ignore */ } finally { saving.value = false }
}

async function setDefault(row) {
  try {
    await api.post('/admin/credential-profiles', {
      id: row.id, category: row.category, name: row.name, description: row.description || '',
      ai_readable: row.ai_readable !== false, is_default: true, config: row.config || {}
    })
    ElMessage.success('已设为系统默认')
    await load()
  } catch { /* ignore */ }
}

async function remove(row) {
  try {
    await ElMessageBox.confirm(`确定删除系统凭证配置「${row.name}」吗？`, '删除确认', { type: 'warning' })
  } catch { return }
  try {
    await api.delete(`/admin/credential-profiles/${row.id}`)
    ElMessage.success('已删除')
    await load()
  } catch { /* ignore */ }
}

onMounted(load)
</script>

<style scoped>
.panel-head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; margin-bottom: 12px; flex-wrap: wrap; }
.head-actions { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.section-title { margin: 0 0 4px; font-size: 15px; }
.panel-head p { margin: 0; font-size: 12px; }
.form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 0 18px; }
</style>
