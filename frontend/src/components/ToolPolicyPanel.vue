<template>
  <div v-loading="loading">
    <div class="panel">
      <h3 class="card-title">新用户默认工具权限</h3>
      <p class="muted">只影响之后新注册/新建的账号；存量用户请在「用户管理 → AI 工具」单独调整。</p>
      <el-radio-group v-model="mode" class="mode-switch">
        <el-radio-button value="all">全部工具（默认）</el-radio-button>
        <el-radio-button value="custom">按清单授权</el-radio-button>
      </el-radio-group>
      <p class="muted mode-desc">
        {{ mode === 'all'
          ? '新用户默认拥有全部 AI 工具。「可使用」与「需审批」相互独立，可使用不代表不需要审批。'
          : '新用户只可使用下方开启「可使用」的工具/工具组；「需审批」独立生效。' }}
      </p>

      <div class="bulk-bar">
        <div class="bulk-group">
          <span class="bulk-title">工具可使用</span>
          <el-button size="small" @click="enableAllTools">一键开启所有</el-button>
          <el-button size="small" @click="disableAllTools">一键关闭所有</el-button>
        </div>
        <div class="bulk-group">
          <span class="bulk-title">工具审批</span>
          <el-button size="small" @click="enableAllApprovals">一键开启所有</el-button>
          <el-button size="small" @click="disableAllApprovals">一键关闭所有</el-button>
        </div>
      </div>

      <div class="tool-groups">
        <div v-for="group in groups" :key="group.name" class="tool-group">
          <div class="tool-group-head">
            <el-checkbox
              v-if="mode === 'custom'"
              :model-value="isGroupSelected(group)"
              @change="(checked) => toggleGroup(group, checked)"
            >
              <b>{{ group.label }}</b>
            </el-checkbox>
            <b v-else>{{ group.label }}</b>
            <span class="muted">{{ group.tools.length }} 项</span>
          </div>
          <div class="muted group-desc">{{ group.description }}</div>
          <div class="tool-list">
            <div v-for="tool in group.tools" :key="tool.name" class="tool-item">
              <div class="tool-main">
                <div class="tool-name">{{ tool.label }}</div>
                <div class="muted tool-desc">{{ tool.description }}</div>
              </div>
              <div class="tool-switches">
                <span class="switch-label">可使用</span>
                <el-switch
                  :model-value="mode === 'custom' ? isToolSelected(group, tool) : true"
                  :disabled="mode !== 'custom'"
                  @change="(checked) => toggleTool(group, tool, checked)"
                />
                <span class="switch-label">需审批</span>
                <el-switch
                  :model-value="isApprovalSelected(group, tool)"
                  @change="(checked) => toggleApproval(group, tool, checked)"
                />
              </div>
            </div>
          </div>
        </div>
      </div>

      <div class="save-bar">
        <el-button type="primary" :loading="saving" @click="save">保存默认策略</el-button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../utils/api'

const loading = ref(false)
const saving = ref(false)
const mode = ref('all')
const groups = ref([])
const selected = ref(new Set())
const selectedApprovals = ref(new Set())

function key(group, tool = '') {
  return `${group}|${tool}`
}

function isApprovalSelected(group, tool) {
  return selectedApprovals.value.has(key(group.name, tool.name))
}

function toggleApproval(group, tool, checked) {
  const next = new Set(selectedApprovals.value)
  if (checked) next.add(key(group.name, tool.name))
  else next.delete(key(group.name, tool.name))
  selectedApprovals.value = next
}

function isGroupSelected(group) {
  return selected.value.has(key(group.name))
}

function isToolSelected(group, tool) {
  return selected.value.has(key(group.name)) || selected.value.has(key(group.name, tool.name))
}

function toggleGroup(group, checked) {
  const next = new Set(selected.value)
  next.delete(key(group.name))
  for (const tool of group.tools) next.delete(key(group.name, tool.name))
  if (checked) next.add(key(group.name))
  selected.value = next
}

function toggleTool(group, tool, checked) {
  const next = new Set(selected.value)
  if (next.has(key(group.name))) {
    next.delete(key(group.name))
    for (const item of group.tools) next.add(key(group.name, item.name))
  }
  if (checked) next.add(key(group.name, tool.name))
  else next.delete(key(group.name, tool.name))
  selected.value = next
}

function readSelection(data) {
  const next = new Set()
  for (const group of data.groups || []) {
    if (group.granted) {
      next.add(key(group.name))
      continue
    }
    for (const tool of group.tools || []) {
      if (tool.granted) next.add(key(group.name, tool.name))
    }
  }
  selected.value = next
}

function selectAll() {
  const next = new Set()
  for (const group of groups.value) next.add(key(group.name))
  selected.value = next
}

async function load() {
  loading.value = true
  try {
    const data = await api.get('/admin/tool-policy/defaults')
    mode.value = data.new_user_mode || 'all'
    groups.value = data.groups || []
    if (mode.value === 'all') selectAll()
    else readSelection(data)
    const approvals = new Set()
    for (const group of groups.value) {
      for (const tool of group.tools || []) {
        if (tool.require_approval) approvals.add(key(group.name, tool.name))
      }
    }
    selectedApprovals.value = approvals
  } catch {
    /* ignore */
  } finally {
    loading.value = false
  }
}

function enableAllTools() {
  mode.value = 'all'
  selectAll()
}

function disableAllTools() {
  mode.value = 'custom'
  selected.value = new Set()
}

function enableAllApprovals() {
  const next = new Set()
  for (const group of groups.value) {
    for (const tool of group.tools || []) next.add(key(group.name, tool.name))
  }
  selectedApprovals.value = next
}

function disableAllApprovals() {
  selectedApprovals.value = new Set()
}

async function save() {
  const items = []
  if (mode.value === 'custom') {
    for (const group of groups.value) {
      if (selected.value.has(key(group.name))) {
        items.push({ group: group.name, tool: '' })
        continue
      }
      for (const tool of group.tools) {
        if (selected.value.has(key(group.name, tool.name))) {
          items.push({ group: group.name, tool: tool.name })
        }
      }
    }
  }
  const approvals = []
  for (const group of groups.value) {
    for (const tool of group.tools || []) {
      if (selectedApprovals.value.has(key(group.name, tool.name))) {
        approvals.push({ group: group.name, tool: tool.name })
      }
    }
  }
  saving.value = true
  try {
    await api.put('/admin/tool-policy', {
      new_user_mode: mode.value,
      items,
      approvals
    })
    ElMessage.success('默认工具策略已保存')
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
  margin: 0 0 6px;
  font-size: 15px;
}

.mode-switch {
  margin-top: 12px;
}

.mode-desc {
  margin: 8px 0 14px;
  font-size: 12.5px;
}

.tool-groups {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.tool-group {
  border: 1px solid var(--app-border);
  border-radius: 10px;
  padding: 12px;
}

.tool-group-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.group-desc {
  font-size: 12px;
  margin: 2px 0 8px;
}

.tool-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.tool-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.tool-main {
  min-width: 0;
  flex: 1;
}

.tool-name {
  font-size: 13px;
  font-weight: 500;
}

.tool-switches {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}

.switch-label {
  font-size: 12px;
  color: #475569;
  white-space: nowrap;
}

.tool-desc {
  font-size: 11px;
}

.save-bar {
  margin-top: 16px;
  display: flex;
  justify-content: flex-end;
}

.bulk-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 10px 20px;
  padding: 10px 12px;
  margin-bottom: 14px;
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
