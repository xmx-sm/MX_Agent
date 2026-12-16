<template>
  <div class="page">
    <h2 class="page-title">工具配置</h2>
    <p class="page-desc">统一管理邮箱、数据库、Embedding、工作区、Skills、MCP、子智能体与超级智能体</p>

    <el-tabs v-model="activeTab" @tab-change="load">
      <el-tab-pane label="邮箱" name="email">
        <div class="panel" v-loading="loading">
          <el-alert
            v-if="view.source === 'ai'"
            type="warning"
            :closable="false"
            show-icon
            class="ai-notice"
            title="当前工具配置最近由 AI 修改，请确认服务器、账号与密钥是否正确。"
          />
          <div class="credential-bar">
            <div class="credential-bar-head">
              <b>我的{{ categoryLabel(activeTab) }}凭证配置</b>
              <el-button size="small" @click="newProfile">+ 新建配置</el-button>
            </div>
            <div class="credential-bar-row">
              <el-select
                v-model="selectedProfileId"
                placeholder="选择已有凭证配置"
                style="flex: 1; min-width: 180px"
                :disabled="loading"
                @change="onProfileSelect"
              >
                <el-option label="使用系统默认" value="" />
                <el-option-group v-if="systemProfiles.length" label="系统默认凭证（超管配置，可自行选择使用）">
                  <el-option
                    v-for="item in systemProfiles"
                    :key="item.id"
                    :label="profileOptionLabel(item, true)"
                    :value="item.id"
                  />
                </el-option-group>
                <el-option-group label="我的 / 上级分配凭证">
                  <el-option
                    v-for="item in profiles"
                    :key="item.id"
                    :label="profileOptionLabel(item, false)"
                    :value="item.id"
                  />
                </el-option-group>
              </el-select>
              <el-input
                v-if="!useDefault && !selectedIsSystem"
                v-model="profileName"
                placeholder="配置名称，如 邮箱1"
                maxlength="100"
                style="width: 170px"
              />
              <el-input
                v-if="!useDefault && !selectedIsSystem"
                v-model="profileDescription"
                placeholder="备注（选填，供 AI/自己识别用途）"
                maxlength="500"
                style="width: 220px"
              />
              <div v-if="!useDefault && !selectedIsSystem" class="ai-readable-switch">
                <span class="muted">允许 AI 读取</span>
                <el-switch v-model="aiReadable" />
              </div>
              <el-button v-if="selectedProfileId && !selectedIsSystem" size="small" type="danger" plain @click="removeProfile">删除当前配置</el-button>
            </div>
            <p class="muted credential-tip">
              可添加多份个人凭证配置（备注选填）；上级分配的凭证和超管配置的系统默认证凭也会出现在上方下拉中，由你自行选择是否使用；「允许 AI 读取」开启后 AI 可在工具调用时按名称或备注选择该配置。
            </p>
          </div>

          <el-radio-group v-model="useDefault" class="mode-switch">
            <el-radio-button :value="true">使用系统默认</el-radio-button>
            <el-radio-button :value="false">自定义配置</el-radio-button>
          </el-radio-group>

          <el-alert
            v-if="selectedIsSystem && !useDefault"
            type="info"
            :closable="false"
            show-icon
            class="sys-profile-note"
            title="当前选用的是系统默认凭证（由超管配置），仅可选择使用，不能在此修改；如需自定义请新建个人配置。"
          />

          <div v-if="useDefault" class="system-info">
            <div class="info-grid">
              <div><span class="muted">SMTP</span><b>{{ view.system.smtp_host || '未配置' }}</b></div>
              <div><span class="muted">账号</span><b>{{ view.system.host_user || '未配置' }}</b></div>
              <div><span class="muted">密码</span><b>{{ view.system.password || '未配置' }}</b></div>
              <div><span class="muted">IMAP</span><b>{{ view.system.imap_host || '未配置' }}</b></div>
            </div>
          </div>

          <el-form v-else :disabled="selectedIsSystem" label-position="top">
            <div class="form-grid">
              <el-form-item label="SMTP 服务器"><el-input v-model="form.smtp_host" placeholder="smtp.example.com" /></el-form-item>
              <el-form-item label="SMTP 端口"><el-input-number v-model="form.smtp_port" :min="1" :max="65535" /></el-form-item>
              <el-form-item label="邮箱账号"><el-input v-model="form.host_user" placeholder="name@example.com" /></el-form-item>
              <el-form-item label="授权码 / 密码"><el-input v-model="form.password" type="password" show-password /></el-form-item>
              <el-form-item label="IMAP 服务器"><el-input v-model="form.imap_host" placeholder="imap.example.com" /></el-form-item>
              <el-form-item label="IMAP 端口"><el-input-number v-model="form.imap_port" :min="1" :max="65535" /></el-form-item>
              <el-form-item label="发件地址"><el-input v-model="form.from_address" placeholder="留空使用邮箱账号" /></el-form-item>
              <el-form-item label="发件人名称"><el-input v-model="form.from_name" /></el-form-item>
              <el-form-item label="启用 TLS"><el-switch v-model="form.use_tls" /></el-form-item>
            </div>
          </el-form>

          <div class="save-bar">
            <el-button :loading="testing" @click="test">测试连接</el-button>
            <el-button @click="reset" :loading="resetting">恢复系统默认</el-button>
            <el-button type="primary" :loading="saving" @click="save">保存</el-button>
          </div>
        </div>
      </el-tab-pane>

      <el-tab-pane label="数据库" name="db">
        <div class="panel" v-loading="loading">
          <el-alert
            v-if="view.source === 'ai'"
            type="warning"
            :closable="false"
            show-icon
            class="ai-notice"
            title="当前工具配置最近由 AI 修改，请确认服务器、账号与密钥是否正确。"
          />
          <div class="credential-bar">
            <div class="credential-bar-head">
              <b>我的{{ categoryLabel(activeTab) }}凭证配置</b>
              <el-button size="small" @click="newProfile">+ 新建配置</el-button>
            </div>
            <div class="credential-bar-row">
              <el-select
                v-model="selectedProfileId"
                placeholder="选择已有凭证配置"
                style="flex: 1; min-width: 180px"
                :disabled="loading"
                @change="onProfileSelect"
              >
                <el-option label="使用系统默认" value="" />
                <el-option-group v-if="systemProfiles.length" label="系统默认凭证（超管配置，可自行选择使用）">
                  <el-option
                    v-for="item in systemProfiles"
                    :key="item.id"
                    :label="profileOptionLabel(item, true)"
                    :value="item.id"
                  />
                </el-option-group>
                <el-option-group label="我的 / 上级分配凭证">
                  <el-option
                    v-for="item in profiles"
                    :key="item.id"
                    :label="profileOptionLabel(item, false)"
                    :value="item.id"
                  />
                </el-option-group>
              </el-select>
              <el-input
                v-if="!useDefault && !selectedIsSystem"
                v-model="profileName"
                placeholder="配置名称，如 邮箱1"
                maxlength="100"
                style="width: 170px"
              />
              <el-input
                v-if="!useDefault && !selectedIsSystem"
                v-model="profileDescription"
                placeholder="备注（选填，供 AI/自己识别用途）"
                maxlength="500"
                style="width: 220px"
              />
              <div v-if="!useDefault && !selectedIsSystem" class="ai-readable-switch">
                <span class="muted">允许 AI 读取</span>
                <el-switch v-model="aiReadable" />
              </div>
              <el-button v-if="selectedProfileId && !selectedIsSystem" size="small" type="danger" plain @click="removeProfile">删除当前配置</el-button>
            </div>
            <p class="muted credential-tip">
              可添加多份个人凭证配置（备注选填）；上级分配的凭证和超管配置的系统默认证凭也会出现在上方下拉中，由你自行选择是否使用；「允许 AI 读取」开启后 AI 可在工具调用时按名称或备注选择该配置。
            </p>
          </div>

          <el-radio-group v-model="useDefault" class="mode-switch">
            <el-radio-button :value="true">使用系统默认</el-radio-button>
            <el-radio-button :value="false">自定义配置</el-radio-button>
          </el-radio-group>

          <el-alert
            v-if="selectedIsSystem && !useDefault"
            type="info"
            :closable="false"
            show-icon
            class="sys-profile-note"
            title="当前选用的是系统默认凭证（由超管配置），仅可选择使用，不能在此修改；如需自定义请新建个人配置。"
          />

          <div v-if="useDefault" class="system-info">
            <div class="info-grid">
              <div><span class="muted">类型</span><b>{{ view.system.db_type || '未配置' }}</b></div>
              <div><span class="muted">主机</span><b>{{ view.system.host || '未配置' }}</b></div>
              <div><span class="muted">数据库</span><b>{{ view.system.database || '未配置' }}</b></div>
              <div><span class="muted">允许写入</span><b>{{ view.system.allow_write ? '是' : '否' }}</b></div>
            </div>
          </div>

          <el-form v-else :disabled="selectedIsSystem" label-position="top">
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
              <el-form-item v-if="form.db_type === 'sqlite'" label="SQLite 文件"><el-input v-model="form.path" placeholder="/path/to/db.sqlite" /></el-form-item>
              <el-form-item v-if="form.db_type === 'sqlite'" label="SQLite 文件夹"><el-input v-model="form.dir" placeholder="/path/to/sqlite_dir" /></el-form-item>
            </div>
          </el-form>

          <div class="save-bar">
            <el-button :loading="testing" @click="test">测试连接</el-button>
            <el-button @click="reset" :loading="resetting">恢复系统默认</el-button>
            <el-button type="primary" :loading="saving" @click="save">保存</el-button>
          </div>
        </div>
      </el-tab-pane>

      <el-tab-pane label="Embedding" name="embedding">
        <div class="panel" v-loading="loading">
          <el-alert
            v-if="view.source === 'ai'"
            type="warning"
            :closable="false"
            show-icon
            class="ai-notice"
            title="当前工具配置最近由 AI 修改，请确认服务器、账号与密钥是否正确。"
          />
          <div class="credential-bar">
            <div class="credential-bar-head">
              <b>我的{{ categoryLabel(activeTab) }}凭证配置</b>
              <el-button size="small" @click="newProfile">+ 新建配置</el-button>
            </div>
            <div class="credential-bar-row">
              <el-select
                v-model="selectedProfileId"
                placeholder="选择已有凭证配置"
                style="flex: 1; min-width: 180px"
                :disabled="loading"
                @change="onProfileSelect"
              >
                <el-option label="使用系统默认" value="" />
                <el-option-group v-if="systemProfiles.length" label="系统默认凭证（超管配置，可自行选择使用）">
                  <el-option
                    v-for="item in systemProfiles"
                    :key="item.id"
                    :label="profileOptionLabel(item, true)"
                    :value="item.id"
                  />
                </el-option-group>
                <el-option-group label="我的 / 上级分配凭证">
                  <el-option
                    v-for="item in profiles"
                    :key="item.id"
                    :label="profileOptionLabel(item, false)"
                    :value="item.id"
                  />
                </el-option-group>
              </el-select>
              <el-input
                v-if="!useDefault && !selectedIsSystem"
                v-model="profileName"
                placeholder="配置名称，如 邮箱1"
                maxlength="100"
                style="width: 170px"
              />
              <el-input
                v-if="!useDefault && !selectedIsSystem"
                v-model="profileDescription"
                placeholder="备注（选填，供 AI/自己识别用途）"
                maxlength="500"
                style="width: 220px"
              />
              <div v-if="!useDefault && !selectedIsSystem" class="ai-readable-switch">
                <span class="muted">允许 AI 读取</span>
                <el-switch v-model="aiReadable" />
              </div>
              <el-button v-if="selectedProfileId && !selectedIsSystem" size="small" type="danger" plain @click="removeProfile">删除当前配置</el-button>
            </div>
            <p class="muted credential-tip">
              可添加多份个人凭证配置（备注选填）；上级分配的凭证和超管配置的系统默认证凭也会出现在上方下拉中，由你自行选择是否使用；「允许 AI 读取」开启后 AI 可在工具调用时按名称或备注选择该配置。
            </p>
          </div>

          <el-radio-group v-model="useDefault" class="mode-switch">
            <el-radio-button :value="true">使用系统默认</el-radio-button>
            <el-radio-button :value="false">自定义配置</el-radio-button>
          </el-radio-group>

          <el-alert
            v-if="selectedIsSystem && !useDefault"
            type="info"
            :closable="false"
            show-icon
            class="sys-profile-note"
            title="当前选用的是系统默认凭证（由超管配置），仅可选择使用，不能在此修改；如需自定义请新建个人配置。"
          />

          <div v-if="useDefault" class="system-info">
            <div class="info-grid">
              <div><span class="muted">服务商</span><b>{{ view.system.provider || '未配置' }}</b></div>
              <div><span class="muted">模型</span><b>{{ view.system.model || '未配置' }}</b></div>
              <div><span class="muted">API 地址</span><b>{{ view.system.base_url || '未配置' }}</b></div>
              <div><span class="muted">Key</span><b>{{ view.system.api_key || '未配置' }}</b></div>
            </div>
          </div>

          <el-form v-else :disabled="selectedIsSystem" label-position="top">
            <div class="form-grid">
              <el-form-item label="服务商">
                <el-input v-model="form.provider" placeholder="openai-compatible" />
              </el-form-item>
              <el-form-item label="模型">
                <el-input v-model="form.model" placeholder="text-embedding-3-small" />
              </el-form-item>
              <el-form-item label="API 地址">
                <el-input v-model="form.base_url" placeholder="https://.../v1" />
              </el-form-item>
              <el-form-item label="API Key">
                <el-input v-model="form.api_key" type="password" show-password />
              </el-form-item>
              <el-form-item label="维度">
                <el-input-number v-model="form.dimensions" :min="0" />
              </el-form-item>
            </div>
          </el-form>

          <div class="save-bar">
            <el-button @click="reset" :loading="resetting">恢复系统默认</el-button>
            <el-button type="primary" :loading="saving" @click="save">保存</el-button>
          </div>
        </div>
      </el-tab-pane>

      <el-tab-pane label="工作区" name="workspace">
        <div class="panel">
          <FileAccessPanel v-if="activeTab === 'workspace'" />
        </div>
      </el-tab-pane>

      <el-tab-pane label="Skills" name="skills">
        <SkillsPanel v-if="activeTab === 'skills'" embedded />
      </el-tab-pane>

      <el-tab-pane label="MCP" name="mcp">
        <McpPanel v-if="activeTab === 'mcp'" embedded />
      </el-tab-pane>

      <el-tab-pane label="子智能体" name="subagents">
        <SubagentsPanel v-if="activeTab === 'subagents'" embedded />
      </el-tab-pane>

      <el-tab-pane label="超级智能体" name="super">
        <SuperAgentPanel v-if="activeTab === 'super'" embedded />
      </el-tab-pane>
    </el-tabs>

    <div class="panel extra-panel">
      <b>其他配置入口</b>
      <div class="config-links">
        <router-link to="/agent-settings">个人 Agent 模型</router-link>
        <router-link to="/tool-settings?tab=super">超级智能体模型</router-link>
        <router-link to="/agent-knowledge">知识库 / 向量模型</router-link>
        <router-link to="/tool-settings?tab=subagents">子智能体模型</router-link>
        <router-link v-if="auth.hasPermission('permissions.team')" to="/team/permissions">为下级配置凭证 / MCP</router-link>
        <router-link v-if="auth.isSuperAdmin" :to="{ path: '/admin/agent', query: { tab: 'system-credentials' } }">超管系统默认凭证</router-link>
        <router-link v-if="auth.isSuperAdmin" :to="{ path: '/admin/agent', query: { tab: 'system-mcps' } }">超管系统默认 MCP</router-link>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '../utils/api'
