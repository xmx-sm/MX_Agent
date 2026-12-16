<template>
  <div class="panel" v-loading="loading">
    <div class="panel-head">
      <div>
        <h3 class="section-title">系统默认 MCP（可配置多个）</h3>
        <p class="muted">系统默认 MCP 会对所有用户生效（与用户自己的 MCP 合并挂载）；用户个人配置的 MCP 仅在本人范围可见。</p>
      </div>
      <el-button type="primary" :icon="Plus" @click="openCreate">新增系统 MCP</el-button>
    </div>

    <el-table :data="mcps" size="small" stripe>
      <el-table-column prop="name" label="名称" min-width="130" />
      <el-table-column prop="mcp_type" label="类型" width="80">
        <template #default="{ row }">{{ row.mcp_type === 'stdio' ? 'stdio' : 'HTTP' }}</template>
      </el-table-column>
      <el-table-column label="地址 / 命令" min-width="240">
        <template #default="{ row }">
          <template v-if="row.mcp_type === 'http'">{{ row.url }}</template>
          <template v-else>{{ row.command }} {{ (row.args || []).join(' ') }}</template>
        </template>
      </el-table-column>
      <el-table-column label="启用" width="80">
        <template #default="{ row }">
          <el-switch :model-value="row.is_active" @change="(checked) => toggle(row, checked)" />
        </template>
      </el-table-column>
      <el-table-column label="操作" width="140" fixed="right">
        <template #default="{ row }">
          <el-button link type="primary" @click="openEdit(row)">编辑</el-button>
          <el-button link type="danger" @click="remove(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>
    <el-empty v-if="!mcps.length && !loading" description="暂无系统 MCP" :image-size="60" />

    <el-dialog v-model="dialogVisible" :title="editing ? '编辑系统 MCP' : '新增系统 MCP'" :width="isMobile ? '94%' : '600px'">
      <el-form :model="form" label-position="top">
        <el-form-item label="名称"><el-input v-model="form.name" /></el-form-item>
        <el-form-item label="类型">
          <el-radio-group v-model="form.mcp_type">
            <el-radio value="http">HTTP</el-radio>
            <el-radio value="stdio">stdio</el-radio>
          </el-radio-group>
        </el-form-item>
        <template v-if="form.mcp_type === 'http'">
          <el-form-item label="URL"><el-input v-model="form.url" placeholder="https://..." /></el-form-item>
          <el-form-item label="请求头 / 密钥">
            <div class="kv-list">
              <div v-for="(item, index) in form.headers" :key="index" class="kv-row">
                <el-input v-model="item.key" placeholder="Header 名" />
                <el-input v-model="item.value" placeholder="Header 值" />
                <el-button link type="danger" @click="form.headers.splice(index, 1)">删除</el-button>
              </div>
              <el-button link type="primary" @click="form.headers.push({ key: '', value: '' })">添加请求头</el-button>
            </div>
          </el-form-item>
        </template>
        <template v-else>
          <el-form-item label="Command"><el-input v-model="form.command" /></el-form-item>
          <el-form-item label="Args">
            <div class="kv-list">
              <div v-for="(_, index) in form.args" :key="index" class="kv-row">
                <el-input v-model="form.args[index]" />
                <el-button link type="danger" @click="form.args.splice(index, 1)">删除</el-button>
              </div>
              <el-button link type="primary" @click="form.args.push('')">添加参数</el-button>
            </div>
          </el-form-item>
          <el-form-item label="环境变量">
            <div class="kv-list">
              <div v-for="(item, index) in form.env" :key="index" class="kv-row">
                <el-input v-model="item.key" placeholder="变量名" />
                <el-input v-model="item.value" placeholder="变量值" />
                <el-button link type="danger" @click="form.env.splice(index, 1)">删除</el-button>
              </div>
              <el-button link type="primary" @click="form.env.push({ key: '', value: '' })">添加环境变量</el-button>
            </div>
          </el-form-item>
        </template>
        <el-form-item label="启用"><el-switch v-model="form.is_active" /></el-form-item>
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
import { Plus } from '@element-plus/icons-vue'
import api from '../utils/api'

const loading = ref(false)
const saving = ref(false)
const mcps = ref([])
const dialogVisible = ref(false)
const editing = ref(false)
const isMobile = ref(window.innerWidth < 768)
const form = reactive(emptyForm())

function emptyForm() {
  return {
    id: '', name: '', mcp_type: 'http', url: '',
    headers: [{ key: '', value: '' }], command: '', args: [''],
    env: [{ key: '', value: '' }], is_active: true
  }
}

function toPairs(obj) {
  const source = obj && typeof obj === 'object' && !Array.isArray(obj) ? obj : {}
  const pairs = Object.entries(source).map(([key, value]) => ({ key, value: value == null ? '' : String(value) }))
  return pairs.length ? pairs : [{ key: '', value: '' }]
}

function fromPairs(pairs) {
  const result = {}
  for (const item of pairs || []) {
    const key = String(item?.key || '').trim()
    if (key) result[key] = item?.value == null ? '' : String(item.value)
  }
  return result
}

async function load() {
  loading.value = true
  try { mcps.value = await api.get('/admin/mcps') } catch { /* ignore */ } finally { loading.value = false }
}

function openCreate() {
  editing.value = false
  Object.assign(form, emptyForm())
  dialogVisible.value = true
}

function openEdit(row) {
  editing.value = true
  Object.assign(form, {
    id: row.id, name: row.name, mcp_type: row.mcp_type === 'stdio' ? 'stdio' : 'http',
    url: row.url || '', headers: toPairs(row.headers), command: row.command || '',
    args: Array.isArray(row.args) && row.args.length ? row.args.map(String) : [''],
    env: toPairs(row.env), is_active: Boolean(row.is_active)
  })
  dialogVisible.value = true
}

async function save() {
  saving.value = true
  try {
    const body = { id: form.id || undefined, name: form.name, mcp_type: form.mcp_type, is_active: form.is_active }
    if (form.mcp_type === 'http') {
      Object.assign(body, { url: form.url, headers: fromPairs(form.headers), command: '', args: [], env: {} })
    } else {
      Object.assign(body, {
        url: '', headers: {}, command: form.command,
        args: (form.args || []).filter((item) => item !== ''), env: fromPairs(form.env)
      })
    }
    await api.post('/admin/mcps', body)
    ElMessage.success('系统 MCP 已保存')
    dialogVisible.value = false
    await load()
  } catch { /* ignore */ } finally { saving.value = false }
}

async function toggle(row, checked) {
  try {
    await api.post('/admin/mcps', { ...row, is_active: checked })
    row.is_active = checked
  } catch { /* ignore */ }
}

async function remove(row) {
  try { await ElMessageBox.confirm(`确定删除系统 MCP「${row.name}」吗？`, '删除确认', { type: 'warning' }) } catch { return }
  try {
    await api.delete(`/admin/mcps/${row.id}`)
    ElMessage.success('已删除')
    await load()
  } catch { /* ignore */ }
}

onMounted(load)
</script>

<style scoped>
.panel-head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; margin-bottom: 12px; flex-wrap: wrap; }
.section-title { margin: 0 0 4px; font-size: 15px; }
.panel-head p { margin: 0; font-size: 12px; }
.kv-list { display: flex; flex-direction: column; gap: 6px; width: 100%; }
.kv-row { display: flex; gap: 8px; align-items: center; }
</style>
