<template>
  <div class="page">
    <h2 class="page-title">Agent 设置</h2>
    <p class="page-desc">可跟随系统默认模型或自定义模型；提示词、长期记忆、思考设置、生成参数与结构化输出均可个人独立配置</p>

    <div class="panel" v-loading="loading">
      <el-alert
        v-if="view.writer === 'ai'"
        type="warning"
        :closable="false"
        show-icon
        class="ai-notice"
        title="该账号的模型配置最近由 AI 修改，请确认模型、API 地址与密钥是否正确。"
      />
      <el-radio-group v-model="useDefault" class="mode-switch">
        <el-radio-button :value="true">跟随系统默认</el-radio-button>
        <el-radio-button :value="false">自定义配置</el-radio-button>
      </el-radio-group>

      <div v-if="useDefault" class="system-info">
        <div class="sys-head">
          <p class="muted">当前使用系统默认配置：</p>
          <el-button type="success" plain size="small" :loading="testing" @click="testModel">测试连接</el-button>
        </div>
        <div class="info-grid">
          <div><span class="muted">模型</span><b>{{ view.system.model || '未配置' }}</b></div>
          <div><span class="muted">地址</span><b>{{ view.system.base_url || '未配置' }}</b></div>
          <div><span class="muted">Key</span><b>{{ view.system.api_key || '未配置' }}</b></div>
          <div><span class="muted">温度</span><b>{{ view.system.temperature }}</b></div>
        </div>
      </div>

      <el-collapse v-if="!useDefault" v-model="openSections" class="settings-collapse">
        <el-collapse-item title="模型服务" name="model">
          <div class="form-grid">
            <el-form-item label="模型厂商">
              <el-select v-model="form.provider" filterable allow-create default-first-option style="width: 100%">
                <el-option v-for="item in providers" :key="item.value" :label="item.label" :value="item.value" />
              </el-select>
            </el-form-item>
            <el-form-item label="API 地址">
              <el-input v-model="form.base_url" placeholder="https://.../v1" />
            </el-form-item>
            <el-form-item label="API Key">
              <el-input v-model="form.api_key" type="password" show-password placeholder="sk-..." />
            </el-form-item>
            <el-form-item label="模型">
              <div class="model-row">
                <el-select v-model="form.model" filterable allow-create default-first-option style="flex: 1">
                  <el-option v-for="name in models" :key="name" :label="name" :value="name" />
                </el-select>
                <el-button :loading="fetching" @click="fetchModels">获取模型</el-button>
                <el-button type="success" plain :loading="testing" @click="testModel">测试</el-button>
              </div>
            </el-form-item>
          </div>
        </el-collapse-item>
      </el-collapse>

      <el-collapse v-model="personalSections" class="settings-collapse personal-collapse">
        <el-collapse-item title="生成参数" name="generation">
          <el-form-item v-if="useDefault" label="覆盖系统默认生成参数">
            <el-switch v-model="form.generation_configured" />
            <span class="muted inline-tip">不开启则跟随系统默认；开启后可自定义温度、最大输出、上下文与流式输出。</span>
          </el-form-item>
          <div class="form-grid">
            <el-form-item label="温度">
              <el-input-number v-model="form.temperature" :disabled="useDefault && !form.generation_configured" :min="0" :max="2" :step="0.1" :precision="2" />
            </el-form-item>
            <el-form-item label="最大输出 tokens">
              <el-input-number v-model="form.max_tokens" :disabled="useDefault && !form.generation_configured" :min="64" :step="256" />
            </el-form-item>
            <el-form-item label="上下文窗口">
              <el-input-number v-model="form.context_window" :disabled="useDefault && !form.generation_configured" :min="1024" :step="1024" />
            </el-form-item>
            <el-form-item label="流式输出">
              <el-switch v-model="form.stream" :disabled="useDefault && !form.generation_configured" />
            </el-form-item>
          </div>
        </el-collapse-item>

        <el-collapse-item title="思考设置" name="thinking">
          <el-form-item v-if="useDefault" label="覆盖系统默认思考设置">
            <el-switch v-model="form.thinking_configured" />
            <span class="muted inline-tip">即使系统默认开启思考，也可单独开启此项并关闭思考模式。</span>
          </el-form-item>
          <div class="form-grid">
            <el-form-item label="思考模式">
              <el-switch v-model="form.think" :disabled="useDefault && !form.thinking_configured" />
            </el-form-item>
            <el-form-item label="思考预算 tokens">
              <el-input-number v-model="form.thinking_budget" :disabled="useDefault && !form.thinking_configured" :min="0" :step="256" />
            </el-form-item>
            <el-form-item label="思考强度">
              <el-select v-model="form.reasoning_effort" :disabled="useDefault && !form.thinking_configured" style="width: 100%">
                <el-option label="低" value="low" />
                <el-option label="中" value="medium" />
                <el-option label="高" value="high" />
              </el-select>
            </el-form-item>
          </div>
        </el-collapse-item>

        <el-collapse-item title="长期记忆" name="memory">
          <el-form-item label="启用本地文件记忆">
            <el-switch v-model="form.memory_enabled" />
          </el-form-item>
          <p class="muted">记忆保存在用户 Agent 目录下的 memory 文件夹，跨会话生效；与是否跟随系统模型无关。</p>
        </el-collapse-item>

        <el-collapse-item title="系统提示词" name="prompt">
          <el-input v-model="form.system_prompt" type="textarea" :rows="6" placeholder="留空使用系统默认提示词；填写后即使跟随系统模型也使用你的个人提示词" />
          <div class="muted" style="margin-top:6px;font-size:12px">
            管理员可在「系统设置 → 系统提示词」自定义或关闭内置的附件/文件访问/定时任务等提示段落；关闭后只使用这里或系统默认设置里的系统提示词。
          </div>
        </el-collapse-item>
      </el-collapse>

      <el-alert
        v-if="testResult"
        class="test-result"
        :type="testResult.ok ? 'success' : 'error'"
        :closable="true"
        show-icon
        :title="testResult.ok ? `模型可正常对话（${testResult.elapsed_ms}ms）` : '模型无法对话'"
      >
        <div v-if="testResult.ok" class="test-reply">模型回复：{{ testResult.reply }}</div>
        <div v-else>{{ testResult.error }}</div>
      </el-alert>

      <div class="save-bar">
        <el-button @click="reset" :loading="resetting">恢复系统默认</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </div>
    </div>

    <div class="panel structured-panel" v-loading="profilesLoading">
      <div class="panel-head">
        <div>
          <h3 class="section-title">自定义配置快照（配置1 / 配置2 ...）</h3>
          <p class="muted">
            保存多份自己的模型配置快照（可附带输出字段），不同模型做不同的事情；
            Web 对话可在对话页顶部随时切换使用哪份快照，外部 API Key 也可绑定快照或按名称指定。
            不选快照时使用主配置模型与下方临时字段。
          </p>
        </div>
        <el-button type="primary" plain @click="openCreateProfile">+ 新建快照</el-button>
      </div>

      <el-form-item label="启用结构化输出">
        <el-switch v-model="form.structured_output_enabled" />
      </el-form-item>

      <el-form-item label="当前使用的快照">
        <el-select v-model="form.structured_output_profile_id" clearable placeholder="不使用快照（使用主配置模型）" style="width: 100%">
          <el-option label="不使用快照（使用主配置模型）" value="" />
          <el-option
            v-for="item in profiles"
            :key="item.id"
            :label="`${item.name}（${item.model || '继承当前模型'}）`"
            :value="item.id"
          />
        </el-select>
      </el-form-item>

      <div v-if="currentProfile" class="profile-summary">
        <div class="profile-summary-head">
          <div>
            <b>{{ currentProfile.name }}</b>
            <span class="muted" v-if="currentProfile.description"> · {{ currentProfile.description }}</span>
            <div class="muted profile-model-line">
              模型：{{ currentProfile.model || '继承主配置当前模型' }}
              <template v-if="currentProfile.model"> · {{ currentProfile.base_url }}</template>
            </div>
          </div>
          <div>
            <el-button size="small" @click="openEditProfile(currentProfile)">编辑快照</el-button>
            <el-button size="small" type="danger" plain @click="deleteProfile(currentProfile)">删除</el-button>
          </div>
        </div>
        <div class="profile-fields-view">
          <el-tag v-for="field in currentProfile.fields" :key="field.name" size="small" effect="plain">
            {{ field.name }}: {{ field.type }}{{ field.required ? ' *' : '' }}
            <span v-if="field.description"> - {{ field.description }}</span>
          </el-tag>
          <span v-if="!currentProfile.fields.length" class="muted">该快照尚未配置输出字段，请编辑补充</span>
        </div>
      </div>

      <div v-else-if="form.structured_output_enabled" class="field-editor">
        <p class="muted structured-tip">未选择快照：配置临时字段（使用当前主配置模型）</p>
        <div v-for="(field, index) in form.structured_output_fields" :key="index" class="field-row">
          <el-input v-model="field.name" placeholder="字段名（字母/下划线开头）" style="width: 180px" />
          <el-select v-model="field.type" style="width: 120px">
            <el-option v-for="t in FIELD_TYPES" :key="t" :label="t" :value="t" />
          </el-select>
          <el-input v-model="field.description" placeholder="字段说明" style="flex: 1" />
          <span class="muted">必填</span>
          <el-switch v-model="field.required" />
          <el-button type="danger" link @click="removeField(index)">删除</el-button>
        </div>
        <el-button size="small" @click="addField">+ 添加字段</el-button>
      </div>

      <el-table v-if="profiles.length" :data="profiles" size="small" stripe class="profile-table">
        <el-table-column prop="name" label="快照名称" min-width="130" />
        <el-table-column prop="model" label="模型" min-width="130">
          <template #default="{ row }">{{ row.model || '继承当前模型' }}</template>
        </el-table-column>
        <el-table-column label="字段数" width="80">
          <template #default="{ row }">{{ row.fields?.length || 0 }}</template>
        </el-table-column>
        <el-table-column label="操作" width="210" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="selectProfile(row)">设为当前</el-button>
            <el-button link type="primary" @click="openEditProfile(row)">编辑</el-button>
            <el-button link type="danger" @click="deleteProfile(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <div class="panel api-key-panel" v-loading="keysLoading">
      <div class="api-key-head">
        <div>
          <h3 class="section-title">独立 API Key</h3>
          <p class="muted">
            供外部系统调用 <code>POST /api/agent/invoke</code>（Header: <code>X-Api-Key</code>）；
            事件驱动可调用 <code>POST /api/agent/invoke/async</code>（返回 task_id，支持查询/取消/回调）。
            可绑定一个结构化输出快照，也可在请求中覆盖开关、字段或按快照名指定。
          </p>
        </div>
        <div class="api-key-actions">
          <router-link to="/agent-async-tasks" class="async-task-link">查看异步任务</router-link>
          <el-button type="primary" @click="openCreateKey">创建 API Key</el-button>
        </div>
      </div>

      <el-alert
        v-if="newKey"
        class="new-key-alert"
        type="success"
        :closable="true"
        show-icon
        title="新 API Key 已生成，明文仅显示一次，请立即复制保存"
        @close="newKey = ''"
      >
        <div class="new-key-row">
          <code>{{ newKey }}</code>
          <el-button size="small" @click="copyText(newKey)">复制</el-button>
        </div>
      </el-alert>

      <el-table :data="apiKeys" size="small" stripe>
        <el-table-column prop="name" label="名称" min-width="130" />
        <el-table-column prop="key_prefix" label="Key 前缀" width="140" />
        <el-table-column label="绑定快照" min-width="140">
          <template #default="{ row }">{{ profileName(row.profile_id) }}</template>
        </el-table-column>
        <el-table-column label="作用域 / 限流" min-width="170">
          <template #default="{ row }">
            <el-tag v-if="!row.allow_tools" size="small" type="warning" effect="plain" class="policy-tag">禁用工具</el-tag>
            <el-tag v-if="!row.allow_structured_output" size="small" type="warning" effect="plain" class="policy-tag">禁用结构化</el-tag>
            <el-tag v-if="row.rate_limit_per_minute" size="small" effect="plain" class="policy-tag">{{ row.rate_limit_per_minute }}/分钟</el-tag>
            <el-tag v-if="(row.allowed_tools || []).length" size="small" effect="plain" class="policy-tag">限定工具</el-tag>
            <el-tag v-if="(row.allowed_profile_ids || []).length" size="small" effect="plain" class="policy-tag">限定快照</el-tag>
            <span v-if="row.allow_tools && row.allow_structured_output && !row.rate_limit_per_minute && !(row.allowed_tools || []).length && !(row.allowed_profile_ids || []).length" class="muted">无限制</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="row.is_active ? 'success' : 'info'" effect="plain">
              {{ row.is_active ? '启用' : '已停用' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="last_used_at" label="最近使用" width="180" />
        <el-table-column prop="created_at" label="创建时间" width="180" />
        <el-table-column label="操作" width="180" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openEditKey(row)">编辑</el-button>
            <el-button link type="primary" @click="rotateKey(row)">轮换</el-button>
            <el-button link type="danger" @click="revokeKey(row)">撤销</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!apiKeys.length && !keysLoading" description="暂无独立 API Key" :image-size="60" />
    </div>

    <el-dialog v-model="profileDialogVisible" :title="editingProfileId ? '编辑结构化快照' : '新建结构化快照'" :width="isMobile ? '94%' : '720px'">
      <el-form label-position="top">
        <div class="form-grid">
          <el-form-item label="快照名称">
            <el-input v-model="profileForm.name" placeholder="例如：配置1、配置2、合同抽取" maxlength="100" />
          </el-form-item>
          <el-form-item label="备注">
            <el-input v-model="profileForm.description" placeholder="备注（例如：配置1 用于合同抽取）" maxlength="500" />
          </el-form-item>
        </div>
        <p class="muted structured-tip">
          模型配置留空表示继承主配置当前模型；填写「模型」与「API 地址」后，本快照将使用独立模型参数。
        </p>
        <div class="form-grid">
          <el-form-item label="模型厂商">
            <el-select v-model="profileForm.provider" filterable allow-create default-first-option style="width: 100%">
              <el-option v-for="item in providers" :key="item.value" :label="item.label" :value="item.value" />
            </el-select>
          </el-form-item>
          <el-form-item label="API 地址">
            <el-input v-model="profileForm.base_url" placeholder="https://.../v1" />
          </el-form-item>
          <el-form-item label="API Key">
            <el-input v-model="profileForm.api_key" type="password" show-password placeholder="留空表示无 Key；原样提交掩码表示不修改" />
          </el-form-item>
          <el-form-item label="模型">
            <el-input v-model="profileForm.model" placeholder="例如：gpt-4o-mini" />
          </el-form-item>
          <el-form-item label="温度">
            <el-input-number v-model="profileForm.temperature" :min="0" :max="2" :step="0.1" :precision="2" />
          </el-form-item>
          <el-form-item label="最大输出 tokens">
            <el-input-number v-model="profileForm.max_tokens" :min="64" :step="256" />
          </el-form-item>
          <el-form-item label="上下文窗口">
            <el-input-number v-model="profileForm.context_window" :min="1024" :step="1024" />
          </el-form-item>
          <el-form-item label="思考模式">
            <el-switch v-model="profileForm.think" />
          </el-form-item>
          <el-form-item label="思考预算 tokens">
            <el-input-number v-model="profileForm.thinking_budget" :min="0" :step="256" />
          </el-form-item>
          <el-form-item label="思考强度">
            <el-select v-model="profileForm.reasoning_effort" style="width: 100%">
              <el-option label="低" value="low" />
              <el-option label="中" value="medium" />
              <el-option label="高" value="high" />
            </el-select>
          </el-form-item>
        </div>
        <el-form-item label="快照系统提示词（可选）">
          <el-input v-model="profileForm.system_prompt" type="textarea" :rows="3" placeholder="仅本快照生效；留空继承主配置" />
        </el-form-item>
        <el-form-item label="输出字段">
          <div class="field-editor" style="width: 100%">
            <div v-for="(field, index) in profileForm.fields" :key="index" class="field-row">
              <el-input v-model="field.name" placeholder="字段名（字母/下划线开头）" style="width: 170px" />
              <el-select v-model="field.type" style="width: 115px">
                <el-option v-for="t in FIELD_TYPES" :key="t" :label="t" :value="t" />
              </el-select>
              <el-input v-model="field.description" placeholder="字段说明" style="flex: 1; min-width: 140px" />
              <span class="muted">必填</span>
              <el-switch v-model="field.required" />
              <el-button type="danger" link @click="removeProfileField(index)">删除</el-button>
            </div>
            <el-button size="small" @click="addProfileField">+ 添加字段</el-button>
          </div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="profileDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="profileSaving" @click="saveProfile">保存快照</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="keyDialogVisible" :title="keyForm.id ? '编辑独立 API Key' : '创建独立 API Key'" :width="isMobile ? '92%' : '500px'">
      <el-form label-position="top">
        <el-form-item label="Key 名称">
          <el-input v-model="keyForm.name" placeholder="例如：CRM 系统调用" maxlength="100" />
        </el-form-item>
        <el-form-item label="绑定结构化输出快照（可选）">
          <el-select v-model="keyForm.profile_id" clearable placeholder="不绑定（跟随用户个人配置）" style="width: 100%">
            <el-option label="不绑定（跟随用户个人配置）" value="" />
            <el-option v-for="item in profiles" :key="item.id" :label="item.name" :value="item.id" />
          </el-select>
        </el-form-item>
        <div class="form-grid">
          <el-form-item label="允许调用工具">
            <el-switch v-model="keyForm.allow_tools" />
          </el-form-item>
          <el-form-item label="允许结构化输出">
            <el-switch v-model="keyForm.allow_structured_output" />
          </el-form-item>
        </div>
        <el-form-item label="限定可用工具（选填，逗号分隔；留空表示不额外限制）">
          <el-input v-model="keyForm.allowed_tools_text" placeholder="例如 async_email_tools, db 或 mail:async_email_tools" />
        </el-form-item>
        <el-form-item label="限定可用快照ID（选填，逗号分隔；留空表示不限制）">
          <el-input v-model="keyForm.allowed_profile_ids_text" placeholder="例如 快照ID1, 快照ID2" />
        </el-form-item>
        <el-form-item label="独立限流（每分钟调用次数，0 表示不限制）">
          <el-input-number v-model="keyForm.rate_limit_per_minute" :min="0" :max="100000" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="keyDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="keyCreating" @click="createKey">{{ keyForm.id ? '保存修改' : '创建' }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElAlert, ElMessage, ElMessageBox } from 'element-plus'
import api from '../utils/api'

const FIELD_TYPES = ['string', 'number', 'integer', 'boolean', 'array', 'object']
const isMobile = ref(window.innerWidth < 768)
const keysLoading = ref(false)
const keyCreating = ref(false)
const apiKeys = ref([])
const newKey = ref('')
const keyDialogVisible = ref(false)
const keyForm = reactive({
  id: '',
  name: '',
  profile_id: '',
  allow_tools: true,
  allowed_tools_text: '',
  allow_structured_output: true,
  allowed_profile_ids_text: '',
  rate_limit_per_minute: 0
})
const profilesLoading = ref(false)
const profiles = ref([])
const profileDialogVisible = ref(false)
const profileSaving = ref(false)
const editingProfileId = ref('')
const profileForm = reactive({
  name: '',
  description: '',
  provider: 'openai-compatible',
  base_url: '',
  api_key: '',
  model: '',
  temperature: 0.7,
  max_tokens: 4096,
  context_window: 131072,
  think: false,
  thinking_budget: 0,
  reasoning_effort: 'medium',
  system_prompt: '',
  fields: []
})
const loading = ref(false)
const saving = ref(false)
const resetting = ref(false)
const fetching = ref(false)
const testing = ref(false)
const testResult = ref(null)
const useDefault = ref(true)
const openSections = ref(['model'])
const personalSections = ref(['generation', 'thinking', 'memory', 'prompt'])
const view = ref({ system: {}, user: {}, effective: {} })
const providers = ref([])
const models = ref([])
const form = reactive({
  provider: 'openai-compatible',
  base_url: '',
  api_key: '',
  model: '',
  temperature: 0.7,
  max_tokens: 4096,
  context_window: 131072,
  stream: true,
  think: false,
  thinking_budget: 0,
  reasoning_effort: 'medium',
  memory_enabled: false,
  generation_configured: false,
  thinking_configured: false,
  structured_output_enabled: false,
  structured_output_fields: [],
  structured_output_profile_id: '',
  system_prompt: ''
})

const currentProfile = computed(() =>
  profiles.value.find((item) => item.id === form.structured_output_profile_id) || null
)

function addField() {
  form.structured_output_fields.push({ name: '', type: 'string', description: '', required: false })
}

function removeField(index) {
  form.structured_output_fields.splice(index, 1)
}

function addProfileField() {
  profileForm.fields.push({ name: '', type: 'string', description: '', required: false })
}

function removeProfileField(index) {
  profileForm.fields.splice(index, 1)
}

function validateFields(fields, label) {
  const names = new Set()
  for (const field of fields || []) {
    const name = String(field.name || '').trim()
    if (!/^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(name)) {
      ElMessage.warning(`${label}：字段名需以字母或下划线开头，仅含字母数字下划线，且不能为空`)
      return false
    }
    if (names.has(name)) {
      ElMessage.warning(`${label}：字段名重复 ${name}`)
      return false
    }
    names.add(name)
  }
  return true
}

function validateStructuredFields() {
  if (!form.structured_output_enabled) return true
  if (form.structured_output_profile_id) {
    if (!currentProfile.value) {
      ElMessage.warning('所选结构化配置快照不存在，请重新选择')
      return false
    }
    if (!currentProfile.value.fields?.length && !(form.structured_output_fields || []).length) {
      ElMessage.warning('启用结构化输出时至少需要配置输出字段（快照字段或下方临时字段）')
      return false
    }
    return validateFields(form.structured_output_fields, '结构化输出')
  }
  const fields = form.structured_output_fields || []
  if (!fields.length) {
    ElMessage.warning('启用结构化输出时至少需要配置一个字段，或选择一个快照')
    return false
  }
  return validateFields(fields, '结构化输出')
}

function profileName(profileId) {
  if (!profileId) return '跟随个人配置'
  const found = profiles.value.find((item) => item.id === profileId)
  return found ? found.name : '快照已删除'
}

async function loadProfiles() {
  profilesLoading.value = true
  try {
    profiles.value = await api.get('/agent/structured-profiles')
  } catch {
    /* ignore */
  } finally {
    profilesLoading.value = false
  }
}

function openCreateProfile() {
  editingProfileId.value = ''
  Object.assign(profileForm, {
    name: `配置${profiles.value.length + 1}`,
    description: '',
    provider: form.provider || 'openai-compatible',
    base_url: '',
    api_key: '',
    model: '',
    temperature: 0.7,
    max_tokens: 4096,
    context_window: 131072,
    think: false,
    thinking_budget: 0,
    reasoning_effort: 'medium',
    system_prompt: '',
    fields: []
  })
  profileDialogVisible.value = true
}

function openEditProfile(row) {
  editingProfileId.value = row.id
  Object.assign(profileForm, {
    name: row.name || '',
    description: row.description || '',
    provider: row.provider || 'openai-compatible',
    base_url: row.base_url || '',
    api_key: row.api_key || '',
    model: row.model || '',
    temperature: row.temperature ?? 0.7,
    max_tokens: row.max_tokens ?? 4096,
    context_window: row.context_window ?? 131072,
    think: Boolean(row.think),
    thinking_budget: row.thinking_budget ?? 0,
    reasoning_effort: row.reasoning_effort || 'medium',
    system_prompt: row.system_prompt || '',
    fields: (row.fields || []).map((item) => ({ ...item }))
  })
  profileDialogVisible.value = true
}

function selectProfile(row) {
  form.structured_output_profile_id = row.id
  form.structured_output_enabled = true
}

async function saveProfile() {
  if (!String(profileForm.name || '').trim()) {
    ElMessage.warning('请填写快照名称')
    return
  }
  if (!validateFields(profileForm.fields, '快照字段')) return
  profileSaving.value = true
  try {
    const payload = {
      id: editingProfileId.value,
      name: String(profileForm.name || '').trim(),
      description: profileForm.description || '',
      provider: profileForm.provider || 'openai-compatible',
      base_url: profileForm.base_url || '',
      api_key: profileForm.api_key || '',
      model: profileForm.model || '',
      temperature: profileForm.temperature,
      max_tokens: profileForm.max_tokens,
      context_window: profileForm.context_window,
      think: profileForm.think,
      thinking_budget: profileForm.thinking_budget,
      reasoning_effort: profileForm.reasoning_effort,
      system_prompt: profileForm.system_prompt || '',
      fields: (profileForm.fields || []).map((item) => ({
        name: String(item.name || '').trim(),
        type: item.type || 'string',
        description: item.description || '',
        required: Boolean(item.required)
      }))
    }
    const saved = await api.post('/agent/structured-profiles', payload)
    ElMessage.success(editingProfileId.value ? '快照已更新' : '快照已创建')
    profileDialogVisible.value = false
    await loadProfiles()
    if (saved?.id) {
      form.structured_output_profile_id = saved.id
      form.structured_output_enabled = true
    }
  } catch {
    /* ignore */
  } finally {
    profileSaving.value = false
  }
}

async function deleteProfile(row) {
  try {
    await ElMessageBox.confirm(`确定删除结构化快照「${row.name}」？`, '删除快照', { type: 'warning' })
  } catch {
    return
  }
  try {
    await api.delete(`/agent/structured-profiles/${row.id}`)
    if (form.structured_output_profile_id === row.id) {
      form.structured_output_profile_id = ''
      form.structured_output_enabled = false
    }
    ElMessage.success('快照已删除')
    await loadProfiles()
  } catch {
    /* ignore */
  }
}

async function loadApiKeys() {
  keysLoading.value = true
  try {
    apiKeys.value = await api.get('/agent/api-keys')
  } catch {
    /* ignore */
  } finally {
    keysLoading.value = false
  }
}

function splitList(text) {
  return String(text || '')
    .split(/[,，\n]/)
    .map((item) => item.trim())
    .filter(Boolean)
}

function openCreateKey() {
  Object.assign(keyForm, {
    id: '',
    name: '',
    profile_id: '',
    allow_tools: true,
    allowed_tools_text: '',
    allow_structured_output: true,
    allowed_profile_ids_text: '',
    rate_limit_per_minute: 0
  })
  keyDialogVisible.value = true
}

function openEditKey(row) {
  Object.assign(keyForm, {
    id: row.id,
    name: row.name || '',
    profile_id: row.profile_id || '',
    allow_tools: row.allow_tools !== false,
    allowed_tools_text: (row.allowed_tools || []).join(', '),
    allow_structured_output: row.allow_structured_output !== false,
    allowed_profile_ids_text: (row.allowed_profile_ids || []).join(', '),
    rate_limit_per_minute: Number(row.rate_limit_per_minute || 0)
  })
  keyDialogVisible.value = true
}

async function createKey() {
  keyCreating.value = true
  try {
    const payload = {
      name: keyForm.name.trim() || '外部调用',
      profile_id: keyForm.profile_id || '',
      allow_tools: Boolean(keyForm.allow_tools),
      allowed_tools: splitList(keyForm.allowed_tools_text),
      allow_structured_output: Boolean(keyForm.allow_structured_output),
      allowed_profile_ids: splitList(keyForm.allowed_profile_ids_text),
      rate_limit_per_minute: Number(keyForm.rate_limit_per_minute || 0)
    }
    if (keyForm.id) {
      await api.patch(`/agent/api-keys/${keyForm.id}`, payload)
      ElMessage.success('API Key 作用域已更新')
    } else {
      const data = await api.post('/agent/api-keys', payload)
      newKey.value = data.key
      ElMessage.success('API Key 已创建，请保存明文')
    }
    keyDialogVisible.value = false
    await loadApiKeys()
  } catch {
    /* ignore */
  } finally {
    keyCreating.value = false
  }
}

async function rotateKey(row) {
  try {
    await ElMessageBox.confirm(`轮换后旧 Key 立即失效，确定轮换「${row.name}」？`, '轮换 API Key', { type: 'warning' })
  } catch {
    return
  }
  try {
    const data = await api.post(`/agent/api-keys/${row.id}/rotate`)
    newKey.value = data.key
    ElMessage.success('API Key 已轮换')
    await loadApiKeys()
  } catch {
    /* ignore */
  }
}

async function revokeKey(row) {
  try {
    await ElMessageBox.confirm(`撤销后使用该 Key 的外部调用将立即失败，确定撤销「${row.name}」？`, '撤销 API Key', { type: 'warning' })
  } catch {
    return
  }
  try {
    await api.delete(`/agent/api-keys/${row.id}`)
    ElMessage.success('API Key 已撤销')
    await loadApiKeys()
  } catch {
    /* ignore */
  }
}

async function copyText(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text)
    } else {
      const area = document.createElement('textarea')
      area.value = text
      area.style.position = 'fixed'
      area.style.opacity = '0'
      document.body.appendChild(area)
      area.select()
      document.execCommand('copy')
      document.body.removeChild(area)
    }
    ElMessage.success('已复制')
  } catch {
    ElMessage.error('复制失败')
  }
}