import SubagentsPanel from './Subagents.vue'
import SuperAgentPanel from './SuperAgent.vue'
import SkillsPanel from './Skills.vue'
import McpPanel from './McpSettings.vue'
import FileAccessPanel from '../components/FileAccessPanel.vue'
import { useAuthStore } from '../stores/auth'

const route = useRoute()
const auth = useAuthStore()
const activeTab = ref('email')
const loading = ref(false)
const saving = ref(false)
const resetting = ref(false)
const testing = ref(false)
const useDefault = ref(true)
const view = ref({ system: {}, user: {}, effective: {} })
const profiles = ref([])
const systemProfiles = ref([])
const selectedProfileId = ref('')
const profileName = ref('')
const profileDescription = ref('')
const aiReadable = ref(true)
const workspace = ref({})
const form = reactive({
  smtp_host: '',
  smtp_port: 465,
  host_user: '',
  password: '',
  imap_host: '',
  imap_port: 993,
  from_address: '',
  from_name: 'MX_Agent',
  use_tls: true,
  db_type: 'postgresql',
  host: '',
  port: 0,
  user: '',
  database: '',
  path: '',
  dir: '',
  allow_write: false,
  provider: '',
  model: '',
  api_key: '',
  dimensions: 0
})

function categoryLabel(category) {
  if (category === 'email') return '邮箱'
  if (category === 'db') return '数据库'
  if (category === 'embedding') return 'Embedding'
  return category
}

