<template>
  <el-dialog
    :model-value="modelValue"
    :title="`为 ${target?.nickname || target?.username || ''} 配置凭证 / MCP`"
    :width="isMobile ? '96%' : '780px'"
    @update:model-value="(value) => emit('update:modelValue', value)"
  >
    <el-alert
      type="info"
      :closable="false"
      class="tip"
      title="仅显示你为下级配置的凭证与 MCP；下级自己配置的私有配置不会显示，也不会被你查看或修改。"
    />

    <el-tabs v-model="activeTab">
      <el-tab-pane label="凭证配置" name="credentials">
        <div class="toolbar">
          <el-select v-model="credCategory" style="width: 150px" @change="loadCredentials">
            <el-option label="邮箱" value="email" />
            <el-option label="数据库" value="db" />
            <el-option label="Embedding" value="embedding" />
          </el-select>
          <div class="grow"></div>
          <el-button type="primary" size="small" @click="openCreateCredential">新增凭证配置</el-button>
        </div>
        <el-table :data="credentials" size="small" stripe v-loading="loadingCred">
          <el-table-column prop="name" label="名称" min-width="120" />
          <el-table-column prop="description" label="备注" min-width="160" />
          <el-table-column label="AI 读取" width="80">
            <template #default="{ row }">{{ row.ai_readable ? '允许' : '关闭' }}</template>
          </el-table-column>
          <el-table-column label="默认" width="80">
            <template #default="{ row }">
              <el-tag v-if="row.is_default" size="small" type="warning" effect="plain">默认</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="130" fixed="right">
            <template #default="{ row }">
              <el-button link type="primary" @click="openEditCredential(row)">编辑</el-button>
              <el-button link type="danger" @click="removeCredential(row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
        <el-empty v-if="!credentials.length && !loadingCred" description="暂未为下级配置该类凭证" :image-size="56" />
      </el-tab-pane>

      <el-tab-pane label="MCP 配置" name="mcps">
        <div class="toolbar">
          <div class="grow"></div>
          <el-button type="primary" size="small" @click="openCreateMcp">新增 MCP</el-button>
        </div>
        <el-table :data="mcps" size="small" stripe v-loading="loadingMcp">
          <el-table-column prop="name" label="名称" min-width="120" />
          <el-table-column label="类型" width="80">
            <template #default="{ row }">{{ row.mcp_type === 'stdio' ? 'stdio' : 'HTTP' }}</template>
          </el-table-column>
          <el-table-column label="地址 / 命令" min-width="220">
            <template #default="{ row }">
              <template v-if="row.mcp_type === 'http'">{{ row.url }}</template>
              <template v-else>{{ row.command }} {{ (row.args || []).join(' ') }}</template>
            </template>
          </el-table-column>
          <el-table-column label="启用" width="70">
            <template #default="{ row }">{{ row.is_active ? '是' : '否' }}</template>
          </el-table-column>
          <el-table-column label="操作" width="130" fixed="right">
            <template #default="{ row }">
              <el-button link type="primary" @click="openEditMcp(row)">编辑</el-button>
              <el-button link type="danger" @click="removeMcp(row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
        <el-empty v-if="!mcps.length && !loadingMcp" description="暂未为下级配置 MCP" :image-size="56" />
      </el-tab-pane>
    </el-tabs>

    <el-dialog v-model="credDialog" :title="credEditing ? '编辑凭证配置' : '新增凭证配置'" :width="isMobile ? '94%' : '680px'" append-to-body>
      <el-form label-position="top">
        <div class="form-grid">
          <el-form-item label="名称"><el-input v-model="credForm.name" maxlength="100" /></el-form-item>
          <el-form-item label="备注（选填）"><el-input v-model="credForm.description" maxlength="500" /></el-form-item>
        </div>
        <div class="form-grid">
          <el-form-item label="允许 AI 读取选择"><el-switch v-model="credForm.ai_readable" /></el-form-item>
          <el-form-item label="设为下级默认配置"><el-switch v-model="credForm.set_default" /></el-form-item>
        </div>
        <template v-if="credCategory === 'email'">
          <div class="form-grid">
            <el-form-item label="SMTP 服务器"><el-input v-model="credForm.smtp_host" /></el-form-item>
            <el-form-item label="SMTP 端口"><el-input-number v-model="credForm.smtp_port" :min="1" :max="65535" /></el-form-item>
            <el-form-item label="邮箱账号"><el-input v-model="credForm.host_user" /></el-form-item>
            <el-form-item label="授权码 / 密码"><el-input v-model="credForm.password" type="password" show-password /></el-form-item>
            <el-form-item label="IMAP 服务器"><el-input v-model="credForm.imap_host" /></el-form-item>
            <el-form-item label="IMAP 端口"><el-input-number v-model="credForm.imap_port" :min="1" :max="65535" /></el-form-item>
            <el-form-item label="发件地址"><el-input v-model="credForm.from_address" /></el-form-item>
            <el-form-item label="发件人名称"><el-input v-model="credForm.from_name" /></el-form-item>
            <el-form-item label="启用 TLS"><el-switch v-model="credForm.use_tls" /></el-form-item>
          </div>
        </template>
        <template v-else-if="credCategory === 'db'">
          <div class="form-grid">
            <el-form-item label="数据库类型">
              <el-select v-model="credForm.db_type" style="width: 100%">
                <el-option label="PostgreSQL" value="postgresql" />
                <el-option label="MySQL" value="mysql" />
                <el-option label="MongoDB" value="mongodb" />
                <el-option label="SQLite" value="sqlite" />
              </el-select>
            </el-form-item>
            <el-form-item v-if="credForm.db_type !== 'sqlite'" label="主机"><el-input v-model="credForm.host" /></el-form-item>
            <el-form-item v-if="credForm.db_type !== 'sqlite'" label="端口"><el-input-number v-model="credForm.port" :min="0" :max="65535" /></el-form-item>
            <el-form-item v-if="credForm.db_type !== 'sqlite'" label="账号"><el-input v-model="credForm.user" /></el-form-item>
            <el-form-item v-if="credForm.db_type !== 'sqlite'" label="密码"><el-input v-model="credForm.password" type="password" show-password /></el-form-item>
            <el-form-item v-if="credForm.db_type !== 'sqlite'" label="数据库名"><el-input v-model="credForm.database" /></el-form-item>
            <el-form-item v-if="credForm.db_type === 'sqlite'" label="SQLite 文件"><el-input v-model="credForm.path" /></el-form-item>
            <el-form-item v-if="credForm.db_type === 'sqlite'" label="SQLite 文件夹"><el-input v-model="credForm.dir" /></el-form-item>
          </div>
        </template>
        <template v-else>
          <div class="form-grid">
            <el-form-item label="服务商"><el-input v-model="credForm.provider" /></el-form-item>
            <el-form-item label="模型"><el-input v-model="credForm.model" /></el-form-item>
            <el-form-item label="API 地址"><el-input v-model="credForm.base_url" /></el-form-item>
            <el-form-item label="API Key"><el-input v-model="credForm.api_key" type="password" show-password /></el-form-item>
            <el-form-item label="维度"><el-input-number v-model="credForm.dimensions" :min="0" /></el-form-item>
          </div>
        </template>
      </el-form>
      <template #footer>
        <el-button @click="credDialog = false">取消</el-button>
        <el-button type="primary" :loading="savingCred" @click="saveCredential">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="mcpDialog" :title="mcpEditing ? '编辑 MCP' : '新增 MCP'" :width="isMobile ? '94%' : '600px'" append-to-body>
      <el-form :model="mcpForm" label-position="top">
        <el-form-item label="名称"><el-input v-model="mcpForm.name" /></el-form-item>
        <el-form-item label="类型">
          <el-radio-group v-model="mcpForm.mcp_type">
            <el-radio value="http">HTTP</el-radio>
            <el-radio value="stdio">stdio</el-radio>
          </el-radio-group>
        </el-form-item>
        <template v-if="mcpForm.mcp_type === 'http'">
          <el-form-item label="URL"><el-input v-model="mcpForm.url" placeholder="https://..." /></el-form-item>
          <el-form-item label="请求头 / 密钥">
            <div class="kv-list">
              <div v-for="(item, index) in mcpForm.headers" :key="index" class="kv-row">
                <el-input v-model="item.key" placeholder="Header 名" />
                <el-input v-model="item.value" placeholder="Header 值" />
                <el-button link type="danger" @click="mcpForm.headers.splice(index, 1)">删除</el-button>
              </div>
              <el-button link type="primary" @click="mcpForm.headers.push({ key: '', value: '' })">添加请求头</el-button>
            </div>
          </el-form-item>
        </template>
        <template v-else>
          <el-form-item label="Command"><el-input v-model="mcpForm.command" /></el-form-item>
          <el-form-item label="Args">
            <div class="kv-list">
              <div v-for="(_, index) in mcpForm.args" :key="index" class="kv-row">
                <el-input v-model="mcpForm.args[index]" />
                <el-button link type="danger" @click="mcpForm.args.splice(index, 1)">删除</el-button>
              </div>
              <el-button link type="primary" @click="mcpForm.args.push('')">添加参数</el-button>
            </div>
          </el-form-item>
          <el-form-item label="环境变量">
            <div class="kv-list">
              <div v-for="(item, index) in mcpForm.env" :key="index" class="kv-row">
                <el-input v-model="item.key" placeholder="变量名" />
                <el-input v-model="item.value" placeholder="变量值" />
                <el-button link type="danger" @click="mcpForm.env.splice(index, 1)">删除</el-button>
              </div>
              <el-button link type="primary" @click="mcpForm.env.push({ key: '', value: '' })">添加环境变量</el-button>
            </div>
          </el-form-item>
        </template>
        <el-form-item label="启用"><el-switch v-model="mcpForm.is_active" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="mcpDialog = false">取消</el-button>
        <el-button type="primary" :loading="savingMcp" @click="saveMcp">保存</el-button>
      </template>
    </el-dialog>
  </el-dialog>
