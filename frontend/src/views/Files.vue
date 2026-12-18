<template>
  <div class="page">
    <div class="page-head">
      <div>
        <h2 class="page-title">文件管理</h2>
        <p class="page-desc">查看个人文件保存位置、用途和上传状态；支持上传到个人工作区或对话附件目录。</p>
      </div>
      <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
    </div>

    <div class="panel" v-loading="loading">
      <div class="summary-grid">
        <div class="summary-item">
          <span class="muted">个人文件根目录</span>
          <code class="path-text">{{ data.user_root || '—' }}</code>
        </div>
        <div class="summary-item">
          <span class="muted">文件总数</span>
          <strong>{{ data.summary?.file_count || 0 }}</strong>
        </div>
        <div class="summary-item">
          <span class="muted">占用空间</span>
          <strong>{{ bytesText(data.summary?.bytes || 0) }}</strong>
        </div>
        <div class="summary-item">
          <span class="muted">对话附件上传状态</span>
          <div class="status-tags">
            <el-tag size="small" type="success" effect="plain">成功 {{ data.attachment_status?.ok || 0 }}</el-tag>
            <el-tag size="small" type="danger" effect="plain">缺失 {{ data.attachment_status?.missing || 0 }}</el-tag>
            <el-tag size="small" type="warning" effect="plain">大小不一致 {{ data.attachment_status?.size_mismatch || 0 }}</el-tag>
          </div>
        </div>
      </div>

      <el-alert :closable="false" type="info" show-icon :title="data.note" class="note" />

      <div class="upload-bar">
        <span class="muted">上传目标</span>
        <el-select v-model="uploadCategory" style="width: 260px" :disabled="uploading">
          <el-option label="个人工作区（AI 文件工具可读写）" value="workspace" />
          <el-option label="对话附件（AI 对话中提供给模型）" value="attachments" />
        </el-select>
        <input ref="fileInput" type="file" hidden @change="onUpload" />
        <el-button type="primary" :icon="Upload" :loading="uploading" @click="fileInput.click()">
          上传文件
        </el-button>
        <span class="muted upload-hint">
          {{ uploadCategory === 'workspace'
            ? '保存到工作区，AI 可通过路径读取/处理'
            : '保存到 attachments/ 并记录到对话附件表，供对话读取' }}
        </span>
      </div>

      <h3 class="section-title">目录位置与用途</h3>
      <el-table :data="data.categories || []" size="small" stripe>
        <el-table-column prop="label" label="目录" width="120" />
        <el-table-column label="路径" min-width="300">
          <template #default="{ row }">
            <div class="path-cell">
              <code>{{ row.path }}</code>
              <el-button link type="primary" size="small" @click="copy(row.path)">复制</el-button>
            </div>
          </template>
        </el-table-column>
        <el-table-column prop="purpose" label="用途" min-width="280" show-overflow-tooltip />
        <el-table-column label="状态" width="130">
          <template #default="{ row }">
            <el-tag size="small" :type="row.exists ? 'success' : 'info'" effect="plain">
              {{ row.exists ? '目录正常' : '未创建' }}
            </el-tag>
            <el-tag v-if="row.access" size="small" effect="plain" style="margin-left: 4px">{{ row.access }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="文件" width="100">
          <template #default="{ row }">
            {{ row.file_count }} 个 / {{ bytesText(row.bytes) }}
          </template>
        </el-table-column>
      </el-table>

      <h3 class="section-title">文件列表</h3>
      <el-tabs v-model="activeTab">
        <el-tab-pane :label="`磁盘文件（${data.files?.length || 0}）`" name="files">
          <el-table :data="data.files || []" size="small" stripe>
            <el-table-column prop="name" label="文件名" min-width="200" show-overflow-tooltip />
            <el-table-column prop="category_label" label="类别" width="110" />
            <el-table-column label="绝对路径" min-width="320">
              <template #default="{ row }">
                <div class="path-cell">
                  <code>{{ row.path }}</code>
                  <el-button link type="primary" size="small" @click="copy(row.path)">复制</el-button>
                </div>
              </template>
            </el-table-column>
            <el-table-column prop="purpose" label="用途" min-width="220" show-overflow-tooltip />
            <el-table-column label="大小" width="100">
              <template #default="{ row }">{{ bytesText(row.size) }}</template>
            </el-table-column>
            <el-table-column label="修改时间" width="180">
              <template #default="{ row }">{{ timeText(row.modified_at) }}</template>
            </el-table-column>
          </el-table>
          <el-empty v-if="!(data.files || []).length" description="暂无文件" :image-size="70" />
        </el-tab-pane>

        <el-tab-pane :label="`对话附件记录（${data.attachments?.length || 0}）`" name="attachments">
          <el-table :data="data.attachments || []" size="small" stripe>
            <el-table-column prop="filename" label="文件名" min-width="220" show-overflow-tooltip />
            <el-table-column label="上传状态" width="120">
              <template #default="{ row }">
                <el-tag size="small" :type="statusType(row.status)" effect="plain">
                  {{ row.status_label }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="大小" width="150">
              <template #default="{ row }">
                {{ bytesText(row.size) }}
                <span v-if="row.status === 'size_mismatch'" class="muted"> / 实际 {{ bytesText(row.actual_size) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="存储路径" min-width="320">
              <template #default="{ row }">
                <div class="path-cell">
                  <code>{{ row.path }}</code>
                  <el-button link type="primary" size="small" @click="copy(row.path)">复制</el-button>
                </div>
              </template>
            </el-table-column>
            <el-table-column prop="purpose" label="用途" min-width="240" show-overflow-tooltip />
            <el-table-column label="上传时间" width="180">
              <template #default="{ row }">{{ timeText(row.created_at) }}</template>
            </el-table-column>
          </el-table>
          <el-empty v-if="!(data.attachments || []).length" description="暂无上传记录" :image-size="70" />
        </el-tab-pane>
      </el-tabs>
    </div>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Refresh, Upload } from '@element-plus/icons-vue'
import api from '../utils/api'

const loading = ref(false)
const uploading = ref(false)
const activeTab = ref('files')
const uploadCategory = ref('workspace')
const fileInput = ref(null)
const data = reactive({
  user_root: '',
  workspace: '',
  note: '',
  categories: [],
  files: [],
  attachments: [],
  attachment_status: { ok: 0, missing: 0, size_mismatch: 0 },
  summary: { file_count: 0, bytes: 0, attachment_count: 0 }
})

function bytesText(value) {
  const num = Number(value || 0)
  if (num >= 1024 * 1024) return `${(num / 1024 / 1024).toFixed(1)} MB`
  if (num >= 1024) return `${(num / 1024).toFixed(1)} KB`
  return `${num} B`
}

function timeText(value) {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString()
}

function statusType(status) {
  return { ok: 'success', missing: 'danger', size_mismatch: 'warning' }[status] || 'info'
}

async function copy(text) {
  try {
    await navigator.clipboard.writeText(String(text || ''))
    ElMessage.success('路径已复制')
  } catch {
    ElMessage.warning('复制失败，请手动选择复制')
  }
}

async function load() {
  loading.value = true
  try {
    const result = await api.get('/agent/files')
    Object.assign(data, result)
  } catch {
    /* ignore */
  } finally {
    loading.value = false
  }
}

async function onUpload(event) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file) return
  if (file.size > 20 * 1024 * 1024) {
    ElMessage.warning(`${file.name} 超过 20MB`)
    return
  }
  uploading.value = true
  try {
    const form = new FormData()
    form.append('file', file)
    form.append('category', uploadCategory.value)
    const result = await api.post('/agent/files/upload', form)
    ElMessage.success(`${result.status_label}：${result.filename}，保存位置：${result.path}`)
    await load()
  } catch {
    /* ignore */
  } finally {
    uploading.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.summary-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
  gap: 12px;
  margin-bottom: 12px;
}
.summary-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: #fafbfc;
}
.path-text {
  font-size: 12px;
  word-break: break-all;
}
.status-tags {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.note {
  margin-bottom: 12px;
}
.upload-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 16px;
}
.upload-hint {
  font-size: 12px;
}
.section-title {
  margin: 16px 0 8px;
  font-size: 15px;
}
.path-cell {
  display: flex;
  align-items: center;
  gap: 6px;
}
.path-cell code {
  font-size: 12px;
  word-break: break-all;
  white-space: normal;
}
</style>