function profileSummary(item) {
  const cfg = item?.config || {}
  if (item.category === 'email') return cfg.host_user || cfg.smtp_host || '未填写'
  if (item.category === 'db') return `${cfg.db_type || 'db'} ${cfg.host || cfg.path || ''}`.trim()
  return cfg.model || cfg.provider || '未填写'
}

const selectedIsSystem = computed(() =>
  systemProfiles.value.some((item) => item.id === selectedProfileId.value)
)

function profileOptionLabel(item, isSystem) {
  const desc = item.description ? `（${item.description}）` : `（${profileSummary(item)}）`
  const prefix = isSystem ? '[系统] ' : ''
  const scope = item.scope === 'assigned' ? ' [上级分配]' : ''
  const ai = item.ai_readable === false ? ' [AI不可见]' : ''
  return `${prefix}${item.name}${desc}${scope}${ai}`
}

async function load() {
  if (!['email', 'db', 'embedding'].includes(activeTab.value)) return
  loading.value = true
  try {
    const data = await api.get(`/agent/tool-config/${activeTab.value}`)
    view.value = data
    useDefault.value = data.use_default
    profiles.value = data.profiles || []
    systemProfiles.value = data.system_profiles || []
    selectedProfileId.value = data.profile_id || ''
    const selected = [...profiles.value, ...systemProfiles.value].find(
      (item) => item.id === selectedProfileId.value
    )
    selectedProfileId.value = selected ? selected.id : (selectedProfileId.value || '')
    profileName.value = selected?.name || (data.use_default ? '' : `配置${profiles.value.length + 1}`)
    profileDescription.value = selected?.description || ''
    aiReadable.value = selected?.ai_readable !== false
    if (useDefault.value) {
      Object.assign(form, data.system)
    } else if (selected) {
      Object.assign(form, { ...data.system, ...(selected.config || {}) })
    } else {
      Object.assign(form, { ...data.system, ...(data.user || {}) })
    }
  } catch {
    /* ignore */
  } finally {
    loading.value = false
  }
}

