<template>
  <div :class="embedded ? 'embedded-panel' : 'page'">
    <template v-if="!embedded">
      <h2 class="page-title">MCP</h2>
      <p class="page-desc">配置外部 MCP 服务，启用后会自动挂载到 Agent</p>
    </template>

    <div class="panel" v-loading="loading">
      <div class="toolbar">
        <div class="grow"></div>
        <el-button type="primary" :icon="Plus" @click="openCreate">添加 MCP</el-button>
      </div>

      <el-table :data="mcps" size="small" stripe>
        <el-table-column prop="name" label="名称" min-width="130" />
        <el-table-column label="来源" width="100">
          <template #default="{ row }">
            <el-tag v-if="row.scope === 'assigned'" size="small" type="warning" effect="plain">上级分配</el-tag>
            <el-tag v-else size="small" :type="row.source === 'ai' ? 'warning' : 'info'" effect="plain">
              {{ row.source === 'ai' ? 'AI 创建' : '手动创建' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="mcp_type" label="类型" width="90">
          <template #default="{ row }">
            <el-tag v-if="row.mcp_type === 'stdio'" size="small" type="info">stdio</el-tag>
            <span v-else>HTTP</span>
          </template>
        </el-table-column>
        <el-table-column label="地址 / 命令" min-width="220">
          <template #default="{ row }">
            <template v-if="row.mcp_type === 'http'">{{ row.url }}</template>
            <template v-else>
              {{ row.command }}
              <span v-if="row.args && row.args.length"> {{ (row.args || []).join(' ') }}</span>
            </template>
          </template>
        </el-table-column>
        <el-table-column label="启用" width="80">
          <template #default="{ row }">
            <el-switch :model-value="row.is_active" @change="(checked) => toggle(row, checked)" />
          </template>
        </el-table-column>
        <el-table-column label="操作" width="140">
          <template #default="{ row }">
            <el-button link type="primary" @click="openEdit(row)">编辑</el-button>
            <el-button link type="danger" @click="remove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!mcps.length && !loading" description="暂无 MCP" :image-size="70" />
    </div>

    <el-dialog v-model="dialogVisible" :title="editing ? '编辑 MCP' : '添加 MCP'" :width="isMobile ? '94%' : '600px'">
      <el-form :model="form" label-position="top">
        <el-form-item label="名称"><el-input v-model="form.name" /></el-form-item>
        <el-form-item label="类型">
          <el-radio-group v-model="form.mcp_type">
            <el-radio value="http">HTTP</el-radio>
            <el-radio value="stdio">stdio</el-radio>
          </el-radio-group>
        </el-form-item>

        <template v-if="form.mcp_type === 'http'">
          <el-form-item label="URL">
            <el-input v-model="form.url" placeholder="https://..." />
          </el-form-item>
          <el-form-item label="请求头 / 密钥">
            <div class="kv-list">
              <div v-for="(item, index) in form.headers" :key="index" class="kv-row">
                <el-input v-model="item.key" placeholder="Header 名，如 Authorization" />
                <el-input v-model="item.value" placeholder="Header 值，如 Bearer <token>" />
                <el-button link type="danger" @click="form.headers.splice(index, 1)">删除</el-button>
              </div>
              <el-button link type="primary" @click="form.headers.push({ key: '', value: '' })">
                添加请求头
              </el-button>
            </div>
          </el-form-item>
        </template>

        <template v-else>
          <el-form-item label="Command">
            <el-input v-model="form.command" placeholder="如 npx / uvx / node" />
          </el-form-item>
          <el-form-item label="Args">
            <div class="kv-list">
              <div v-for="(_, index) in form.args" :key="index" class="kv-row">
                <el-input v-model="form.args[index]" placeholder="参数" />
                <el-button link type="danger" @click="form.args.splice(index, 1)">删除</el-button>
              </div>
              <el-button link type="primary" @click="form.args.push('')">添加参数</el-button>
            </div>
          </el-form-item>
          <el-form-item label="环境变量（env）">
            <div class="kv-list">
              <div v-for="(item, index) in form.env" :key="index" class="kv-row">
                <el-input v-model="item.key" placeholder="变量名，如 API_KEY" />
                <el-input v-model="item.value" placeholder="变量值" />
                <el-button link type="danger" @click="form.env.splice(index, 1)">删除</el-button>
              </div>
              <el-button link type="primary" @click="form.env.push({ key: '', value: '' })">
                添加环境变量
              </el-button>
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

defineProps({
  embedded: { type: Boolean, default: false }
})

const isMobile = ref(window.innerWidth < 768)
const loading = ref(false)
const saving = ref(false)
const mcps = ref([])
const dialogVisible = ref(false)
const editing = ref(false)
const form = reactive(emptyForm())

function emptyForm() {
  return {
    id: '',
    name: '',
    mcp_type: 'http',
    url: '',
    headers: [{ key: '', value: '' }],
    command: '',
    args: [''],
    env: [{ key: '', value: '' }],
    is_active: true
  }
}

function toPairs(obj) {
  let source = obj
  if (typeof source === 'string') {
    try {
      source = JSON.parse(source || '{}')
    } catch {
      source = {}
    }
  }
  if (!source || typeof source !== 'object' || Array.isArray(source)) return []
  const pairs = Object.entries(source).map(([key, value]) => ({
    key,
    value: value == null ? '' : String(value)
  }))
  return pairs.length ? pairs : [{ key: '', value: '' }]
}

function fromPairs(pairs) {
  const result = {}
  for (const item of pairs || []) {
    const key = String(item?.key || '').trim()
    if (!key) continue
    result[key] = item?.value == null ? '' : String(item.value)
  }
  return result
}

function normalizeArgs(args) {
  if (typeof args === 'string') {
    try {
      args = JSON.parse(args || '[]')
    } catch {
      args = []
    }
  }
  if (!Array.isArray(args)) return ['']
  const list = args.map((item) => String(item ?? ''))
  return list.length ? list : ['']
}

async function load() {
  loading.value = true
  try {
    mcps.value = await api.get('/agent/mcps')
  } catch {
    /* ignore */
  } finally {
    loading.value = false
  }
}

function openCreate() {
  editing.value = false
  Object.assign(form, emptyForm())
  dialogVisible.value = true
}

function openEdit(row) {
  editing.value = true
  Object.assign(form, {
    id: row.id,
    name: row.name,
    mcp_type: row.mcp_type === 'stdio' ? 'stdio' : 'http',
    url: row.url || '',
    headers: toPairs(row.headers),
    command: row.command || '',
    args: normalizeArgs(row.args),
    env: toPairs(row.env),
    is_active: row.is_active
  })
  dialogVisible.value = true
}

async function save() {
  saving.value = true
  try {
    const body = {
      id: form.id || undefined,
      name: form.name,
      mcp_type: form.mcp_type,
      is_active: form.is_active
    }
    if (form.mcp_type === 'http') {
      body.url = form.url
      body.headers = fromPairs(form.headers)
      body.command = ''
      body.args = []
      body.env = {}
    } else {
      body.url = ''
      body.headers = {}
      body.command = form.command
      body.args = (form.args || []).filter((item) => item !== '')
      body.env = fromPairs(form.env)
    }
    await api.post('/agent/mcps', body)
    ElMessage.success('MCP 已保存')
    dialogVisible.value = false
    await load()
  } catch {
    /* ignore */
  } finally {
    saving.value = false
  }
}

async function toggle(row, checked) {
  try {
    await api.post('/agent/mcps', { ...row, is_active: checked })
    row.is_active = checked
  } catch {
    /* ignore */
  }
}

async function remove(row) {
  try {
    await ElMessageBox.confirm(`确定删除 MCP「${row.name}」吗？`, '删除确认', { type: 'warning' })
  } catch {
    return
  }
  try {
    await api.delete(`/agent/mcps/${row.id}`)
    ElMessage.success('已删除')
    await load()
  } catch {
    /* ignore */
  }
}

onMounted(load)
</script>

<style scoped>
.toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}

.kv-list {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.kv-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.kv-row .el-input {
  flex: 1;
}

.form-hint {
  margin-left: 8px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
}
</style>
