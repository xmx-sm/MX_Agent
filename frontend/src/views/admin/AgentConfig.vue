<template>
  <div class="page">
    <h2 class="page-title">Agent 配置</h2>
    <p class="page-desc">大模型与 Embedding 配置独立于系统设置，支持厂商预设、自定义地址与在线获取模型</p>

    <div v-loading="loading">
      <el-tabs v-model="activeTab" class="agent-tabs">
        <el-tab-pane label="对话模型" name="chat">
          <el-collapse v-model="openChat" class="agent-collapse">
            <el-collapse-item title="模型服务" name="model">
              <el-form label-position="top">
                <div class="form-grid">
                  <el-form-item label="模型厂商">
                    <el-select
                      v-model="form['ai.provider']"
                      filterable
                      allow-create
                      default-first-option
                      placeholder="选择或输入厂商"
                      style="width: 100%"
                      @change="onProviderChange('chat')"
                    >
                      <el-option
                        v-for="item in providers"
                        :key="item.value"
                        :label="item.label"
                        :value="item.value"
                      />
                    </el-select>
                  </el-form-item>
                  <el-form-item label="API 地址">
                    <el-input v-model="form['ai.base_url']" placeholder="https://.../v1" />
                  </el-form-item>
                  <el-form-item label="API Key">
                    <el-input v-model="form['ai.api_key']" type="password" show-password placeholder="sk-..." />
                  </el-form-item>
                  <el-form-item label="模型">
                    <div class="model-row">
                      <el-select
                        v-model="form['ai.model']"
                        filterable
                        allow-create
                        default-first-option
                        placeholder="点击右侧获取模型或手动填写"
                        style="flex: 1"
                      >
                        <el-option v-for="name in chatModels" :key="name" :label="name" :value="name" />
                      </el-select>
                      <el-button :loading="fetchingChat" @click="fetchModels('chat')">获取模型</el-button>
                    </div>
                  </el-form-item>
                </div>
              </el-form>
            </el-collapse-item>

            <el-collapse-item title="生成参数" name="generation">
              <div class="form-grid">
                <div v-for="item in genericItems('对话模型')" :key="item.key" class="field">
                  <div class="field-label">{{ item.label }}</div>
                  <div class="field-desc muted">{{ item.description }}</div>
                  <ConfigControl :item="item" v-model="form[item.key]" />
                </div>
              </div>
            </el-collapse-item>
          </el-collapse>
        </el-tab-pane>

        <el-tab-pane label="向量模型" name="embedding">
          <el-collapse v-model="openEmbedding" class="agent-collapse">
            <el-collapse-item title="Embedding 服务" name="model">
              <el-form label-position="top">
                <div class="form-grid">
                  <el-form-item label="模型厂商">
                    <el-select
                      v-model="form['ai.embedding.provider']"
                      filterable
                      allow-create
                      default-first-option
                      placeholder="选择或输入厂商"
                      style="width: 100%"
                      @change="onProviderChange('embedding')"
                    >
                      <el-option
                        v-for="item in providers"
                        :key="item.value"
                        :label="item.label"
                        :value="item.value"
                      />
                    </el-select>
                  </el-form-item>
                  <el-form-item label="API 地址">
                    <el-input v-model="form['ai.embedding.base_url']" placeholder="https://.../v1" />
                  </el-form-item>
                  <el-form-item label="API Key">
                    <el-input
                      v-model="form['ai.embedding.api_key']"
                      type="password"
                      show-password
                      placeholder="sk-..."
                    />
                  </el-form-item>
                  <el-form-item label="Embedding 模型">
                    <div class="model-row">
                      <el-select
                        v-model="form['ai.embedding.model']"
                        filterable
                        allow-create
                        default-first-option
                        placeholder="点击右侧获取模型或手动填写"
                        style="flex: 1"
                      >
                        <el-option v-for="name in embeddingModels" :key="name" :label="name" :value="name" />
                      </el-select>
                      <el-button :loading="fetchingEmbedding" @click="fetchModels('embedding')">
                        获取模型
                      </el-button>
                    </div>
                  </el-form-item>
                </div>
              </el-form>
            </el-collapse-item>

            <el-collapse-item title="向量参数" name="params">
              <div class="form-grid">
                <div v-for="item in genericItems('向量模型')" :key="item.key" class="field">
                  <div class="field-label">{{ item.label }}</div>
                  <div class="field-desc muted">{{ item.description }}</div>
                  <ConfigControl :item="item" v-model="form[item.key]" />
                </div>
              </div>
            </el-collapse-item>
          </el-collapse>
        </el-tab-pane>

        <el-tab-pane label="Scope 默认" name="scope">
          <div class="panel">
            <div class="config-toolbar">
              <div>
                <h3 class="card-title">Scope 默认配置</h3>
                <p class="muted">与 scope/config/schema.py 同名对齐，按模块折叠展示</p>
              </div>
              <div class="grow"></div>
              <el-button size="small" @click="expandScope">全部展开</el-button>
              <el-button size="small" @click="openScope = []">全部收起</el-button>
            </div>
            <el-collapse v-model="openScope" class="scope-collapse">
              <el-collapse-item v-for="group in scopeGroups" :key="group.name" :name="group.name">
                <template #title>
                  <span class="scope-title">{{ group.name }}</span>
                  <span class="muted scope-count">{{ group.items.length }} 项</span>
                </template>
                <div class="form-grid">
                  <div v-for="item in group.items" :key="item.key" class="field">
                    <div class="field-label">{{ item.label }}</div>
                    <div class="field-desc muted">{{ item.description }}</div>
                    <ConfigControl :item="item" v-model="form[item.key]" />
                  </div>
                </div>
              </el-collapse-item>
            </el-collapse>
          </div>
        </el-tab-pane>

        <el-tab-pane label="工具默认" name="tools">
          <ToolPolicyPanel />
        </el-tab-pane>

        <el-tab-pane label="系统凭证" name="system-credentials">
          <SystemCredentialPanel v-if="activeTab === 'system-credentials'" />
        </el-tab-pane>

        <el-tab-pane label="系统 MCP" name="system-mcps">
          <SystemMcpPanel v-if="activeTab === 'system-mcps'" />
        </el-tab-pane>
      </el-tabs>

      <div class="save-bar">
        <el-button type="primary" :loading="saving" @click="save">保存 Agent 配置</el-button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, defineComponent, h, onMounted, reactive, ref, watch } from 'vue'