async function load() {
  loading.value = true
  try {
    const [config, providerList] = await Promise.all([
      api.get('/agent/config'),
      api.get('/agent/providers').catch(() => [])
    ])
    view.value = config
    useDefault.value = config.use_system_default
    const followsSystem = Boolean(config.use_system_default)
    const genConfigured = Boolean(config.user.generation_configured)
    const thinkConfigured = Boolean(config.user.thinking_configured)
    Object.assign(form, {
      provider: config.user.provider || config.system.provider || 'openai-compatible',
      base_url: config.user.base_url || '',
      api_key: config.user.api_key || '',
      model: config.user.model || '',
      generation_configured: genConfigured,
      thinking_configured: thinkConfigured,
      temperature: followsSystem && !genConfigured
        ? (config.system.temperature ?? 0.7)
        : (config.user.temperature ?? config.system.temperature ?? 0.7),
      max_tokens: followsSystem && !genConfigured
        ? (config.system.max_tokens ?? 4096)
        : (config.user.max_tokens ?? config.system.max_tokens ?? 4096),
      context_window: followsSystem && !genConfigured
        ? (config.system.context_window ?? 131072)
        : (config.user.context_window ?? config.system.context_window ?? 131072),
      stream: followsSystem && !genConfigured
        ? (config.system.stream ?? true)
        : (config.user.stream ?? config.system.stream ?? true),
      think: followsSystem && !thinkConfigured
        ? (config.system.think ?? false)
        : (config.user.think ?? config.system.think ?? false),
      thinking_budget: followsSystem && !thinkConfigured
        ? (config.system.thinking_budget ?? 0)
        : (config.user.thinking_budget ?? config.system.thinking_budget ?? 0),
      reasoning_effort: followsSystem && !thinkConfigured
        ? (config.system.reasoning_effort || 'medium')
        : (config.user.reasoning_effort || config.system.reasoning_effort || 'medium'),
      memory_enabled: config.user.memory_enabled ?? config.system.memory_enabled ?? false,
      structured_output_enabled:
        config.user.structured_output_enabled ?? config.effective?.structured_output_enabled ?? false,
      structured_output_fields:
        config.user.structured_output_fields || config.effective?.structured_output_fields || [],
      structured_output_profile_id:
        config.user.structured_output_profile_id || config.effective?.structured_output_profile_id || '',
      system_prompt: config.user.system_prompt || ''
    })
    providers.value = providerList || []
  } catch {
    /* ignore */
  } finally {
    loading.value = false
  }
}