</template>

<script setup>
import { reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '../utils/api'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  target: { type: Object, default: null }
})
const emit = defineEmits(['update:modelValue'])
const isMobile = ref(window.innerWidth < 768)
const activeTab = ref('credentials')
const credCategory = ref('email')
const credentials = ref([])
const mcps = ref([])
const loadingCred = ref(false)
const loadingMcp = ref(false)
const credDialog = ref(false)
const credEditing = ref(false)
const savingCred = ref(false)
const mcpDialog = ref(false)
const mcpEditing = ref(false)
const savingMcp = ref(false)
const credForm = reactive(emptyCredConfig())
const mcpForm = reactive(emptyMcpForm())

function emptyCredConfig() {
  return {
    smtp_host: '', smtp_port: 465, host_user: '', password: '', imap_host: '', imap_port: 993,
    from_address: '', from_name: 'MX_Agent', use_tls: true,
    db_type: 'postgresql', host: '', port: 0, user: '', database: '', path: '', dir: '',
    provider: '', model: '', base_url: '', api_key: '', dimensions: 0
  }
}
function emptyCred() {
  return { id: '', name: '', description: '', ai_readable: true, set_default: false, ...emptyCredConfig() }
}
function emptyMcpForm() {
  return {
    id: '', name: '', mcp_type: 'http', url: '', headers: [{ key: '', value: '' }],
    command: '', args: [''], env: [{ key: '', value: '' }], is_active: true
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

async function loadCredentials() {
  if (!props.target?.id) return
  loadingCred.value = true
  try {
    credentials.value = await api.get(`/tools/team/${props.target.id}/credential-profiles`, {
      params: { category: credCategory.value }
    })
  } catch { /* ignore */ } finally { loadingCred.value = false }
}
async function loadMcps() {
  if (!props.target?.id) return
  loadingMcp.value = true
  try { mcps.value = await api.get(`/tools/team/${props.target.id}/mcps`) } catch { /* ignore */ } finally { loadingMcp.value = false }
}

watch(
  () => [props.modelValue, props.target?.id],
  ([visible]) => {
    if (!visible || !props.target?.id) return
    activeTab.value = 'credentials'
    loadCredentials()
    loadMcps()
  }
)

function openCreateCredential() {
  credEditing.value = false
  Object.assign(credForm, emptyCred())
  Object.assign(credForm, emptyCredConfig())
  credDialog.value = true
}
function openEditCredential(row) {
  credEditing.value = true
  Object.assign(credForm, emptyCred(), row.config || {})
  Object.assign(credForm, {
    id: row.id, name: row.name, description: row.description || '',
    ai_readable: row.ai_readable !== false, set_default: Boolean(row.is_default)
  })
  credDialog.value = true
}
function credPayload() {
  if (credCategory.value === 'email') {
    return {
      smtp_host: credForm.smtp_host, smtp_port: credForm.smtp_port, host_user: credForm.host_user,
      password: credForm.password, imap_host: credForm.imap_host, imap_port: credForm.imap_port,
      from_address: credForm.from_address, from_name: credForm.from_name, use_tls: credForm.use_tls
    }
  }
  if (credCategory.value === 'db') {
    return {
      db_type: credForm.db_type, host: credForm.host, port: credForm.port, user: credForm.user,
      password: credForm.password, database: credForm.database, path: credForm.path, dir: credForm.dir
    }
  }
  return {
    provider: credForm.provider, model: credForm.model, base_url: credForm.base_url,
    api_key: credForm.api_key, dimensions: credForm.dimensions
  }
}
async function saveCredential() {
  if (!String(credForm.name || '').trim()) { ElMessage.warning('请填写凭证配置名称'); return }
  savingCred.value = true
  try {
    await api.post(`/tools/team/${props.target.id}/credential-profiles`, {
      id: credForm.id || '', category: credCategory.value,
      name: String(credForm.name || '').trim(), description: String(credForm.description || '').trim(),
      ai_readable: Boolean(credForm.ai_readable), set_default: Boolean(credForm.set_default),
      config: credPayload()
    })
    ElMessage.success('下级凭证配置已保存')
    credDialog.value = false
    await loadCredentials()
  } catch { /* ignore */ } finally { savingCred.value = false }
}
async function removeCredential(row) {
  try { await ElMessageBox.confirm(`确定删除「${row.name}」吗？`, '删除确认', { type: 'warning' }) } catch { return }
  try {
    await api.delete(`/tools/team/${props.target.id}/credential-profiles/${row.id}`)
    ElMessage.success('已删除')
    await loadCredentials()
  } catch { /* ignore */ }
}

function openCreateMcp() {
  mcpEditing.value = false
  Object.assign(mcpForm, emptyMcpForm())
  mcpDialog.value = true
}
function openEditMcp(row) {
  mcpEditing.value = true
  Object.assign(mcpForm, {
    id: row.id, name: row.name, mcp_type: row.mcp_type === 'stdio' ? 'stdio' : 'http',
    url: row.url || '', headers: toPairs(row.headers), command: row.command || '',
    args: Array.isArray(row.args) && row.args.length ? row.args.map(String) : [''],
    env: toPairs(row.env), is_active: Boolean(row.is_active)
  })
  mcpDialog.value = true
}
async function saveMcp() {
  savingMcp.value = true
  try {
    const body = {
      id: mcpForm.id || undefined, name: mcpForm.name, mcp_type: mcpForm.mcp_type,
      is_active: mcpForm.is_active
    }
    if (mcpForm.mcp_type === 'http') {
      Object.assign(body, { url: mcpForm.url, headers: fromPairs(mcpForm.headers), command: '', args: [], env: {} })
    } else {
      Object.assign(body, {
        url: '', headers: {}, command: mcpForm.command,
        args: (mcpForm.args || []).filter((item) => item !== ''), env: fromPairs(mcpForm.env)
      })
    }
    await api.post(`/tools/team/${props.target.id}/mcps`, body)
    ElMessage.success('下级 MCP 已保存')
    mcpDialog.value = false
    await loadMcps()
  } catch { /* ignore */ } finally { savingMcp.value = false }
}
async function removeMcp(row) {
  try { await ElMessageBox.confirm(`确定删除 MCP「${row.name}」吗？`, '删除确认', { type: 'warning' }) } catch { return }
  try {
    await api.delete(`/tools/team/${props.target.id}/mcps/${row.id}`)
    ElMessage.success('已删除')
    await loadMcps()
  } catch { /* ignore */ }
}
</script>

<style scoped>
.tip { margin-bottom: 12px; }
.toolbar { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; }
.grow { flex: 1; }
.form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 0 16px; }
.kv-list { display: flex; flex-direction: column; gap: 6px; width: 100%; }
.kv-row { display: flex; gap: 8px; align-items: center; }
</style>
