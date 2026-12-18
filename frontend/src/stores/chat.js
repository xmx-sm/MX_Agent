import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../utils/api'

const apiBase = import.meta.env.VITE_API_BASE || `${import.meta.env.BASE_URL}api`

function authHeaders(extra = {}) {
  return {
    Authorization: `Bearer ${localStorage.getItem('access_token') || ''}`,
    ...extra
  }
}

/**
 * 对话运行时状态放在 Pinia 里，路由切换（Chat 组件卸载再挂载）时不会中断：
 * 生成任务继续写 store，回到对话页即可看到最新内容。
 */
export const useChatStore = defineStore('chat', () => {
  const conversations = ref([])
  const currentId = ref('')
  const messages = ref([])
  const stats = ref(null)
  const streaming = ref(false)
  const streamText = ref('')
  const roundtableWaiting = ref(false)
  const pendingConfirm = ref(null)

  const currentConversation = computed(() =>
    conversations.value.find((item) => item.id === currentId.value)
  )
  const isRoundtable = computed(() => currentConversation.value?.origin === 'roundtable')

  let controller = null
  let suppressResumeError = false
  let resumeNoTask = false
  let activeConvId = ''   // 正在被前端读取的会话
  let switchingAway = false  // 切换导致的主动中断：不提示“已停止”、不改新会话

  function toolList(msg) {
    try {
      return JSON.parse(msg.tool_events || '[]')
    } catch {
      return []
    }
  }

  function markLastDone() {
    const last = messages.value[messages.value.length - 1]
    if (last && last.streaming) {
      if (streamText.value) last.content = streamText.value
      last.streaming = false
    }
  }

  function appendDelta(text) {
    streamText.value += text
    const last = messages.value[messages.value.length - 1]
    if (last && last.role === 'assistant' && last.streaming) {
      last.content = streamText.value
    } else {
      messages.value.push({
        id: `stream-${Date.now()}`,
        role: 'assistant',
        content: streamText.value,
        reasoning: '',
        tool_events: '[]',
        streaming: true
      })
    }
  }

  function handleEvent(event, data) {
    if (event === 'round_start') {
      markLastDone()
      streamText.value = ''
      messages.value.push({
        id: data.message_id || `rt-${Date.now()}`,
        role: 'assistant',
        speaker: data.speaker,
        speaker_member_id: data.speaker_member_id,
        speaker_color: data.color || '',
        content: '',
        reasoning: '',
        tool_events: '[]',
        round: data.round,
        summary: Boolean(data.summary),
        streaming: true
      })
    } else if (event === 'round_end') {
      markLastDone()
    } else if (event === 'round_wait') {
      markLastDone()
      roundtableWaiting.value = true
    } else if (event === 'roundtable_done') {
      markLastDone()
      roundtableWaiting.value = false
    } else if (event === 'text_delta') appendDelta(data.text || '')
    else if (event === 'reasoning_delta') {
      const last = messages.value[messages.value.length - 1]
      if (last && last.role === 'assistant' && last.streaming) {
        last.reasoning = (last.reasoning || '') + (data.text || '')
      }
    } else if (event === 'tool_result') {
      const last = messages.value[messages.value.length - 1]
      if (last && last.role === 'assistant') {
        const tools = toolList(last)
        tools.push(data)
        last.tool_events = JSON.stringify(tools)
      }
    } else if (event === 'require_confirm') {
      pendingConfirm.value = {
        ...data,
        conversation_id: data.conversation_id || currentId.value
      }
    } else if (event === 'error') {
      pendingConfirm.value = null
      const message = String(data.error || '生成失败')
      if (suppressResumeError && message.includes('没有可续传')) {
        resumeNoTask = true
        return
      }
      ElMessage.error(message)
    } else if (event === 'done') {
      pendingConfirm.value = null
      streamText.value = data.content || streamText.value
      // 立即把最终结果写回当前气泡，避免等待刷新接口造成“完成后不渲染”。
      const last = messages.value[messages.value.length - 1]
      if (last && last.role === 'assistant') {
        last.content = streamText.value
        last.streaming = false
        if (data.message_id) last.id = data.message_id
        if (data.structured_output !== undefined) {
          last.structured_output = data.structured_output
        }
        if (data.structured_error) last.structured_error = data.structured_error
      }
    }
  }

  async function readStream(response) {
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const frames = buffer.split('\n\n')
      buffer = frames.pop() || ''
      for (const frame of frames) {
        if (!frame.trim()) continue
        let event = 'message'
        let data = {}
        for (const line of frame.split('\n')) {
          if (line.startsWith('event:')) event = line.slice(6).trim()
          else if (line.startsWith('data:')) {
            try {
              data = JSON.parse(line.slice(5).trim())
            } catch {
              data = {}
            }
          }
        }
        handleEvent(event, data)
      }
    }
  }

  async function refreshConversations() {
    try {
      conversations.value = await api.get('/agent/conversations')
    } catch {
      /* ignore */
    }
  }

  async function restorePendingConfirm() {
    if (!currentId.value) {
      pendingConfirm.value = null
      return
    }
    try {
      const data = await api.get('/agent/chat/confirm/pending', {
        params: { conversation_id: currentId.value }
      })
      if (data) pendingConfirm.value = { ...data, conversation_id: currentId.value }
    } catch {
      /* ignore */
    }
  }

  async function confirmPending(approved) {
    const item = pendingConfirm.value
    if (!item) return
    try {
      await api.post('/agent/chat/confirm', {
        conversation_id: item.conversation_id || currentId.value,
        reply_id: item.reply_id,
        approved: Boolean(approved)
      })
      pendingConfirm.value = null
      ElMessage.success(approved ? '已允许本次工具调用' : '已拒绝本次工具调用')
    } catch {
      /* 错误由 api 拦截器提示，保留确认面板允许重试 */
    }
  }

  async function finishStream() {
    pendingConfirm.value = null
    markLastDone()
    await loadStats()
    // 只刷新会话列表（标题/排序），不回读消息，避免请求时序或缓存导致最终消息被旧数据覆盖。
    await refreshConversations()
  }

  function resumeEndpoint() {
    return isRoundtable.value
      ? `${apiBase}/agent/roundtable/resume/${currentId.value}`
      : `${apiBase}/agent/chat/resume/${currentId.value}`
  }

  async function runResume({ silentNoTask = false } = {}) {
    suppressResumeError = silentNoTask
    resumeNoTask = false
    activeConvId = currentId.value
    try {
      const response = await fetch(resumeEndpoint(), { headers: authHeaders() })
      if (!response.ok || !response.body) throw new Error(`HTTP ${response.status}`)
      await readStream(response)
      if (resumeNoTask) return false
      await finishStream()
      return true
    } finally {
      suppressResumeError = false
    }
  }

  async function send({ text, attachmentIds = [], attachments = [], profileId = null }) {
    if (streaming.value || !currentId.value) return
    if (!String(text || '').trim() && !attachmentIds.length) return
    const myId = currentId.value
    activeConvId = myId
    streaming.value = true
    streamText.value = ''
    messages.value.push({
      id: `user-${Date.now()}`,
      role: 'user',
      content: text,
      reasoning: '',
      tool_events: '[]',
      attachments
    })
    messages.value.push({
      id: `stream-${Date.now()}`,
      role: 'assistant',
      content: '',
      reasoning: '',
      tool_events: '[]',
      streaming: true
    })

    controller = new AbortController()
    try {
      const response = await fetch(`${apiBase}/agent/chat/stream`, {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({
          conversation_id: currentId.value,
          content: text,
          attachment_ids: attachmentIds,
          ...(profileId !== null ? { profile_id: profileId } : {})
        }),
        signal: controller.signal
      })
      if (!response.ok || !response.body) {
        let message = `HTTP ${response.status}`
        try {
          const payload = await response.json()
          message = payload.msg || message
        } catch {
          /* 非 JSON 错误保留状态码 */
        }
        const error = new Error(message)
        error.status = response.status
        throw error
      }
      await readStream(response)
      await finishStream()
    } catch (error) {
      if (switchingAway || currentId.value !== myId) {
        // 用户已切换到其它会话：后台仍在生成，不打断、不提示、不改新会话
      } else if (error.name === 'AbortError') {
        ElMessage.info('已停止生成')
      } else if (error.status === 429 || error.status === 409) {
        ElMessage.warning(error.message || '当前对话繁忙，请稍后重试')
      } else {
        ElMessage.warning('连接中断，正在尝试续传…')
        const last = messages.value[messages.value.length - 1]
        if (last && last.role === 'assistant' && last.streaming) {
          last.content = ''
          last.reasoning = ''
          last.tool_events = '[]'
        }
        streamText.value = ''
        try {
          await runResume()
          ElMessage.success('已续传')
        } catch (resumeError) {
          ElMessage.error(resumeError.message || '续传失败，请刷新页面查看已生成内容')
        }
      }
    } finally {
      if (activeConvId === myId) {
        streaming.value = false
        controller = null
        markLastDone()
      }
    }
  }

  async function _streamPost(url, body) {
    controller = new AbortController()
    const response = await fetch(url, {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(body || {}),
      signal: controller.signal
    })
    if (!response.ok || !response.body) {
      let message = `HTTP ${response.status}`
      try {
        const payload = await response.json()
        message = payload.msg || message
      } catch {
        /* 非 JSON 错误保留状态码 */
      }
      const error = new Error(message)
      error.status = response.status
      throw error
    }
    await readStream(response)
  }

  async function roundtableSend({ text, mode = 'auto', attachmentIds = [], attachments = [] }) {
    if (streaming.value || !currentId.value) return
    if (!String(text || '').trim() && !attachmentIds.length) return
    const myId = currentId.value
    activeConvId = myId
    streaming.value = true
    roundtableWaiting.value = false
    streamText.value = ''
    messages.value.push({
      id: `user-${Date.now()}`, role: 'user', content: text,
      reasoning: '', tool_events: '[]', attachments
    })
    try {
      await _streamPost(`${apiBase}/agent/roundtable/stream`, {
        conversation_id: currentId.value, content: text, attachment_ids: attachmentIds, mode
      })
      await finishStream()
    } catch (error) {
      if (switchingAway || currentId.value !== myId) {
        /* 已切换到其它会话：后台仍在接力，静默 */
      } else if (error.name === 'AbortError') ElMessage.info('已停止接力')
      else if (error.status === 409 || error.status === 429) ElMessage.warning(error.message || '圆桌正忙，请稍后')
      else {
        ElMessage.warning('连接中断，正在尝试续传…')
        try { await runResume(); ElMessage.success('已续传') } catch { ElMessage.error('续传失败，请刷新查看') }
      }
    } finally {
      if (activeConvId === myId) {
        streaming.value = false
        controller = null
        markLastDone()
      }
    }
  }

  async function roundtableContinue() {
    if (streaming.value || !currentId.value) return
    const myId = currentId.value
    activeConvId = myId
    streaming.value = true
    roundtableWaiting.value = false
    streamText.value = ''
    try {
      await _streamPost(`${apiBase}/agent/roundtable/continue/${currentId.value}`, {})
      await finishStream()
    } catch (error) {
      if (switchingAway || currentId.value !== myId) {
        /* 已切换：静默 */
      } else if (error.name === 'AbortError') ElMessage.info('已停止')
      else if (error.status === 409 || error.status === 429) ElMessage.warning(error.message || '圆桌正忙，请稍后')
      else ElMessage.warning(error.message || '继续失败')
    } finally {
      if (activeConvId === myId) {
        streaming.value = false
        controller = null
        markLastDone()
      }
    }
  }

  async function roundtableStart() {
    if (streaming.value || !currentId.value) return
    const myId = currentId.value
    activeConvId = myId
    streaming.value = true
    roundtableWaiting.value = false
    streamText.value = ''
    try {
      await _streamPost(`${apiBase}/agent/roundtable/start/${currentId.value}`, {})
      await finishStream()
    } catch (error) {
      if (switchingAway || currentId.value !== myId) {
        /* 已切换：静默 */
      } else if (error.name === 'AbortError') ElMessage.info('已停止')
      else if (error.status === 409 || error.status === 429) ElMessage.warning(error.message || '圆桌正忙，请稍后')
      else ElMessage.warning(error.message || '自动开始失败')
    } finally {
      if (activeConvId === myId) {
        streaming.value = false
        controller = null
        markLastDone()
      }
    }
  }

  async function roundtableFinish() {
    if (!currentId.value) return
    try {
      const response = await fetch(`${apiBase}/agent/roundtable/finish/${currentId.value}`, {
        method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' })
      })
      if (!response.ok) {
        let message = `HTTP ${response.status}`
        try { message = (await response.json()).msg || message } catch { /* keep status */ }
        ElMessage.warning(message)
        return
      }
      const ct = response.headers.get('content-type') || ''
      if (ct.includes('text/event-stream') && response.body) {
        // 无进行中任务：直接起一条汇总流
        streaming.value = true
        roundtableWaiting.value = false
        streamText.value = ''
        try {
          await readStream(response)
          await finishStream()
        } finally {
          streaming.value = false
          controller = null
          markLastDone()
        }
      } else {
        // 已有进行中的生成流：它会在读到新 phase 后自动进入汇总，当前连接继续输出
        ElMessage.success('已请求结束，正在汇总…')
      }
    } catch (error) {
      ElMessage.warning(error.message || '结束失败')
    }
  }

  /**
   * 页面刷新/重新进入时，如果最后一条是用户消息（说明上一轮还没落库），
   * 尝试从后端重放进行中的生成任务。
   */
  async function resumeIfNeeded() {
    if (streaming.value || !currentId.value) return false
    const last = messages.value[messages.value.length - 1]
    if (!last || last.role !== 'user') return false

    streaming.value = true
    streamText.value = ''
    const placeholder = {
      id: `stream-${Date.now()}`,
      role: 'assistant',
      content: '',
      reasoning: '',
      tool_events: '[]',
      streaming: true
    }
    messages.value.push(placeholder)
    let resumed = false
    try {
      resumed = await runResume({ silentNoTask: true })
    } catch {
      resumed = false
    } finally {
      streaming.value = false
      if (!resumed && !placeholder.content) {
        const index = messages.value.indexOf(placeholder)
        if (index >= 0) messages.value.splice(index, 1)
      } else {
        markLastDone()
      }
    }
    return resumed
  }

  async function loadStats() {
    try {
      stats.value = await api.get('/agent/stats')
    } catch {
      /* ignore */
    }
  }

  async function loadConversations(preferredId = '') {
    try {
      conversations.value = await api.get('/agent/conversations')
    } catch {
      return
    }
    // 生成过程中只刷新列表，不重新拉取消息，避免覆盖正在流式输出的内容。
    if (streaming.value && currentId.value) return

    const target =
      conversations.value.find((item) => item.id === preferredId) ||
      conversations.value.find((item) => item.id === currentId.value) ||
      conversations.value[0]
    if (target) await selectConversation(target.id)
  }

  function detachActive() {
    // 分离当前客户端读取：后台生成任务不受影响，继续跑并落库
    if (controller) {
      const c = controller
      controller = null
      activeConvId = ''
      try { c.abort() } catch { /* ignore */ }
    }
    streaming.value = false
    streamText.value = ''
    roundtableWaiting.value = false
    pendingConfirm.value = null
  }

  async function selectConversation(id) {
    if (id === currentId.value) {
      await restorePendingConfirm()
      await resumeIfNeeded()
      return
    }
    detachActive()
    currentId.value = id
    pendingConfirm.value = null
    try {
      messages.value = await api.get(`/agent/conversations/${id}/messages`, {
        params: { _t: Date.now() }
      })
    } catch {
      /* ignore */
    }
    await restorePendingConfirm()
    // 若目标会话仍在后台生成，自动续看
    await resumeIfNeeded()
  }

  async function newConversation() {
    if (streaming.value) detachActive()
    const conv = await api.post('/agent/conversations', { title: '新会话' })
    conversations.value.unshift(conv)
    currentId.value = conv.id
    activeConvId = ''
    messages.value = []
    streamText.value = ''
    pendingConfirm.value = null
    return conv
  }

  async function removeConversation(id) {
    if (streaming.value && id === currentId.value) detachActive()
    await api.delete(`/agent/conversations/${id}`)
    conversations.value = conversations.value.filter((item) => item.id !== id)
    if (currentId.value === id) {
      currentId.value = ''
      messages.value = []
      const next = conversations.value[0]
      if (next) await selectConversation(next.id)
    }
  }

  async function renameConversation(id, title) {
    const data = await api.patch(`/agent/conversations/${id}`, { title })
    const conv = conversations.value.find((item) => item.id === id)
    if (conv) conv.title = data.title
  }

  function stop() {
    if (controller) controller.abort()
    streaming.value = false
    markLastDone()
  }

  function reset() {
    if (controller) controller.abort()
    controller = null
    streamText.value = ''
    streaming.value = false
    roundtableWaiting.value = false
    pendingConfirm.value = null
    messages.value = []
    conversations.value = []
    currentId.value = ''
    stats.value = null
  }

  return {
    conversations,
    currentId,
    messages,
    stats,
    streaming,
    streamText,
    roundtableWaiting,
    pendingConfirm,
    restorePendingConfirm,
    confirmPending,
    currentConversation,
    isRoundtable,
    toolList,
    send,
    roundtableSend,
    roundtableContinue,
    roundtableStart,
    roundtableFinish,
    stop,
    reset,
    loadStats,
    loadConversations,
    selectConversation,
    newConversation,
    removeConversation,
    renameConversation,
    resumeIfNeeded
  }
})