async function fetchModels() {
  fetching.value = true
  try {
    const data = await api.post('/agent/models', {
      provider: form.provider,
      base_url: form.base_url,
      api_key: form.api_key
    })
    models.value = data.models
    ElMessage.success(`获取到 ${data.models.length} 个模型`)
  } catch {
    /* ignore */
  } finally {
    fetching.value = false
  }
}

async function testModel() {
  testing.value = true
  testResult.value = null
  try {
    const payload = useDefault.value
      ? { model_source: 'system' }
      : {
          model_source: 'custom',
          provider: form.provider, base_url: form.base_url, api_key: form.api_key, model: form.model,
          temperature: form.temperature, max_tokens: form.max_tokens, context_window: form.context_window,
          think: form.think, thinking_budget: form.thinking_budget, reasoning_effort: form.reasoning_effort,
          system_prompt: form.system_prompt
        }
    const data = await api.post('/agent/models/test', payload)
    testResult.value = { ok: true, reply: data.reply, elapsed_ms: data.elapsed_ms }
    ElMessage.success('模型可正常对话')
  } catch (error) {
    testResult.value = { ok: false, error: error.message || '测试失败' }
  } finally {
    testing.value = false
  }
}

async function save() {
  if (!validateStructuredFields()) return
  saving.value = true
  try {
    const fields = (form.structured_output_fields || []).map((f) => ({
      name: String(f.name || '').trim(),
      type: f.type || 'string',
      description: f.description || '',
      required: Boolean(f.required)
    }))
    const data = await api.put('/agent/config', {
      ...form,
      generation_configured: useDefault.value ? Boolean(form.generation_configured) : true,
      thinking_configured: useDefault.value ? Boolean(form.thinking_configured) : true,
      structured_output_fields: fields,
      use_system_default: useDefault.value
    })
    view.value = data
    ElMessage.success('Agent 配置已保存')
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
    view.value = await api.delete('/agent/config')
    useDefault.value = true
    ElMessage.success('已恢复跟随系统默认')
    await load()
  } catch {
    /* ignore */
  } finally {
    resetting.value = false
  }
}

