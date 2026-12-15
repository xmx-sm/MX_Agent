<template>
  <div class="page">
    <h2 class="page-title">A2A 协作</h2>
    <p class="page-desc">
      局域网内 Agent 互联：对方用 X-Api-Key 调用本机智能体；出站调用会复用本机与对方的 Agent 配置。
    </p>

    <div class="panel" v-loading="loading">
      <div class="toolbar">
        <div class="grow"></div>
        <el-button type="primary" :icon="Plus" @click="openCreate">添加伙伴</el-button>
        <el-button :icon="Refresh" @click="load">刷新</el-button>
      </div>
      <el-table :data="peers" size="small" stripe>
        <el-table-column prop="name" label="名称" min-width="130" />
        <el-table-column label="来源" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="row.source === 'ai' ? 'warning' : 'info'" effect="plain">
              {{ row.source === 'ai' ? 'AI 创建' : '手动创建' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="direction" label="方向" width="90" />
        <el-table-column prop="endpoint" label="Endpoint" min-width="200" show-overflow-tooltip />
        <el-table-column label="工具" min-width="120">
          <template #default="{ row }">
            <template v-if="!row.allow_tools">纯对话</template>
            <template v-else-if="row.allowed_tools && row.allowed_tools.length">
              已收窄（{{ row.allowed_tools.length }} 项）
            </template>
            <template v-else>允许全部已授权工具</template>
          </template>
        </el-table-column>
        <el-table-column label="每日上限" width="90">
          <template #default="{ row }">{{ row.max_calls_per_day ? row.max_calls_per_day : '不限' }}</template>
        </el-table-column>
        <el-table-column label="状态" width="80">
          <template #default="{ row }">
            <el-tag size="small" :type="row.is_active ? 'success' : 'info'">
              {{ row.is_active ? '启用' : '停用' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="180" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openEdit(row)">编辑</el-button>
            <el-button link type="primary" :loading="testingId === row.id" @click="testPeer(row)">测试</el-button>
            <el-button link type="danger" @click="remove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!peers.length && !loading" description="还没有 A2A 伙伴" :image-size="70" />
    </div>

    <div class="panel" style="margin-top: 16px">
      <div class="section-head">
        <h3 class="section-title">协作记忆（会话记录）</h3>
        <el-button size="small" @click="openAllSessions">全部 A2A 会话</el-button>
      </div>
      <el-table :data="sessions" size="small" stripe>
        <el-table-column prop="peer_name" label="伙伴" width="120" />
        <el-table-column prop="session_hint" label="远端会话" width="150" />
        <el-table-column prop="conversation_title" label="本机会话" min-width="180" show-overflow-tooltip />
        <el-table-column prop="last_reply" label="最近回复" min-width="220" show-overflow-tooltip />
        <el-table-column prop="created_at" label="创建时间" width="175" />
        <el-table-column label="操作" width="110">
          <template #default="{ row }">
            <el-button link type="primary" @click="openSession(row)">打开</el-button>
            <el-button link type="danger" @click="forgetSession(row)">清除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!sessions.length" description="暂无协作记忆" :image-size="60" />
    </div>

    <div class="panel" style="margin-top: 16px">
      <h3 class="section-title">调用留痕</h3>
      <el-table :data="invocations" size="small" stripe>
        <el-table-column prop="peer_name" label="伙伴" width="120" />
        <el-table-column prop="direction" label="方向" width="70" />
        <el-table-column prop="status" label="状态" width="80" />
        <el-table-column prop="prompt" label="请求" min-width="180" show-overflow-tooltip />
        <el-table-column prop="response" label="回复" min-width="220" show-overflow-tooltip />
        <el-table-column prop="elapsed_ms" label="耗时(ms)" width="90" />
        <el-table-column prop="created_at" label="时间" width="175" />
      </el-table>
      <el-empty v-if="!invocations.length" description="暂无调用" :image-size="60" />
    </div>

    <el-dialog v-model="dialog" :title="form.id ? '编辑伙伴' : '添加伙伴'" :width="isMobile ? '94%' : '720px'">
      <el-form :model="form" label-position="top">
        <div class="grid">
          <el-form-item label="名称"><el-input v-model="form.name" /></el-form-item>
          <el-form-item label="方向">
            <el-select v-model="form.direction" style="width: 100%">
              <el-option label="出站：我调用对方" value="outbound" />
              <el-option label="入站：对方调用我" value="inbound" />
              <el-option label="双向" value="both" />
            </el-select>
          </el-form-item>
        </div>
        <el-form-item label="描述"><el-input v-model="form.description" /></el-form-item>
        <el-form-item label="Endpoint（站点根地址，不带 /a2a）">
          <el-input v-model="form.endpoint" placeholder="https://agent.example.com 或 http://192.168.1.20:8000" />
        </el-form-item>
        <div class="grid">
          <el-form-item label="对方智能体名（出站可填）">
            <el-input v-model="form.remote_name" placeholder="留空使用伙伴名称" />
          </el-form-item>
          <el-form-item label="协议">
            <el-select v-model="form.protocol" style="width: 100%">
              <el-option label="标准 A2A 1.0（Agent Card + JSON-RPC）" value="standard" />
              <el-option label="A2A Lite（旧版兼容）" value="lite" />
            </el-select>
          </el-form-item>
        </div>
        <el-form-item v-if="form.protocol === 'lite'" label="非标准协议字典（可选 JSON）">
          <el-input
            v-model="form.protocol_config_text"
            type="textarea"
            :rows="7"
            placeholder='留空使用默认：{"method":"POST","path":"/a2a/invoke","headers":{},"body":{"agent_name":"{remote_name}","message":"{message}","session_hint":"{session_hint}"},"response_content_path":"data.content","response_conversation_path":"data.conversation_id"}'
          />
        </el-form-item>
        <div class="grid">
          <el-form-item label="每日调用上限（0 = 不限制）">
            <el-input-number v-model="form.max_calls_per_day" :min="0" :max="10000" />
          </el-form-item>
          <el-form-item label="超时（秒）">
            <el-input-number v-model="form.timeout_seconds" :min="5" :max="300" />
          </el-form-item>
          <el-form-item label="允许对方使用工具">
            <el-switch v-model="form.allow_tools" />
          </el-form-item>
          <el-form-item label="启用">
            <el-switch v-model="form.is_active" />
          </el-form-item>
        </div>

        <el-form-item v-if="form.allow_tools" label="可用工具（可收窄；不勾选表示允许该用户全部已启用工具）">
          <div class="tool-picker">
            <div class="tool-picker-head">
              <span class="muted">
                当前：{{ form.allowed_tools.length ? `仅允许所选 ${form.allowed_tools.length} 项` : '全部已授权工具' }}
              </span>
              <el-button link type="primary" @click="form.allowed_tools = []">恢复全部</el-button>
            </div>
            <div v-for="group in availableToolGroups" :key="group.name" class="tool-group-box">
              <el-checkbox
                :model-value="groupChecked(group)"
                :indeterminate="groupIndeterminate(group)"
                @change="(checked) => toggleGroup(group, checked)"
              >
                <b>{{ group.label }}</b>
              </el-checkbox>
              <div class="tool-items">
                <el-checkbox
                  v-for="tool in enabledTools(group)"
                  :key="tool.name"
                  :model-value="form.allowed_tools.includes(toolKey(group, tool))"
                  @change="(checked) => toggleTool(toolKey(group, tool), checked)"
                >
                  {{ tool.label }}
                </el-checkbox>
              </div>
            </div>
            <el-empty v-if="!availableToolGroups.length" description="当前没有已启用的工具" :image-size="50" />
          </div>
        </el-form-item>

        <template v-if="form.id">
          <el-divider content-position="left">入站 API Key（自动生成，可多次查看）</el-divider>
          <el-form-item label="X-Api-Key">
            <div class="key-row">
              <el-input v-model="peerKey" readonly placeholder="加载中…" />
              <el-button type="primary" plain :disabled="!peerKey" @click="copyText(peerKey, 'API Key 已复制')">复制 Key</el-button>
              <el-button type="warning" plain @click="rotateKey">重置密钥</el-button>
            </div>
          </el-form-item>

          <el-form-item label="发给其他 AI 的接入说明">
            <div class="guide-box">
              <el-input v-model="accessGuide" type="textarea" :rows="12" readonly />
              <div class="guide-actions">
                <el-button type="primary" :disabled="!accessGuide" @click="copyText(accessGuide, '接入说明已复制，可直接发给其他 AI')">
                  一键复制接入说明
                </el-button>
              </div>
            </div>
          </el-form-item>
        </template>
      </el-form>
      <template #footer>
        <el-button @click="dialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Refresh } from '@element-plus/icons-vue'
import { useRouter } from 'vue-router'
import api from '../utils/api'

const isMobile = ref(window.innerWidth < 768)
const loading = ref(false)
const saving = ref(false)
const testingId = ref('')
const peers = ref([])
const invocations = ref([])
const sessions = ref([])
const toolView = ref({ groups: [] })
const peerKey = ref('')
const router = useRouter()
const dialog = ref(false)
const form = reactive({
  id: '', name: '', description: '', endpoint: '', api_key: '', remote_name: '',
  direction: 'outbound', protocol: 'lite', protocol_config_text: '', allow_tools: false,
  allowed_tools: [], max_calls_per_day: 50, timeout_seconds: 120, is_active: true
})

const availableToolGroups = computed(() =>
  (toolView.value.groups || []).filter((g) => (g.tools || []).some((t) => t.enabled))
)

function enabledTools(group) {
  return (group.tools || []).filter((t) => t.enabled)
}

function toolKey(group, tool) {
  return `${group.name}:${tool.name}`
}

function groupChecked(group) {
  const tools = enabledTools(group)
  return tools.length > 0 && tools.every((t) => form.allowed_tools.includes(toolKey(group, t)))
}

function groupIndeterminate(group) {
  const tools = enabledTools(group)
  const count = tools.filter((t) => form.allowed_tools.includes(toolKey(group, t))).length
  return count > 0 && count < tools.length
}

function toggleGroup(group, checked) {
  const names = enabledTools(group).map((t) => toolKey(group, t))
  const set = new Set(form.allowed_tools)
  names.forEach((name) => (checked ? set.add(name) : set.delete(name)))
  form.allowed_tools = [...set]
}

function toggleTool(key, checked) {
  const set = new Set(form.allowed_tools)
  if (checked) set.add(key)
  else set.delete(key)
  form.allowed_tools = [...set]
}

function resetForm() {
  Object.assign(form, {
    id: '', name: '', description: '', endpoint: '', api_key: '', remote_name: '',
    direction: 'outbound', protocol: 'lite', protocol_config_text: '', allow_tools: false,
    allowed_tools: [], max_calls_per_day: 50, timeout_seconds: 120, is_active: true
  })
  peerKey.value = ''
}

function apiBaseUrl() {
  const raw = import.meta.env.VITE_API_BASE || `${import.meta.env.BASE_URL || '/'}api`
  if (/^https?:\/\//i.test(raw)) return raw.replace(/\/$/, '')
  const path = raw.startsWith('/') ? raw : `/${raw}`
  return `${window.location.origin}${path}`.replace(/\/$/, '')
}

const accessGuide = computed(() => {
  if (!form.id || !peerKey.value) return ''
  const root = apiBaseUrl()
  const agentsUrl = `${root}/a2a/agents`
  const invokeUrl = `${root}/a2a/invoke`
  const name = form.name || '<伙伴名称>'
  const quota = form.max_calls_per_day ? `${form.max_calls_per_day} 次/天` : '不限制'
  const toolMode = !form.allow_tools
    ? '纯对话（不启用工具）'
    : form.allowed_tools.length
      ? `仅允许指定工具（${form.allowed_tools.join(', ')}）`
      : '允许全部已授权工具'
  return `你是外部 AI，请通过 A2A 调用智能体「${name}」。

【接入参数】
API 基址：${root}
Agent 名称：${name}
鉴权请求头：X-Api-Key: ${peerKey.value}
每日调用上限：${quota}
工具权限：${toolMode}

【1. 查看可用智能体】
curl -H "X-Api-Key: ${peerKey.value}" \\
  "${agentsUrl}"

【2. 发起调用（A2A Lite）】
curl -X POST "${invokeUrl}" \\
  -H "Content-Type: application/json" \\
  -H "X-Api-Key: ${peerKey.value}" \\
  -d '{"agent_name":"${name}","message":"你好，请介绍一下你能做什么","session_hint":"my-ai-session-001"}'
返回的 data.content 为回复内容，data.conversation_id 为平台会话 ID。

【3. 多轮对话说明】
保持同一个 session_hint 再次调用 /a2a/invoke，即可延续同一段上下文；更换 session_hint 会开启新的会话。建议为每个独立任务使用不同的 session_hint，并在同一任务的多轮请求中复用。

【4. 标准 A2A（如已开启）】
Agent Card：${root}/.well-known/agent-card.json
JSON-RPC：${root}/a2a
同样在请求头携带 X-Api-Key。`
})

async function copyText(text, successMessage = '已复制') {
  const value = String(text || '')
  if (!value) return
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(value)
    } else {
      const el = document.createElement('textarea')
      el.value = value
      el.style.position = 'fixed'
      el.style.opacity = '0'
      document.body.appendChild(el)
      el.select()
      document.execCommand('copy')
      document.body.removeChild(el)
    }
    ElMessage.success(successMessage)
  } catch {
    ElMessage.error('复制失败，请手动选择复制')
  }
}

async function loadKey(peerId) {
  peerKey.value = ''
  try {
    const data = await api.get(`/agent/a2a/peers/${peerId}/key`)
    peerKey.value = data.api_key || ''
  } catch {
    /* ignore */
  }
}

async function load() {
  loading.value = true
  try {
    const [peerList, invocationList, sessionList, tools] = await Promise.all([
      api.get('/agent/a2a/peers'),
      api.get('/agent/a2a/invocations'),
      api.get('/agent/a2a/sessions'),
      api.get('/tools/mine').catch(() => ({ groups: [] }))
    ])
    peers.value = peerList
    invocations.value = invocationList
    sessions.value = sessionList
    toolView.value = tools || { groups: [] }
  } catch {
    /* ignore */
  } finally {
    loading.value = false
  }
}

function openCreate() {
  resetForm()
  dialog.value = true
}

function openEdit(row) {
  Object.assign(form, {
    ...row,
    api_key: '',
    protocol_config_text: row.protocol_config && Object.keys(row.protocol_config).length
      ? JSON.stringify(row.protocol_config, null, 2)
      : '',
    allowed_tools: Array.isArray(row.allowed_tools) ? [...row.allowed_tools] : [],
    max_calls_per_day: row.max_calls_per_day ?? 50,
    timeout_seconds: row.timeout_seconds || 120
  })
  peerKey.value = ''
  dialog.value = true
  if (row.id) loadKey(row.id)
}

async function save() {
  if (!form.name.trim()) return ElMessage.error('名称不能为空')
  let protocolConfig = {}
  if (form.protocol_config_text.trim()) {
    try {
      protocolConfig = JSON.parse(form.protocol_config_text)
      if (!protocolConfig || typeof protocolConfig !== 'object' || Array.isArray(protocolConfig)) {
        throw new Error('必须是 JSON 对象')
      }
    } catch (err) {
      return ElMessage.error(`协议字典不是合法 JSON 对象：${err.message || err}`)
    }
  }
  saving.value = true
  try {
    const isCreate = !form.id
    const { protocol_config_text, api_key, ...payload } = form
    const data = await api.post('/agent/a2a/peers', {
      ...payload,
      protocol_config: protocolConfig
    })
    dialog.value = false
    await load()
    if (isCreate && data?.id) {
      const row = peers.value.find((item) => item.id === data.id)
      if (row) openEdit(row)
      ElMessage.success('已创建，密钥已自动生成')
    } else {
      ElMessage.success('已保存')
    }
  } catch {
    /* ignore */
  } finally {
    saving.value = false
  }
}

async function remove(row) {
  try {
    await ElMessageBox.confirm(`删除伙伴「${row.name}」？`, '删除确认', { type: 'warning' })
  } catch {
    return
  }
  try {
    await api.delete(`/agent/a2a/peers/${row.id}`)
    ElMessage.success('已删除')
    await load()
  } catch {
    /* ignore */
  }
}

async function rotateKey() {
  if (!form.id) return
  try {
    await ElMessageBox.confirm('重置后旧 Key 立即失效，确定？', '重置密钥', { type: 'warning' })
  } catch {
    return
  }
  try {
    const data = await api.post(`/agent/a2a/peers/${form.id}/rotate`)
    peerKey.value = data.api_key || ''
    ElMessage.success('密钥已重置')
    await load()
  } catch {
    /* ignore */
  }
}

async function testPeer(row) {
  testingId.value = row.id
  try {
    const data = await api.post(`/agent/a2a/peers/${row.id}/test`)
    ElMessage.success(`连接成功：${data.response?.data?.name || row.name}`)
  } catch {
    /* ignore */
  } finally {
    testingId.value = ''
  }
}

function openSession(row) {
  if (row.conversation_id) router.push({ path: '/chat', query: { conversation: row.conversation_id, origin: 'a2a' } })
}

function openAllSessions() {
  router.push({ path: '/chat', query: { origin: 'a2a' } })
}

async function forgetSession(row) {
  try {
    await ElMessageBox.confirm('清除后，下一次调用会开启新的远端上下文；历史会话仍保留。', '清除协作记忆', { type: 'warning' })
  } catch {
    return
  }
  try {
    await api.delete(`/agent/a2a/sessions/${row.id}`)
    ElMessage.success('已清除')
    await load()
  } catch {
    /* ignore */
  }
}

onMounted(load)
</script>

<style scoped>
.toolbar { display: flex; gap: 10px; align-items: center; margin-bottom: 12px; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 0 18px; }
.section-title { margin: 0 0 12px; font-size: 15px; }
.section-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; }
.section-head .section-title { margin: 0; }
.tool-picker { width: 100%; border: 1px solid var(--app-border); border-radius: 10px; padding: 12px; }
.tool-picker-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; }
.tool-group-box { padding: 8px 0; border-top: 1px dashed var(--app-border); }
.tool-items { display: flex; flex-wrap: wrap; gap: 6px 16px; padding: 6px 0 0 22px; }
.key-row, .guide-actions { display: flex; gap: 8px; align-items: center; width: 100%; }
.guide-box { width: 100%; display: flex; flex-direction: column; gap: 8px; }
.guide-actions { justify-content: flex-end; }
.muted { color: var(--el-text-color-secondary); font-size: 12px; }
</style>
