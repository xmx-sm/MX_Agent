<template>
  <div class="page">
    <h2 class="page-title">管理下级</h2>
    <p class="page-desc">AI 工具权限：上级只能在超管授予的范围内收窄，不能给下级新增工具</p>

    <div v-if="approvals.length" class="panel approval-panel">
      <h3 class="approval-title">待审批的工具申请</h3>
      <div v-for="item in approvals" :key="item.id" class="approval-item">
        <div>
          <b>{{ item.user_name }}</b>
          <span class="muted"> 申请使用 {{ item.tool_name || item.tool_group }}</span>
          <span v-if="item.reason" class="muted"> · {{ item.reason }}</span>
        </div>
        <div class="approval-actions">
          <el-button size="small" type="success" @click="decide(item, true)">通过</el-button>
          <el-button size="small" type="danger" plain @click="decide(item, false)">拒绝</el-button>
        </div>
      </div>
    </div>

    <div class="panel" v-loading="loading">
      <div v-for="member in members" :key="member.id" class="member-card">
        <div class="member-head">
          <div class="member-avatar">{{ (member.nickname || member.username).slice(0, 1) }}</div>
          <div class="grow">
            <div class="member-name">
              {{ member.nickname }}
              <span class="muted">@{{ member.username }}</span>
            </div>
            <div class="member-tags">
              <el-tag size="small" effect="plain">{{ roleLabel(member.role) }}</el-tag>
              <el-tag size="small" :type="member.mode === 'all' ? 'success' : 'warning'" effect="light">
                {{ member.mode === 'all' ? '全部工具' : '按清单授权' }}
              </el-tag>
              <span class="muted">{{ member.enabled_count }}/{{ member.total_count }} 个工具可用</span>
            </div>
          </div>
          <el-button
            v-if="member.mode === 'all'"
            size="small"
            plain
            :loading="tighteningId === member.id"
            @click="tighten(member)"
          >
            收紧为清单
          </el-button>
          <el-button plain size="small" @click="openResources(member)">凭证 / MCP 配置</el-button>
          <el-button type="danger" plain size="small" @click="openAdjust(member)">收窄工具</el-button>
        </div>
      </div>
      <el-empty v-if="!members.length && !loading" description="暂无下属成员" />
    </div>

    <el-dialog v-model="dialogVisible" title="收窄下级 AI 工具" :width="isMobile ? '94%' : '620px'">
      <div v-if="target" class="adjust-body">
        <div class="bulk-bar">
          <div class="bulk-group">
            <span class="bulk-title">工具可使用</span>
            <el-button size="small" :loading="savingKey === 'bulk:available:on'" @click="bulkTeam('available', true)">一键开启所有</el-button>
            <el-button size="small" :loading="savingKey === 'bulk:available:off'" @click="bulkTeam('available', false)">一键关闭所有</el-button>
          </div>
          <div class="bulk-group">
            <span class="bulk-title">工具审批</span>
            <el-button size="small" :loading="savingKey === 'bulk:approval:on'" @click="bulkTeam('approval', true)">一键开启所有</el-button>
            <el-button size="small" :loading="savingKey === 'bulk:approval:off'" @click="bulkTeam('approval', false)">一键关闭所有</el-button>
          </div>
        </div>
        <p class="muted">
          正在调整：<b>{{ target.nickname }}</b>。关闭后该工具对下级立即不可用；重新打开只能恢复到超管授权范围。
        </p>
        <div v-for="group in target.groups" :key="group.name" class="tool-group">
          <div class="tool-group-head">
            <b>{{ group.label }}</b>
            <div class="group-actions">
              <span class="muted">
                {{ group.tools.filter((t) => t.enabled).length }}/{{ group.tools.length }}
              </span>
              <el-switch
                :model-value="group.tools.some((t) => t.enabled)"
                :disabled="savingKey === `${group.name}:__group__`"
                size="small"
                @change="(checked) => toggleGroup(group, checked)"
              />
            </div>
          </div>
          <div class="tool-list">
            <div v-for="tool in group.tools" :key="tool.name" class="tool-item">
              <div>
                <div class="tool-name">{{ tool.label }}</div>
                <div class="muted tool-desc">{{ tool.description }}</div>
              </div>
              <div class="tool-actions">
                <el-tag v-if="!tool.granted" size="small" type="info" effect="plain">未授权</el-tag>
                <el-tag
                  v-if="tool.require_approval"
                  size="small"
                  :type="tool.approval_status === 'approved' ? 'success' : tool.approval_status === 'denied' ? 'danger' : 'warning'"
                  effect="plain"
                >
                  {{ approvalStatusLabel(tool) }}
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
                  :disabled="!tool.granted || savingKey === `${group.name}:${tool.name}:approval`"
                  @change="(checked) => setToolApproval(group, tool, checked)"
                />
              </div>
            </div>
          </div>
        </div>
      </div>
      <template #footer>
        <el-button @click="dialogVisible = false">关闭</el-button>
      </template>
    </el-dialog>

    <TeamResourcesDialog v-model="resourcesVisible" :target="resourceTarget" />
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../utils/api'
import TeamResourcesDialog from '../components/TeamResourcesDialog.vue'