import { ElInput, ElInputNumber, ElOption, ElSelect, ElSwitch, ElMessage } from 'element-plus'
import { useRoute } from 'vue-router'
import api from '../../utils/api'
import ToolPolicyPanel from '../../components/ToolPolicyPanel.vue'
import SystemCredentialPanel from '../../components/SystemCredentialPanel.vue'
import SystemMcpPanel from '../../components/SystemMcpPanel.vue'

const ConfigControl = defineComponent({
  name: 'ConfigControl',
  props: { item: Object, modelValue: [String, Number, Boolean] },
  emits: ['update:modelValue'],
  setup(props, { emit }) {
    return () => {
      const value = props.modelValue
      const update = (val) => emit('update:modelValue', val)
      if (props.item.value_type === 'bool') {
        return h(ElSwitch, { modelValue: value, 'onUpdate:modelValue': update })
      }
      if (['int', 'float'].includes(props.item.value_type)) {
        return h(ElInputNumber, {
          modelValue: value,
          min: 0,
          step: props.item.value_type === 'float' ? 0.1 : 1,
          precision: props.item.value_type === 'float' ? 2 : 0,
          controlsPosition: 'right',
          'onUpdate:modelValue': update,
          style: 'width: 180px'
        })
      }
      if (props.item.secret) {
        return h(ElInput, {
          modelValue: value,
          type: 'password',
          showPassword: true,
          'onUpdate:modelValue': update
        })
      }
      if (props.item.key === 'default_role') {
        return h(ElSelect, { modelValue: value, 'onUpdate:modelValue': update }, () => [
          h(ElOption, { label: '普通用户', value: 'user' }),
          h(ElOption, { label: '管理员', value: 'admin' })
        ])
      }
      return h(ElInput, { modelValue: value, 'onUpdate:modelValue': update })
    }
  }
})

const route = useRoute()
const initialTab = String(route.query.tab || '')
const activeTab = ref(['chat', 'embedding', 'scope', 'tools', 'system-credentials', 'system-mcps'].includes(initialTab) ? initialTab : 'chat')
watch(
  () => route.query.tab,
  (tab) => {
    const value = String(tab || '')
    if (['chat', 'embedding', 'scope', 'tools', 'system-credentials', 'system-mcps'].includes(value)) {
      activeTab.value = value
    }
  }
)
const openChat = ref(['model', 'generation'])
const openEmbedding = ref(['model', 'params'])
const openScope = ref([])
const loading = ref(false)
const saving = ref(false)
const fetchingChat = ref(false)
const fetchingEmbedding = ref(false)
const items = ref([])
const providers = ref([])
const chatModels = ref([])
const embeddingModels = ref([])
const form = reactive({})

const CHAT_SPECIAL = ['ai.provider', 'ai.base_url', 'ai.api_key', 'ai.model']
const EMBEDDING_SPECIAL = [
  'ai.embedding.provider',
  'ai.embedding.base_url',
  'ai.embedding.api_key',
  'ai.embedding.model'
]