async function onProfileSelect(profileId) {
  if (!profileId) {
    useDefault.value = true
    try {
      await api.put(`/agent/tool-config/${activeTab.value}`, { use_default: true })
      ElMessage.success('已切换为系统默认配置')
      await load()
    } catch {
      /* ignore */
    }
    return
  }
  const found = [...profiles.value, ...systemProfiles.value].find((item) => item.id === profileId)
  if (!found) return
  useDefault.value = false
  selectedProfileId.value = profileId
  profileName.value = found.name
  profileDescription.value = found.description || ''
  aiReadable.value = found.ai_readable !== false
  Object.assign(form, { ...view.value.system, ...(found.config || {}) })
  try {
    await api.put(`/agent/tool-config/${activeTab.value}`, {
      use_default: false,
      profile_id: profileId
    })
    ElMessage.success(`已选择「${found.name}」`)
    await load()
  } catch {
    /* ignore */
  }
}

function newProfile() {
  useDefault.value = false
  selectedProfileId.value = ''
  profileName.value = `配置${profiles.value.length + 1}`
  profileDescription.value = ''
  aiReadable.value = true
  const initial = { ...(view.value.system || {}) }
  initial.password = ''
  initial.api_key = ''
  Object.assign(form, initial)
}

async function removeProfile() {
  const id = selectedProfileId.value
  if (!id) return
  try {
    await ElMessageBox.confirm('确定删除当前凭证配置吗？删除后该类别将回退系统默认。', '删除凭证配置', { type: 'warning' })
  } catch {
    return
  }
  try {
    await api.delete(`/agent/credential-profiles/${id}`)
    ElMessage.success('凭证配置已删除')
    selectedProfileId.value = ''
    await load()
  } catch {
    /* ignore */
  }
}

