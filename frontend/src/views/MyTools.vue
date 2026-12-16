<template>
  <div class="page">
    <h2 class="page-title">我的工具</h2>
    <p class="page-desc">默认全部 AI 工具可用；「可使用」与「需审批」相互独立，工具可使用仍需审批通过后才实际生效</p>

    <div class="config-links">
      <span class="muted">配置入口：</span>
      <router-link to="/tool-settings">工具配置</router-link>
      <router-link to="/agent-settings">Agent 设置</router-link>
      <router-link to="/agent-subagents">子智能体</router-link>
      <router-link to="/agent-scheduled">定时任务</router-link>
      <router-link to="/agent-skills">Skills</router-link>
      <router-link to="/agent-mcp">MCP</router-link>
      <router-link to="/agent-a2a">A2A 协作</router-link>
      <router-link to="/agent-knowledge">知识库</router-link>
    </div>

    <div class="panel" v-loading="loading">
      <div class="bulk-bar">
        <div class="bulk-group">
          <span class="bulk-title">工具可使用</span>
          <el-button size="small" :loading="bulkKey === 'available:on'" @click="bulk('available', true)">一键开启所有</el-button>
          <el-button size="small" :loading="bulkKey === 'available:off'" @click="bulk('available', false)">一键关闭所有</el-button>
        </div>
        <div class="bulk-group">
          <span class="bulk-title">工具审批</span>
          <el-button size="small" :loading="bulkKey === 'approval:on'" @click="bulk('approval', true)">一键开启所有</el-button>
          <el-button size="small" :loading="bulkKey === 'approval:off'" @click="bulk('approval', false)">一键关闭所有</el-button>
        </div>
      </div>
      <div v-for="group in groups" :key="group.name" class="tool-group">
        <div class="tool-group-head">
          <b>{{ group.label }}</b>
          <div class="group-head-right">
            <router-link v-if="configTarget(group)" :to="configTarget(group)" class="config-link">
              {{ configTarget(group).label }}
            </router-link>
            <span class="muted">{{ group.tools.filter((t) => t.enabled).length }}/{{ group.tools.length }}</span>
          </div>
        </div>
        <div class="muted group-desc">{{ group.description }}</div>
        <div class="tool-list">
          <div v-for="tool in group.tools" :key="tool.name" class="tool-item">
            <div>
              <div class="tool-name">{{ tool.label }}</div>
              <div class="muted tool-desc">{{ tool.description }}</div>
            </div>
            <div class="tool-actions">
              <el-tag v-if="!tool.granted" size="small" type="info" effect="plain">未授权</el-tag>
              <el-tag v-else-if="tool.require_approval" size="small" type="warning" effect="plain">
                需审批<template v-if="tool.approval_locked"> · 上级要求</template>
              </el-tag>
              <span class="switch-label">可使用</span>
              <el-switch
                :model-value="tool.available"
                :disabled="!tool.granted || savingKey === `${group.name}:${tool.name}`"
                @change="(checked) => toggleTool(group, tool, checked)"
              />
              <span class="switch-label">需审批</span>
              <el-switch
                :model-value="tool.require_approval"
                :disabled="!tool.granted || tool.approval_locked || savingKey === `${group.name}:${tool.name}:approval`"
                @change="(checked) => toggleApproval(group, tool, checked)"
              />
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../utils/api'

const loading = ref(false)
const savingKey = ref('')
const bulkKey = ref('')
const requestingKey = ref('')
const groups = ref([])