function scopeGroupOf(key) {
  if (key.startsWith('agent.context.')) return '上下文压缩'
  if (key.startsWith('agent.injection.')) return '运行时注入'
  if (key.startsWith('agent.offload.')) return '上下文卸载'
  if (key.startsWith('rag.')) return 'RAG 检索'
  if (key.startsWith(('agent.skills.'))) return '能力开关'
  if (key.startsWith('agent.plan.')) return '能力开关'
  if (key.startsWith('agent.mcp.')) return '能力开关'
  return '其他'
}

const scopeGroups = computed(() => {
  const order = ['上下文压缩', '运行时注入', '上下文卸载', '能力开关', 'RAG 检索', '其他']
  const map = new Map()
  for (const item of genericItems('Scope')) {
    const name = scopeGroupOf(item.key)
    if (!map.has(name)) map.set(name, { name, items: [] })
    map.get(name).items.push(item)
  }
  return [...map.values()].sort(
    (a, b) => order.indexOf(a.name) - order.indexOf(b.name)
  )
})

function expandScope() {
  openScope.value = scopeGroups.value.map((group) => group.name)
}

function genericItems(group) {
  const special = group === '对话模型' ? CHAT_SPECIAL : group === '向量模型' ? EMBEDDING_SPECIAL : []
  return items.value.filter((item) => item.group === group && !special.includes(item.key))
}

function onProviderChange(kind) {
  const providerKey = kind === 'chat' ? 'ai.provider' : 'ai.embedding.provider'
  const baseUrlKey = kind === 'chat' ? 'ai.base_url' : 'ai.embedding.base_url'
  const provider = providers.value.find((item) => item.value === form[providerKey])
  if (provider && provider.base_url) {
    form[baseUrlKey] = provider.base_url
  }
  if (kind === 'chat') chatModels.value = []
  else embeddingModels.value = []
}

async function fetchModels(kind) {
  const isChat = kind === 'chat'
  const flag = isChat ? fetchingChat : fetchingEmbedding
  flag.value = true
  try {
    const data = await api.post('/admin/agent/models', {
      provider: form[isChat ? 'ai.provider' : 'ai.embedding.provider'] || '',
      base_url: form[isChat ? 'ai.base_url' : 'ai.embedding.base_url'] || '',
      api_key: form[isChat ? 'ai.api_key' : 'ai.embedding.api_key'] || '',
      key_config: isChat ? 'ai.api_key' : 'ai.embedding.api_key'
    })
    if (isChat) chatModels.value = data.models
    else embeddingModels.value = data.models
    ElMessage.success(`获取到 ${data.models.length} 个模型`)
  } catch {
    /* ignore */
  } finally {
    flag.value = false
  }
}

async function load() {
  loading.value = true
  try {
    const [configs, providerList] = await Promise.all([
      api.get('/admin/configs', { params: { domain: 'agent' } }),
      api.get('/admin/agent/providers')
    ])
    items.value = configs
    providers.value = providerList
    for (const item of configs) form[item.key] = item.value
  } catch {
    /* ignore */
  } finally {
    loading.value = false
  }
}

async function save() {
  saving.value = true
  try {
    for (const item of items.value) {
      if (item.secret && form[item.key] === '******') continue
      if (form[item.key] === item.value) continue
      await api.put(`/admin/configs/${item.key}`, { value: form[item.key] })
    }
    ElMessage.success('Agent 配置已保存')
    await load()
  } catch {
    /* ignore */
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.card-title {
  margin: 0 0 14px;
  font-size: 15px;
}

.form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 16px 20px;
}

.field-label {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 4px;
}

.field-desc {
  font-size: 12px;
  margin-bottom: 8px;
  min-height: 16px;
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
}

.agent-tabs :deep(.el-tabs__header) {
  margin-bottom: 14px;
}

.config-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}

.config-toolbar .card-title {
  margin-bottom: 2px;
}

.agent-collapse,
.scope-collapse {
  border: 1px solid var(--app-border);
  border-radius: 12px;
  overflow: hidden;
  background: #fff;
}

.agent-collapse :deep(.el-collapse-item__header),
.scope-collapse :deep(.el-collapse-item__header) {
  padding: 0 16px;
  background: #fafbfc;
}

.agent-collapse :deep(.el-collapse-item__content),
.scope-collapse :deep(.el-collapse-item__content) {
  padding: 0 16px 14px;
}

.scope-title {
  font-weight: 700;
  font-size: 14px;
  margin-right: 8px;
}

.scope-count {
  font-size: 12px;
}
</style>