async function save() {
  if (!useDefault.value && selectedIsSystem.value) {
    ElMessage.info('当前选用的是系统默认凭证（由超管配置），无需在此保存；如需自定义请选择其他配置或新建')
    return
  }
  if (!useDefault.value && !String(profileName.value || '').trim()) {
    ElMessage.warning('请填写凭证配置名称，例如 邮箱1 / 数据库1')
    return
  }
  saving.value = true
  try {
    if (useDefault.value) {
      const data = await api.put(`/agent/tool-config/${activeTab.value}`, { use_default: true })
      view.value = data
    } else {
      const saved = await api.post('/agent/credential-profiles', {
        id: selectedProfileId.value || '',
        category: activeTab.value,
        name: String(profileName.value || '').trim(),
        description: String(profileDescription.value || '').trim(),
        ai_readable: Boolean(aiReadable.value),
        config: { ...form },
        set_default: true
      })
      selectedProfileId.value = saved.id
    }
    ElMessage.success('工具配置已保存')
    await load()
  } catch {
    /* ignore */
  } finally {
    saving.value = false
  }
}

async function reset() {
  resetting.value = true
  try {
    view.value = await api.delete(`/agent/tool-config/${activeTab.value}`)
    useDefault.value = true
    ElMessage.success('已恢复系统默认')
    await load()
  } catch {
    /* ignore */
  } finally {
    resetting.value = false
  }
}