const CONFIG_TARGETS = {
  mail: { label: '配置邮箱', path: '/tool-settings', query: { tab: 'email' } },
  db: { label: '配置数据库', path: '/tool-settings', query: { tab: 'db' } },
  mcp: { label: '配置 MCP', path: '/agent-mcp' },
  a2a: { label: '配置伙伴', path: '/agent-a2a' },
  rag: { label: '配置知识库', path: '/agent-knowledge' },
  subagent: { label: '管理子智能体', path: '/agent-subagents' },
  credential: { label: '配置凭证', path: '/agent-settings' },
  automation: { label: '管理定时任务', path: '/agent-scheduled' },
  a2a_config: { label: '配置伙伴', path: '/agent-a2a' },
  mcp_config: { label: '配置 MCP', path: '/agent-mcp' },
  skill_config: { label: '管理 Skills', path: '/agent-skills' },
  knowledge: { label: '管理知识库', path: '/agent-knowledge' }
}

function configTarget(group) {
  return CONFIG_TARGETS[group.name] || null
}

async function load() {
  loading.value = true
  try {
    const data = await api.get('/tools/mine')
    groups.value = data.groups || []
  } catch {
    /* ignore */
  } finally {
    loading.value = false
  }
}

async function requestTool(group, tool) {
  requestingKey.value = `${group.name}:${tool.name}`
  try {
    const data = await api.post('/tools/mine/request', {
      group: group.name,
      tool: tool.name,
      reason: ''
    })
    groups.value = data.groups || []
    ElMessage.success('申请已提交，等待审批')
  } catch {
    /* ignore */
  } finally {
    requestingKey.value = ''
  }
}

async function toggleTool(group, tool, checked) {
  savingKey.value = `${group.name}:${tool.name}`
  try {
    const data = await api.post('/tools/mine/narrow', {
      group: group.name,
      tool: tool.name,
      enabled: checked
    })
    groups.value = data.groups || []
    ElMessage.success(checked ? '已恢复该工具' : '已关闭该工具')
  } catch {
    /* ignore */
  } finally {
    savingKey.value = ''
  }
}

async function toggleApproval(group, tool, checked) {
  savingKey.value = `${group.name}:${tool.name}:approval`
  try {
    const data = await api.post('/tools/mine/approval-required', {
      group: group.name,
      tool: tool.name,
      require_approval: checked
    })
    groups.value = data.groups || []
    ElMessage.success(checked ? '已设为需审批（调用时需你确认）' : '已取消个人审批要求')
  } catch {
    /* ignore */
  } finally {
    savingKey.value = ''
  }
}

async function bulk(scope, enabled) {
  bulkKey.value = `${scope}:${enabled ? 'on' : 'off'}`
  try {
    const data = await api.post('/tools/mine/bulk', { scope, enabled })
    groups.value = data.groups || []
    if (scope === 'available') ElMessage.success(enabled ? '已一键开启所有工具' : '已一键关闭所有工具')
    else ElMessage.success(enabled ? '已一键开启所有审批' : '已一键关闭个人审批要求')
  } catch {
    /* ignore */
  } finally {
    bulkKey.value = ''
  }
}

onMounted(load)
</script>

<style scoped>
.tool-group {
  border: 1px solid var(--app-border);
  border-radius: 10px;
  padding: 12px;
  margin-bottom: 10px;
}

.config-links {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
  font-size: 13px;
}

.config-links a,
.config-link {
  color: var(--app-primary);
  text-decoration: none;
}

.config-links a:hover,
.config-link:hover {
  text-decoration: underline;
}

.config-link {
  font-size: 12px;
}

.group-head-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.tool-group-head {
  display: flex;
  justify-content: space-between;
  margin-bottom: 4px;
}

.group-desc {
  font-size: 12px;
  margin-bottom: 8px;
}

.tool-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.tool-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.tool-name {
  font-size: 13.5px;
  font-weight: 500;
}

.tool-desc {
  font-size: 11.5px;
}

.tool-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  justify-content: flex-end;
}

.switch-label {
  font-size: 12px;
  color: #475569;
  white-space: nowrap;
}

.bulk-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 10px 20px;
  padding: 10px 12px;
  margin-bottom: 12px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: #fafbfc;
}

.bulk-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.bulk-title {
  font-size: 12px;
  font-weight: 600;
  color: #475569;
}

</style>