const isMobile = ref(window.innerWidth < 768)
const loading = ref(false)
const members = ref([])
const approvals = ref([])
const dialogVisible = ref(false)
const target = ref(null)
const savingKey = ref('')
const tighteningId = ref('')
const resourcesVisible = ref(false)
const resourceTarget = ref(null)

const roleLabels = { super_admin: '超级管理员', admin: '管理员', user: '普通用户' }
function roleLabel(role) {
  return roleLabels[role] || role
}

function approvalStatusLabel(tool) {
  if (!tool.require_approval) return ''
  if (tool.approval_status === 'approved') return '审批已通过'
  if (tool.approval_status === 'denied') return '审批已拒绝'
  return '待审批'
}

async function load() {
  loading.value = true
  try {
    const [team, pending] = await Promise.all([
      api.get('/tools/team'),
      api.get('/tools/approvals').catch(() => [])
    ])
    members.value = team
    approvals.value = pending
  } catch {
    /* ignore */
  } finally {
    loading.value = false
  }
}

function openAdjust(member) {
  target.value = member
  dialogVisible.value = true
}

function openResources(member) {
  resourceTarget.value = member
  resourcesVisible.value = true
}

async function decide(item, approve) {
  try {
    await api.post(`/tools/approvals/${item.id}/decide`, { approve })
    ElMessage.success(approve ? '已通过' : '已拒绝')
    await load()
  } catch {
    /* ignore */
  }
}

async function tighten(member) {
  tighteningId.value = member.id
  try {
    const view = await api.post(`/tools/team/${member.id}/tighten`)
    Object.assign(member, {
      mode: view.mode,
      enabled_count: view.enabled_count,
      total_count: view.total_count,
      groups: view.groups
    })
    ElMessage.success('已切换为按清单授权')
  } catch {
    /* ignore */
  } finally {
    tighteningId.value = ''
  }
}

function applyTargetView(view) {
  target.value = {
    ...target.value,
    mode: view.mode,
    enabled_count: view.enabled_count,
    total_count: view.total_count,
    groups: view.groups
  }
  const index = members.value.findIndex((item) => item.id === target.value.id)
  if (index >= 0) members.value[index] = target.value
}

async function bulkTeam(scope, enabled) {
  savingKey.value = `bulk:${scope}:${enabled ? 'on' : 'off'}`
  try {
    const view = await api.post(`/tools/team/${target.value.id}/bulk`, { scope, enabled })
    applyTargetView(view)
    if (scope === 'available') ElMessage.success(enabled ? '已一键开启所有工具' : '已一键关闭所有工具')
    else ElMessage.success(enabled ? '已一键开启所有审批' : '已一键关闭审批要求')
  } catch {
    /* ignore */
  } finally {
    savingKey.value = ''
  }
}