onMounted(() => {
  load()
  loadProfiles()
  loadApiKeys()
})
</script>

<style scoped>
.structured-tip {
  font-size: 12px;
  margin: 0 0 10px;
}

.field-editor {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.field-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.structured-panel,
.api-key-panel {
  margin-top: 16px;
}

.structured-panel {
  border: 1px solid var(--app-border);
  border-radius: 12px;
  padding: 14px;
  margin-bottom: 16px;
}

.panel-head,
.api-key-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}

.section-title {
  margin: 0 0 4px;
  font-size: 15px;
}

.panel-head p,
.api-key-head p {
  margin: 0;
  font-size: 12px;
}

.profile-summary {
  border: 1px solid var(--app-border);
  border-radius: 10px;
  padding: 10px 12px;
  margin-bottom: 12px;
  background: #fafbfc;
}

.profile-summary-head {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  align-items: flex-start;
}

.profile-model-line {
  font-size: 12px;
  margin-top: 4px;
}

.profile-fields-view {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 10px;
}

.profile-table {
  margin-top: 12px;
}

.new-key-alert {
  margin-bottom: 12px;
}

.new-key-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
  flex-wrap: wrap;
}

.new-key-row code {
  padding: 4px 8px;
  border-radius: 6px;
  background: #fff;
  word-break: break-all;
}