async function test() {
  testing.value = true
  try {
    const data = await api.post(
      `/agent/tool-config/${activeTab.value}/test`,
      null,
      selectedProfileId.value && !useDefault.value
        ? { params: { profile_id: selectedProfileId.value } }
        : {}
    )
    ElMessage.success(
      activeTab.value === 'email' ? '邮箱连接成功' : `数据库连接成功（${data.databases?.length || 0} 个库）`
    )
  } catch {
    /* ignore */
  } finally {
    testing.value = false
  }
}

onMounted(() => {
  const tab = String(route.query.tab || '')
  if (['email', 'db', 'embedding', 'workspace', 'skills', 'mcp', 'subagents', 'super'].includes(tab)) activeTab.value = tab
  loadWorkspace()
  load()
})

watch(
  () => route.query.tab,
  (value) => {
    const tab = String(value || '')
    if (['email', 'db', 'embedding', 'workspace', 'skills', 'mcp', 'subagents', 'super'].includes(tab)) {
      activeTab.value = tab
    }
  }
)

async function loadWorkspace() {
  try {
    workspace.value = await api.get('/agent/workspace')
  } catch {
    /* ignore */
  }
}

async function copyWorkspace() {
  if (!workspace.value.workspace) return
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(workspace.value.workspace)
    } else {
      const area = document.createElement('textarea')
      area.value = workspace.value.workspace
      area.style.position = 'fixed'
      area.style.opacity = '0'
      document.body.appendChild(area)
      area.select()
      document.execCommand('copy')
      document.body.removeChild(area)
    }
    ElMessage.success('已复制工作区路径')
  } catch {
    ElMessage.error('复制失败')
  }
}
</script>

<style scoped>
.mode-switch {
  margin-bottom: 16px;
}

.system-info {
  background: #f8fafc;
  border-radius: 10px;
  padding: 14px;
}

.info-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
  font-size: 13px;
}

.info-grid div {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
  gap: 0 20px;
}

.save-bar {
  margin-top: 16px;
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.extra-panel {
  margin-top: 14px;
  padding: 16px;
}

.config-links {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  margin-top: 10px;
  font-size: 13px;
}

.config-links a {
  color: var(--app-primary);
  text-decoration: none;
}

.config-links a:hover {
  text-decoration: underline;
}

.workspace-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.workspace-title {
  display: flex;
  align-items: center;
  gap: 10px;
}

.workspace-box code {
  display: block;
  padding: 8px 10px;
  border-radius: 6px;
  background: #f8fafc;
  word-break: break-all;
  font-size: 12.5px;
}

.workspace-box p {
  margin: 0;
  font-size: 12px;
}

.ai-notice {
  margin-bottom: 12px;
}

.credential-bar {
  border: 1px solid var(--app-border);
  border-radius: 10px;
  padding: 10px 12px;
  margin-bottom: 14px;
  background: #fafbfc;
}

.credential-bar-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
  font-size: 13px;
}

.credential-bar-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.credential-tip {
  margin: 8px 0 0;
  font-size: 12px;
}


.ai-readable-switch {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
}


.sys-profile-note {
  margin-bottom: 12px;
}

</style>