async function toggleGroup(group, checked) {
  savingKey.value = `${group.name}:__group__`
  try {
    const view = await api.post(`/tools/team/${target.value.id}/narrow`, {
      group: group.name,
      tool: '',
      enabled: checked
    })
    target.value.mode = view.mode
    target.value.enabled_count = view.enabled_count
    target.value.total_count = view.total_count
    target.value.groups = view.groups
    const index = members.value.findIndex((item) => item.id === target.value.id)
    if (index >= 0) members.value[index] = target.value
    ElMessage.success(checked ? '已开启该工具组' : '已关闭该工具组')
  } catch {
    /* ignore */
  } finally {
    savingKey.value = ''
  }
}

async function toggleTool(group, tool, checked) {
  const key = `${group.name}:${tool.name}`
  savingKey.value = key
  try {
    const view = await api.post(`/tools/team/${target.value.id}/narrow`, {
      group: group.name,
      tool: tool.name,
      enabled: checked
    })
    target.value = {
      ...target.value,
      mode: view.mode,
      enabled_count: view.enabled_count,
      total_count: view.total_count,
      groups: view.groups
    }
    const index = members.value.findIndex((item) => item.id === target.value.id)
    if (index >= 0) members.value[index] = target.value
    ElMessage.success(checked ? '已恢复该工具可用' : '已关闭该工具可用')
  } catch {
    /* ignore */
  } finally {
    savingKey.value = ''
  }
}

async function setToolApproval(group, tool, checked) {
  const key = `${group.name}:${tool.name}:approval`
  savingKey.value = key
  try {
    const view = await api.post(`/tools/team/${target.value.id}/approval-required`, {
      group: group.name,
      tool: tool.name,
      require_approval: checked
    })
    target.value = {
      ...target.value,
      mode: view.mode,
      enabled_count: view.enabled_count,
      total_count: view.total_count,
      groups: view.groups
    }
    const index = members.value.findIndex((item) => item.id === target.value.id)
    if (index >= 0) members.value[index] = target.value
    ElMessage.success(checked ? '已设为需审批' : '已取消审批要求')
  } catch {
    /* ignore */
  } finally {
    savingKey.value = ''
  }
}

onMounted(load)
</script>

<style scoped>
.approval-panel {
  margin-bottom: 16px;
}

.approval-title {
  margin: 0 0 12px;
  font-size: 15px;
}

.approval-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 0;
  border-bottom: 1px dashed var(--app-border);
  flex-wrap: wrap;
}

.approval-item:last-child {
  border-bottom: none;
}

.approval-actions {
  display: flex;
  gap: 8px;
}

.member-card {
  border-bottom: 1px dashed var(--app-border);
  padding: 14px 0;
}

.member-card:first-child {
  padding-top: 0;
}

.member-card:last-child {
  border-bottom: none;
  padding-bottom: 0;
}

.member-head {
  display: flex;
  align-items: center;
  gap: 10px;
}

.member-avatar {
  width: 38px;
  height: 38px;
  border-radius: 50%;
  background: #dbeafe;
  color: #1d4ed8;
  display: grid;
  place-items: center;
  font-weight: 700;
  flex: none;
}

.member-name {
  font-weight: 600;
  font-size: 14px;
}

.member-tags {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 5px;
  align-items: center;
}

.adjust-body {
  max-height: 58vh;
  overflow-y: auto;
}

.tool-group {
  border: 1px solid var(--app-border);
  border-radius: 10px;
  padding: 12px;
  margin-bottom: 12px;
}

.tool-group-head {
  display: flex;
  justify-content: space-between;
  margin-bottom: 8px;
}

.tool-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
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

.group-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

@media (max-width: 767px) {
  .member-head {
    flex-wrap: wrap;
  }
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