.mode-switch {
  margin-bottom: 16px;
}

.system-info {
  background: #f8fafc;
  border-radius: 10px;
  padding: 14px;
}

.sys-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.test-result {
  margin-top: 16px;
}

.test-reply {
  font-size: 13px;
  white-space: pre-wrap;
}

.info-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
  margin-top: 10px;
  font-size: 13px;
}

.info-grid div {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.settings-collapse {
  border: 1px solid var(--app-border);
  border-radius: 12px;
  overflow: hidden;
}

.personal-collapse {
  margin-top: 14px;
}

.inline-tip {
  font-size: 12px;
  margin-left: 10px;
}

.settings-collapse :deep(.el-collapse-item__header) {
  padding: 0 14px;
  background: #fafbfc;
}

.settings-collapse :deep(.el-collapse-item__content) {
  padding: 12px 14px;
}

.form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 0 20px;
}

.model-row {
  display: flex;
  gap: 8px;
  width: 100%;
}

.save-bar {
  margin-top: 16px;
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.ai-notice {
  margin-bottom: 12px;
}

.api-key-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.async-task-link {
  font-size: 12px;
  color: var(--app-primary);
  text-decoration: none;
}

.async-task-link:hover {
  text-decoration: underline;
}

.policy-tag {
  margin-right: 4px;
  margin-bottom: 2px;
}

</style>
