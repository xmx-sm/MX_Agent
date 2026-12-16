<template>
  <div class="page">
    <h2 class="page-title">公司默认配置</h2>
    <p class="page-desc">为本公司设置专属默认（模型 / Agent / 工具 / 邮箱 / RAG / 出站访问策略）。未覆盖的项自动跟随全局默认；成员个人配置仍优先。</p>

    <div v-if="auth.isSuperAdmin" class="company-picker">
      <span class="muted">选择公司</span>
      <el-select v-model="tenantId" placeholder="请选择要配置的公司" style="width: 240px" @change="load">
        <el-option v-for="t in tenants" :key="t.id" :label="t.name" :value="t.id" />
      </el-select>
    </div>

    <el-alert class="runtime-note" type="info" :closable="false"
      title="优先级：成员个人配置 > 公司默认 > 全局默认"
      description="覆盖仅对本公司内“跟随系统默认”的成员生效；平台安全 / 注册 / 限流等项由平台超管统一管理，不在此列。" />

    <div v-loading="loading">
      <div class="config-toolbar">
        <span class="muted">共 {{ configs.length }} 项，已覆盖 {{ overriddenCount }} 项</span>
        <div class="grow"></div>
        <el-button size="small" @click="expandAll">全部展开</el-button>
        <el-button size="small" @click="collapseAll">全部收起</el-button>
      </div>
      <el-collapse v-model="openGroups" class="config-collapse">
        <el-collapse-item v-for="group in groups" :key="group.name" :name="group.name">
          <template #title>
            <span class="collapse-title">{{ group.name }}</span>
            <span class="muted collapse-count">{{ group.items.length }} 项</span>
          </template>
          <div v-for="item in group.items" :key="item.key" class="config-row">
            <div class="config-info">
              <div class="config-label">
                {{ item.label || item.key }}
                <el-tag v-if="item.overridden" size="small" type="warning" effect="plain">公司专属</el-tag>
              </div>
              <div class="muted">{{ item.description }}</div>
              <code class="config-key">{{ item.key }} · 全局默认 {{ item.global_value }}</code>
            </div>
            <div class="config-control">
              <el-switch v-if="item.value_type === 'bool'" v-model="item.value" />
              <el-input-number
                v-else-if="item.value_type === 'int' || item.value_type === 'float'"
                v-model="item.value" :min="item.min ?? 0" :max="item.max"
                :step="item.value_type === 'float' ? 0.1 : 1"
                :precision="item.value_type === 'float' ? 2 : 0"
                controls-position="right" style="width: 150px"
              />
              <el-select
                v-else-if="item.key === 'security.outbound_url_mode'"
                v-model="item.value"
                style="width: 190px"
              >
                <el-option label="不限制（关闭）" value="off" />
                <el-option label="黑名单拦截" value="blacklist" />
                <el-option label="仅允许白名单" value="whitelist" />
              </el-select>
              <el-input
                v-else-if="isMultiline(item)"
                v-model="item.value"
                type="textarea"
                :rows="3"
                placeholder="每行一个域名或 URL 前缀"
                style="width: 320px"
              />
              <el-input v-else-if="item.secret" v-model="item.value" type="password" show-password style="width: 220px" />
              <el-input v-else v-model="item.value" style="width: 220px" />
              <el-button type="primary" :loading="savingKey === item.key" @click="save(item)">保存</el-button>
              <el-button :loading="resettingKey === item.key" :disabled="!item.overridden" @click="reset(item)">
                回退全局
              </el-button>
            </div>
          </div>
        </el-collapse-item>
      </el-collapse>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../../utils/api'
import { useAuthStore } from '../../stores/auth'

const auth = useAuthStore()
const tenants = ref([])
const tenantId = ref('')
const configs = ref([])
const loading = ref(false)
const savingKey = ref('')
const resettingKey = ref('')
const openGroups = ref([])

const groups = computed(() => {
  const map = new Map()
  for (const item of configs.value) {
    const name = item.group || '其他'
    if (!map.has(name)) map.set(name, { name, items: [] })
    map.get(name).items.push(item)
  }
  return [...map.values()]
})
const overriddenCount = computed(() => configs.value.filter((i) => i.overridden).length)

function isMultiline(item) {
  return (
    item.key === 'security.outbound_url_whitelist' ||
    item.key === 'security.outbound_url_blacklist' ||
    item.key.endsWith('.allowed_tables') ||
    item.key.endsWith('.allowed_databases') ||
    item.key.endsWith('.denied_tables') ||
    item.key.endsWith('.denied_databases')
  )
}

async function init() {
  if (auth.isSuperAdmin) {
    try { tenants.value = await api.get('/admin/tenants') } catch { tenants.value = [] }
    if (!tenantId.value) return
  }
  await load()
}

function tenantParams() {
  return auth.isSuperAdmin && tenantId.value ? { tenant_id: tenantId.value } : {}
}

async function load() {
  if (auth.isSuperAdmin && !tenantId.value) {
    configs.value = []
    return
  }
  loading.value = true
  try {
    configs.value = await api.get('/tenant/configs', { params: tenantParams() })
    if (!openGroups.value.length) {
      const names = groups.value.slice(0, 2).map((g) => g.name)
      for (const extra of ['文件访问', '出站访问']) {
        if (groups.value.some((g) => g.name === extra) && !names.includes(extra)) {
          names.push(extra)
        }
      }
      openGroups.value = names
    }
  } catch { /* ignore */ } finally { loading.value = false }
}
function expandAll() { openGroups.value = groups.value.map((g) => g.name) }
function collapseAll() { openGroups.value = [] }

async function save(item) {
  savingKey.value = item.key
  try {
    await api.put(`/tenant/configs/${item.key}`, { value: item.value }, { params: tenantParams() })
    item.overridden = true
    ElMessage.success(`${item.label || item.key} 已设为公司默认`)
  } catch { /* ignore */ } finally { savingKey.value = '' }
}
async function reset(item) {
  resettingKey.value = item.key
  try {
    await api.post(`/tenant/configs/${item.key}/reset`, null, { params: tenantParams() })
    item.overridden = false
    item.value = item.global_value
    ElMessage.success(`${item.label || item.key} 已回退全局默认`)
  } catch { /* ignore */ } finally { resettingKey.value = '' }
}
onMounted(init)
</script>

<style scoped>
.company-picker { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; }
.runtime-note { margin-bottom: 12px; }
.config-toolbar { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; flex-wrap: wrap; }
.grow { flex: 1; }
.config-collapse { border: 1px solid var(--app-border); border-radius: 12px; overflow: hidden; background: #fff; }
.config-collapse :deep(.el-collapse-item__header) { padding: 0 16px; background: #fafbfc; }
.config-collapse :deep(.el-collapse-item__content) { padding: 0 16px 12px; }
.collapse-title { font-weight: 700; font-size: 14px; margin-right: 8px; }
.collapse-count { font-size: 12px; }
.config-row { display: flex; align-items: center; justify-content: space-between; gap: 18px; padding: 14px 0; border-bottom: 1px dashed var(--app-border); }
.config-row:last-child { border-bottom: none; }
.config-label { font-weight: 600; font-size: 14px; display: flex; align-items: center; gap: 8px; }
.config-key { display: inline-block; margin-top: 6px; font-size: 11.5px; color: #64748b; background: #f1f5f9; border-radius: 5px; padding: 1px 6px; }
.config-control { display: flex; align-items: center; gap: 10px; flex: none; }
@media (max-width: 767px) {
  .config-row { flex-direction: column; align-items: flex-start; gap: 10px; }
  .config-control { width: 100%; }
}
</style>