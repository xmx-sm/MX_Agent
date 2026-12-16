<template>
  <div class="page">
    <h2 class="page-title">异步调用任务</h2>
    <p class="page-desc">查看外部系统通过独立 API Key 调用 /api/agent/invoke/async 创建的任务状态、结果与回调情况</p>

    <div class="panel" v-loading="loading">
      <div class="toolbar">
        <span class="muted">共 {{ tasks.length }} 条任务</span>
        <div class="grow"></div>
        <el-button size="small" :loading="loading" @click="load">刷新</el-button>
        <el-button size="small" @click="router.push('/agent-settings')">返回 Agent 设置</el-button>
      </div>

      <el-table :data="tasks" size="small" stripe>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="statusType(row.status)" effect="plain">{{ statusLabel(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="输入" min-width="180">
          <template #default="{ row }">{{ row.input || '-' }}</template>
        </el-table-column>
        <el-table-column label="结果 / 错误" min-width="220">
          <template #default="{ row }">
            <span v-if="row.status === 'succeeded'">{{ row.content || '-' }}</span>
            <span v-else-if="row.status === 'failed'" class="error-text">{{ row.error }}</span>
            <span v-else class="muted">{{ row.status === 'cancelled' ? '已取消' : '处理中…' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="回调" width="100">
          <template #default="{ row }">
            <el-tag v-if="row.callback_status" size="small" :type="row.callback_status === 'sent' ? 'success' : 'danger'" effect="plain">
              {{ row.callback_status === 'sent' ? '已回调' : '回调失败' }}
            </el-tag>
            <span v-else class="muted">{{ row.callback_url ? '未回调' : '-' }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="创建时间" width="180" />
        <el-table-column label="操作" width="150" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openDetail(row)">详情</el-button>
            <el-button
              v-if="['pending', 'running'].includes(row.status)"
              link
              type="danger"
              @click="cancelTask(row)"
            >取消</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-if="!tasks.length && !loading" description="暂无异步任务" :image-size="70" />
    </div>

    <el-dialog v-model="detailVisible" title="异步任务详情" :width="isMobile ? '94%' : '680px'">
      <div v-if="current">
        <el-descriptions :column="2" border size="small">
          <el-descriptions-item label="任务ID">{{ current.task_id }}</el-descriptions-item>
          <el-descriptions-item label="状态">
            <el-tag size="small" :type="statusType(current.status)" effect="plain">{{ statusLabel(current.status) }}</el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="会话ID">{{ current.conversation_id || '-' }}</el-descriptions-item>
          <el-descriptions-item label="配置快照">{{ current.profile_id || '-' }}</el-descriptions-item>
          <el-descriptions-item label="创建时间">{{ current.created_at || '-' }}</el-descriptions-item>
          <el-descriptions-item label="完成时间">{{ current.finished_at || '-' }}</el-descriptions-item>
          <el-descriptions-item label="回调地址" :span="2">{{ current.callback_url || '-' }}</el-descriptions-item>
          <el-descriptions-item label="回调状态" :span="2">
            {{ current.callback_status || '-' }}
            <span v-if="current.callback_error" class="error-text">：{{ current.callback_error }}</span>
          </el-descriptions-item>
        </el-descriptions>
        <h4>输入</h4>
        <pre class="detail-pre">{{ current.input }}</pre>
        <h4>结果</h4>
        <pre class="detail-pre">{{ JSON.stringify({ content: current.content, structured_output: current.structured_output, error: current.error }, null, 2) }}</pre>
      </div>
    </el-dialog>
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import api from '../utils/api'

const router = useRouter()
const isMobile = ref(window.innerWidth < 768)
const loading = ref(false)
const tasks = ref([])
const detailVisible = ref(false)
const current = ref(null)
let timer = null

function statusLabel(status) {
  return { pending: '排队中', running: '执行中', succeeded: '成功', failed: '失败', cancelled: '已取消' }[status] || status
}
function statusType(status) {
  return { succeeded: 'success', failed: 'danger', cancelled: 'info', running: 'warning', pending: 'info' }[status] || 'info'
}

async function load() {
  loading.value = true
  try {
    tasks.value = await api.get('/agent/async-tasks', { params: { limit: 50 } })
  } catch { /* ignore */ } finally { loading.value = false }
}

function openDetail(row) {
  current.value = row
  detailVisible.value = true
}

async function cancelTask(row) {
  try {
    await ElMessageBox.confirm('确定取消该异步任务吗？', '取消任务', { type: 'warning' })
  } catch { return }
  try {
    await api.post(`/agent/async-tasks/${row.task_id}/cancel`)
    ElMessage.success('任务已取消')
    await load()
  } catch { /* ignore */ }
}

onMounted(() => {
  load()
  timer = setInterval(() => {
    if (tasks.value.some((item) => ['pending', 'running'].includes(item.status))) load()
  }, 3000)
})
onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
})
</script>

<style scoped>
.toolbar { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; }
.grow { flex: 1; }
.error-text { color: #dc2626; }
.detail-pre {
  background: #f8fafc;
  border: 1px solid var(--app-border);
  border-radius: 8px;
  padding: 10px;
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 12px;
  max-height: 240px;
  overflow: auto;
}
</style>
