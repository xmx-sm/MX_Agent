<template>
  <div :class="embedded ? 'embedded-panel' : 'page'">
    <template v-if="!embedded">
      <h2 class="page-title">子智能体</h2>
      <p class="page-desc">为 Agent 配置可委派的子智能体；主 Agent 会通过委派工具调用它们。长期记忆跟随 Agent 设置的开关，每个子智能体独立保存。</p>
    </template>

    <div class="panel" v-loading="loading">
      <div class="toolbar">
        <div class="grow"></div>
        <el-button type="primary" :icon="Plus" @click="openCreate">新增子智能体</el-button>
      </div>

      <el-table :data="items" size="small" stripe>
        <el-table-column prop="name" label="名称" min-width="130" />
        <el-table-column label="来源" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="row.source === 'ai' ? 'warning' : 'info'" effect="plain">
              {{ row.source === 'ai' ? 'AI 创建' : '手动创建' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="description" label="描述" min-width="180" />
        <el-table-column label="类型" width="90">
          <template #default="{ row }">
            <el-tooltip
              v-if="row.ephemeral"
              :content="row.expires_at ? `过期时间：${row.expires_at}` : '临时子智能体'"
              placement="top"
            >
              <el-tag size="small" type="warning" effect="plain">临时</el-tag>
            </el-tooltip>
            <el-tag v-else size="small" type="success" effect="plain">长期</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="标签" min-width="140">
          <template #default="{ row }">
            <el-tag v-for="tag in row.tags || []" :key="tag" size="small" effect="plain" class="tool-tag">
              {{ tag }}
            </el-tag>
            <span v-if="!(row.tags || []).length" class="muted">无</span>
          </template>
        </el-table-column>
        <el-table-column label="模型" min-width="140">
          <template #default="{ row }">
            <span>{{ modelProfileLabel(row) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="凭证配置" min-width="150">
          <template #default="{ row }">
            <el-tag
              v-for="item in credentialTags(row)"
              :key="item"
              size="small"
              effect="plain"
              class="tool-tag"
            >{{ item }}</el-tag>
            <span v-if="!credentialTags(row).length" class="muted">跟随默认</span>
          </template>
        </el-table-column>
        <el-table-column label="工具" min-width="180">
          <template #default="{ row }">
            <el-tag v-for="tool in row.tools" :key="tool" size="small" effect="plain" class="tool-tag">
              {{ tool }}
            </el-tag>
            <span v-if="!row.tools.length" class="muted">无</span>
          </template>
        </el-table-column>
        <el-table-column label="启用" width="80">
          <template #default="{ row }">
            <el-switch :model-value="row.is_active" @change="(checked) => toggle(row, checked)" />
          </template>
        </el-table-column>
        <el-table-column label="记忆" width="80">
          <template #default="{ row }">
            <el-switch :model-value="row.memory_enabled" @change="(checked) => toggleMemory(row, checked)" />
          </template>
        </el-table-column>
        <el-table-column label="操作" width="140">
          <template #default="{ row }">
            <el-button link type="primary" @click="openEdit(row)">编辑</el-button>
            <el-button link type="danger" @click="remove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!items.length && !loading" description="暂无子智能体" :image-size="70" />
    </div>

    <el-dialog v-model="dialogVisible" :title="editing ? '编辑子智能体' : '新增子智能体'" :width="isMobile ? '94%' : '620px'">
      <el-form :model="form" label-position="top">
        <el-form-item label="名称"><el-input v-model="form.name" /></el-form-item>
        <el-form-item label="描述"><el-input v-model="form.description" placeholder="主 Agent 据此判断何时委派" /></el-form-item>
        <el-form-item label="系统提示词">
          <el-input v-model="form.system_prompt" type="textarea" :rows="5" />
        </el-form-item>
        <el-divider content-position="left">模型配置（选择配置快照，或填写自定义模型参数）</el-divider>
        <el-form-item label="使用配置快照">
          <el-select
            v-model="form.model_profile_id"
            clearable
            placeholder="跟随个人 Agent 配置 / 自定义下方参数"
            style="width: 100%"
            @change="onModelProfileChange"
          >
            <el-option label="跟随个人 Agent 配置 / 自定义下方参数" value="" />
            <el-option
              v-for="item in modelProfiles"
              :key="item.id"
              :label="`${item.name}${item.model ? ' · ' + item.model : '（继承当前模型）'}`"
              :value="item.id"
            />
          </el-select>
        </el-form-item>
        <p v-if="form.model_profile_id" class="muted profile-hint">
          将使用快照「{{ modelProfileName(form.model_profile_id) }}」的模型参数；清空选择后可填写自定义模型配置。
        </p>
        <div v-else class="form-grid">
          <el-form-item label="服务商">
            <el-input v-model="form.llm_config.provider" placeholder="openai-compatible" />
          </el-form-item>
          <el-form-item label="模型">
            <el-input v-model="form.llm_config.model" placeholder="gpt-4o-mini" />
          </el-form-item>
          <el-form-item label="API 地址">
            <el-input v-model="form.llm_config.base_url" placeholder="https://.../v1" />
          </el-form-item>
          <el-form-item label="API Key">
            <el-input v-model="form.llm_config.api_key" type="password" show-password />
          </el-form-item>
          <el-form-item label="温度">
            <el-input-number v-model="form.llm_config.temperature" :min="0" :max="2" :step="0.1" />
          </el-form-item>
          <el-form-item label="最大输出 tokens">
            <el-input-number v-model="form.llm_config.max_tokens" :min="64" :step="256" />
          </el-form-item>
          <el-form-item label="思考强度">
            <el-select v-model="form.llm_config.reasoning_effort" clearable style="width: 100%">
              <el-option label="低" value="low" />
              <el-option label="中" value="medium" />
              <el-option label="高" value="high" />
            </el-select>
          </el-form-item>
        </div>
        <el-divider content-position="left">凭证配置（可选，留空跟随个人默认配置）</el-divider>
        <div class="form-grid">
          <el-form-item label="邮箱凭证">
            <el-select v-model="form.credential_profile_ids.email" clearable placeholder="跟随默认邮箱配置" style="width: 100%">
              <el-option label="跟随默认邮箱配置" value="" />
              <el-option v-for="item in emailProfiles" :key="item.id" :label="credentialLabel(item)" :value="item.id" />
            </el-select>
          </el-form-item>
          <el-form-item label="数据库凭证">
            <el-select v-model="form.credential_profile_ids.db" clearable placeholder="跟随默认数据库配置" style="width: 100%">
              <el-option label="跟随默认数据库配置" value="" />
              <el-option v-for="item in dbProfiles" :key="item.id" :label="credentialLabel(item)" :value="item.id" />
            </el-select>
          </el-form-item>
          <el-form-item label="Embedding 凭证">
            <el-select v-model="form.credential_profile_ids.embedding" clearable placeholder="跟随默认 Embedding 配置" style="width: 100%">
              <el-option label="跟随默认 Embedding 配置" value="" />
              <el-option v-for="item in embeddingProfiles" :key="item.id" :label="credentialLabel(item)" :value="item.id" />
            </el-select>
          </el-form-item>
        </div>
        <el-form-item label="可用工具">
          <el-select v-model="form.tools" multiple filterable style="width: 100%">
            <el-option v-for="tool in toolOptions" :key="tool.name" :label="`${tool.label}（${tool.name}）`" :value="tool.name" />
          </el-select>
        </el-form-item>
        <el-form-item label="执行模式">
          <el-select v-model="form.mode" style="width: 100%">
            <el-option label="自动" value="auto" />
            <el-option label="黑盒" value="blackbox" />
            <el-option label="透明" value="transparent" />
          </el-select>
        </el-form-item>
        <el-form-item label="启用"><el-switch v-model="form.is_active" /></el-form-item>
        <el-form-item label="长期记忆">
          <el-switch v-model="form.memory_enabled" />
          <span class="muted memory-hint">仍受 Agent 设置中的全局长期记忆开关约束</span>
        </el-form-item>
        <el-form-item label="能力标签">
          <el-select v-model="form.tags" multiple filterable allow-create default-first-option style="width: 100%" placeholder="便于后续复用检索" />
        </el-form-item>
        <div class="form-grid">
          <el-form-item label="临时子智能体">
            <el-switch v-model="form.ephemeral" />
          </el-form-item>
          <el-form-item v-if="form.ephemeral" label="有效期（小时）">
            <el-input-number v-model="form.ttl_hours" :min="1" :max="720" :step="1" />
          </el-form-item>
        </div>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus } from '@element-plus/icons-vue'
import api from '../utils/api'

defineProps({
  embedded: { type: Boolean, default: false }
})

const isMobile = ref(window.innerWidth < 768)
const loading = ref(false)
const saving = ref(false)
const items = ref([])
const toolOptions = ref([])
const modelProfiles = ref([])
const credentialProfiles = ref([])
const emailProfiles = computed(() => credentialProfiles.value.filter((item) => item.category === 'email'))
const dbProfiles = computed(() => credentialProfiles.value.filter((item) => item.category === 'db'))
const embeddingProfiles = computed(() => credentialProfiles.value.filter((item) => item.category === 'embedding'))
const dialogVisible = ref(false)
const editing = ref(false)
const form = reactive(emptyForm())

function blankLlm() {
  return {
    provider: '',
    model: '',
    base_url: '',
    api_key: '',
    temperature: null,
    max_tokens: null,
    reasoning_effort: ''
  }
}

function emptyForm() {
  return {
    id: '',
    name: '',
    description: '',
    system_prompt: '',
    llm_config: blankLlm(),
    model_profile_id: '',
    credential_profile_ids: { email: '', db: '', embedding: '' },
    tools: [],
    mode: 'auto',
    is_active: true,
    memory_enabled: true,
    tags: [],
    ephemeral: false,
    ttl_hours: 24
  }
}

async function load() {
  loading.value = true
  try {
    const [list, catalog, modelList, credentialList] = await Promise.all([
      api.get('/agent/subagents'),
      api.get('/tools/catalog'),
      api.get('/agent/structured-profiles').catch(() => []),
      api.get('/agent/credential-profiles', { params: { include_system: true } }).catch(() => [])
    ])
    items.value = list
    modelProfiles.value = modelList || []
    credentialProfiles.value = credentialList || []
    toolOptions.value = catalog
      .filter((group) => group.name !== 'subagent')
      .flatMap((group) => group.tools || [])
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
    description: row.description,
    system_prompt: row.system_prompt,
    llm_config: { ...blankLlm(), ...(row.llm_config || {}) },
    model_profile_id: row.model_profile_id || '',
    credential_profile_ids: {
      email: row.credential_profile_ids?.email || '',
      db: row.credential_profile_ids?.db || '',
      embedding: row.credential_profile_ids?.embedding || ''
    },
    tools: [...(row.tools || [])],
    mode: row.mode,
    is_active: row.is_active,
    memory_enabled: row.memory_enabled !== false,
    tags: [...(row.tags || [])],
    ephemeral: !!row.ephemeral,
    ttl_hours: 24
  })
  dialogVisible.value = true
}

function modelProfileName(id) {
  return modelProfiles.value.find((item) => item.id === id)?.name || '已删除快照'
}

function modelProfileLabel(row) {
  if (row.model_profile_id) return `快照：${modelProfileName(row.model_profile_id)}`
  return row.llm_config?.model || '跟随个人配置'
}

function credentialLabel(item) {
  const cfg = item.config || {}
  const remark = item.description ? ` · ${item.description}` : ''
  const aiMark = item.ai_readable === false ? ' [AI不可见]' : ''
  const scopeMark = item.scope === 'assigned' ? ' [上级分配]' : (item.scope === 'system' ? ' [系统默认]' : '')
  if (item.category === 'email') return `${item.name}${remark}（${cfg.host_user || cfg.smtp_host || '未填写'}）${aiMark}${scopeMark}`
  if (item.category === 'db') return `${item.name}${remark}（${cfg.db_type || 'db'} ${cfg.host || cfg.path || ''}）${aiMark}${scopeMark}`.trim()
  return `${item.name}${remark}（${cfg.model || cfg.provider || ''}）${aiMark}${scopeMark}`
}

function credentialTags(row) {
  const map = row.credential_profile_ids || {}
  const tags = []
  for (const category of ['email', 'db', 'embedding']) {
    const id = map[category]
    if (!id) continue
    const profile = credentialProfiles.value.find((item) => item.id === id)
    if (profile) tags.push(`${category === 'email' ? '邮箱' : category === 'db' ? '数据库' : 'Embedding'}：${profile.name}`)
    else tags.push(`${category === 'email' ? '邮箱' : category === 'db' ? '数据库' : 'Embedding'}：已删除`)
  }
  return tags
}

function onModelProfileChange(value) {
  if (value) {
    form.llm_config = blankLlm()
  }
}

async function save() {
  saving.value = true
  try {
    const llm = {}
    if (!form.model_profile_id) {
      Object.entries(form.llm_config || {}).forEach(([key, value]) => {
        if (value !== '' && value !== null && value !== undefined) llm[key] = value
      })
    }
    await api.post('/agent/subagents', {
      ...form,
      ttl_seconds: form.ephemeral ? Number(form.ttl_hours || 24) * 3600 : null,
      llm_config: llm,
      model_profile_id: form.model_profile_id || '',
      credential_profile_ids: {
        email: form.credential_profile_ids?.email || '',
        db: form.credential_profile_ids?.db || '',
        embedding: form.credential_profile_ids?.embedding || ''
      }
    })
    ElMessage.success('子智能体已保存')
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
    await api.post('/agent/subagents', { ...row, is_active: checked })
    row.is_active = checked
  } catch {
    /* ignore */
  }
}

async function toggleMemory(row, checked) {
  try {
    await api.post('/agent/subagents', { ...row, memory_enabled: checked })
    row.memory_enabled = checked
  } catch {
    /* ignore */
  }
}

async function remove(row) {
  try {
    await ElMessageBox.confirm(`确定删除子智能体「${row.name}」吗？`, '删除确认', { type: 'warning' })
  } catch {
    return
  }
  try {
    await api.delete(`/agent/subagents/${row.id}`)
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

.tool-tag {
  margin-right: 4px;
}

.memory-hint,
.profile-hint {
  margin: 0 0 8px;
  font-size: 12px;
}

.form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 0 18px;
}
</style>
