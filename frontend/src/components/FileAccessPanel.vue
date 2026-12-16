<template>
  <div v-loading="loading" class="file-access">
    <el-alert
      type="info"
      :closable="false"
      show-icon
      class="file-note"
      title="Agent 文件访问范围"
      :description="view.note"
    />

    <div class="section">
      <div class="section-head">
        <div>
          <h3 class="card-title">当前可访问的文件夹</h3>
          <p class="muted">仅以下目录会提供给 Agent 文件工具；其他用户目录与服务器路径一律拒绝。</p>
        </div>
        <el-tag size="small" :type="view.use_default ? 'info' : 'warning'" effect="plain">
          {{ view.use_default ? '跟随管理员默认' : '个人已调整' }}
        </el-tag>
      </div>
      <div class="folder-list">
        <div v-for="folder in view.folders" :key="folder.key" class="folder-row">
          <div class="folder-main">
            <div class="folder-title">
              <b>{{ folder.label }}</b>
              <el-tag size="small" :type="folder.writable ? 'success' : 'info'" effect="plain">
                {{ folder.access_label }}
              </el-tag>
              <el-tag v-if="folder.source === 'always'" size="small" type="info" effect="plain">始终开放</el-tag>
            </div>
            <code>{{ folder.path }}</code>
          </div>
          <el-button link type="primary" size="small" @click="copy(folder.path)">复制路径</el-button>
        </div>
        <el-empty v-if="!view.folders.length && !loading" description="暂无可访问文件夹" :image-size="60" />
      </div>
    </div>

    <div class="section">
      <div class="section-head">
        <div>
          <h3 class="card-title">个人访问设置</h3>
          <p class="muted">个人只能关闭管理员允许的文件夹，不能自行放开；恢复默认后将跟随管理员设置。</p>
        </div>
      </div>
      <div class="category-list">
        <div v-for="item in view.categories" :key="item.key" class="category-row">
          <div class="category-info">
            <div class="category-title">
              <b>{{ item.label }}</b>
              <el-tag v-if="item.locked" size="small" type="danger" effect="plain">管理员已关闭</el-tag>
              <el-tag v-else-if="!item.available" size="small" type="info" effect="plain">{{ item.reason || '不可用' }}</el-tag>
              <el-tag v-else-if="!form[item.key]" size="small" type="warning" effect="plain">个人已关闭</el-tag>
              <el-tag v-else-if="item.effective" size="small" type="success" effect="plain">可访问</el-tag>
            </div>
            <div class="muted category-desc">{{ item.description }}</div>
            <code v-if="item.path" class="category-path">{{ item.path }}</code>
          </div>
          <el-switch
            v-model="form[item.key]"
            :disabled="item.locked || !item.available"
            :loading="savingKey === item.key"
            @change="save"
          />
        </div>
      </div>
      <div class="save-bar">
        <el-button size="small" :loading="resetting" :disabled="view.use_default" @click="reset">
          恢复默认
        </el-button>
        <el-button size="small" type="primary" :loading="saving" @click="save">保存设置</el-button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../utils/api'

const loading = ref(false)
const saving = ref(false)
const resetting = ref(false)
const savingKey = ref('')
const view = ref({ categories: [], folders: [], use_default: true, note: '' })
const form = reactive({ personal: true, department: true, company: true })

function applyView(data) {
  view.value = data || view.value
  for (const item of view.value.categories || []) {
    form[item.key] = item.admin_allowed ? item.user_enabled : false
  }
}

async function load() {
  loading.value = true
  try {
    applyView(await api.get('/agent/file-access'))
  } catch {
    /* ignore */
  } finally {
    loading.value = false
  }
}

async function save() {
  saving.value = true
  try {
    const data = await api.put('/agent/file-access', {
      personal: form.personal,
      department: form.department,
      company: form.company
    })
    applyView(data)
    ElMessage.success('文件访问设置已保存')
  } catch {
    await load()
  } finally {
    saving.value = false
    savingKey.value = ''
  }
}

async function reset() {
  resetting.value = true
  try {
    applyView(await api.delete('/agent/file-access'))
    ElMessage.success('已恢复跟随管理员默认')
  } catch {
    /* ignore */
  } finally {
    resetting.value = false
  }
}

async function copy(text) {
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
    ElMessage.success('已复制路径')
  } catch {
    ElMessage.error('复制失败')
  }
}

onMounted(load)
</script>

<style scoped>
.file-access {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.file-note {
  margin-bottom: 2px;
}

.section {
  border-top: 1px solid var(--app-border);
  padding-top: 14px;
}

.section:first-of-type {
  border-top: none;
  padding-top: 0;
}

.section-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}

.card-title {
  margin: 0 0 4px;
  font-size: 15px;
}

.section-head p {
  margin: 0;
  font-size: 12px;
}

.folder-list,
.category-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.folder-row,
.category-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  padding: 12px;
  background: #fff;
}

.folder-main,
.category-info {
  min-width: 0;
  flex: 1;
}

.folder-title,
.category-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 6px;
}

.folder-row code,
.category-path {
  display: block;
  padding: 6px 8px;
  border-radius: 6px;
  background: #f8fafc;
  word-break: break-all;
  font-size: 12px;
  color: #475569;
}

.category-desc {
  font-size: 12px;
  margin-bottom: 6px;
}

.save-bar {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 14px;
}
</style>
