import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api, streamRequest } from '../api/client'
import { readSSE } from '../api/sse'
import { DEFAULT_REASONING_EFFORT } from '../types'
import { useAuth } from './auth'
import type {
  Attachment,
  Conversation,
  ConversationDetail,
  Message,
  OutputMode,
  ReasoningEffort,
  RealtimeEvent,
  RunEvent,
  SystemInfo,
} from '../types'

function applyDelta(item: Message, event: RunEvent): boolean {
  if (event.type === 'attachment.preparing' || event.type === 'attachment.ready') {
    item.preparing = event.type === 'attachment.preparing'
  } else if (event.type === 'usage.completed') {
    item.usage = event.usage
  } else if (event.type === 'reasoning.delta') {
    item.reasoning = (item.reasoning ?? '') + event.text
    item.thinking = true
  } else if (event.type === 'message.delta') {
    item.content += event.text
    item.thinking = false
  } else if (event.type === 'message.step') {
    if (event.text) (item.progress ??= []).push(event.text)
    item.content = ''
  } else if (event.type === 'tool.started' || event.type === 'tool.completed') {
    item.thinking = false
    const index = item.tool_events.findIndex((tool) => tool.id === event.tool.id)
    if (index >= 0) item.tool_events[index] = event.tool
    else item.tool_events.push(event.tool)
  } else if (
    event.type === 'run.completed' ||
    event.type === 'run.cancelled' ||
    event.type === 'run.failed'
  ) {
    item.status = event.type.slice(4)
    item.thinking = false
    item.preparing = false
    item.error = event.error
    item.tool_events.forEach((tool) => {
      if (tool.status === 'running') tool.status = 'interrupted'
    })
    return true
  }
  return false
}

export const useChat = defineStore('chat', () => {
  const conversations = ref<Conversation[]>([])
  const messages = ref<Record<string, Message[]>>({})
  const system = ref<SystemInfo | null>(null)
  const streamingId = ref<string | null>(null)
  const remoteRunning = ref<Record<string, boolean>>({})
  const live = new Map<string, { id: string; sequence: number }>()
  const revision = new Map<string, number>()
  const recovering = new Set<string>()
  let controller: AbortController | null = null
  let generation = 0
  const csrf = () => useAuth().user?.csrf_token

  function updateConversation(item: Conversation) {
    conversations.value = [...conversations.value.filter((row) => row.id !== item.id), item].sort(
      (a, b) => b.updated_at - a.updated_at,
    )
  }

  function mergeMessages(original: Message[], recent: Message[]) {
    const byId = new Map(original.map((row) => [row.id, row]))
    recent.forEach((row) => byId.set(row.id, row))
    return [...byId.values()].sort((a, b) => a.created_at - b.created_at)
  }

  async function refreshConversations() {
    const currentGeneration = generation
    const items = await api<Conversation[]>('/conversations')
    if (generation === currentGeneration) conversations.value = items
  }

  async function initialize() {
    const currentGeneration = generation
    const [items, info] = await Promise.all([
      api<Conversation[]>('/conversations'),
      api<SystemInfo>('/system'),
    ])
    if (generation !== currentGeneration) return
    conversations.value = items
    system.value = info
  }

  async function refreshSystem() {
    const currentGeneration = generation
    const info = await api<SystemInfo>('/system')
    if (currentGeneration === generation) system.value = info
  }
  async function create() {
    const currentGeneration = generation
    const item = await api<Conversation>('/conversations', { method: 'POST' }, csrf())
    if (generation !== currentGeneration) throw new Error('登录状态已变化，请重试。')
    updateConversation(item)
    messages.value[item.id] ??= []
    return item
  }
  async function load(id: string) {
    const currentGeneration = generation
    const before = revision.get(id)
    if (streamingId.value === id) return
    const detail = await api<ConversationDetail>(`/conversations/${id}`)
    if (streamingId.value === id || generation !== currentGeneration) return
    const known = live.get(id)
    if (
      before !== revision.get(id) &&
      (!known || detail.live_run?.id !== known.id || detail.live_run.sequence < known.sequence)
    ) {
      if (conversations.value.some((item) => item.id === id)) {
        messages.value[id] = mergeMessages(detail.messages, messages.value[id] ?? [])
      }
      return
    }
    updateConversation(detail.conversation)
    messages.value[id] = detail.messages
    remoteRunning.value[id] = detail.running
    if (detail.live_run) live.set(id, detail.live_run)
    else live.delete(id)
  }

  function applyRealtime(event: RealtimeEvent) {
    if (event.type === 'conversation.changed') {
      updateConversation(event.conversation)
      return
    }
    if (event.type === 'conversation.deleted') {
      const id = event.conversation_id
      revision.set(id, (revision.get(id) ?? 0) + 1)
      conversations.value = conversations.value.filter((row) => row.id !== id)
      delete messages.value[id]
      delete remoteRunning.value[id]
      live.delete(id)
      return
    }
    if (event.type === 'conversation.started') {
      const id = event.conversation.id
      updateConversation(event.conversation)
      if (streamingId.value === id) return
      revision.set(id, (revision.get(id) ?? 0) + 1)
      const marker = live.get(id)
      if (marker?.id !== event.run_id) {
        live.set(id, { id: event.run_id, sequence: 0 })
        remoteRunning.value[id] = true
        messages.value[id] = mergeMessages(messages.value[id] ?? [], [event.input, event.reply])
      }
      return
    }
    if (event.type !== 'conversation.event' || streamingId.value === event.conversation_id) return
    const id = event.conversation_id
    const marker = live.get(id)
    if (marker?.id === event.run_id && event.sequence <= marker.sequence) return
    const reply = messages.value[id]?.find((row) => row.id === event.message_id)
    if (!reply || marker?.id !== event.run_id || event.sequence !== marker.sequence + 1) {
      if (!recovering.has(id)) {
        recovering.add(id)
        void load(id)
          .catch(() => {})
          .finally(() => recovering.delete(id))
      }
      return
    }
    revision.set(id, (revision.get(id) ?? 0) + 1)
    const ended = applyDelta(reply, event.event)
    live.set(id, { id: event.run_id, sequence: event.sequence })
    if (ended) {
      remoteRunning.value[id] = false
      void load(id).catch(() => {})
    }
  }
  async function rename(id: string, title: string) {
    const item = await api<Conversation>(
      `/conversations/${id}`,
      { method: 'PATCH', body: JSON.stringify({ title }) },
      csrf(),
    )
    const index = conversations.value.findIndex((row) => row.id === id)
    if (index >= 0) conversations.value[index] = item
  }
  async function remove(id: string) {
    await api(`/conversations/${id}`, { method: 'DELETE' }, csrf())
    conversations.value = conversations.value.filter((item) => item.id !== id)
    delete messages.value[id]
  }
  async function stop(id: string) {
    await api(`/conversations/${id}/stop`, { method: 'POST' }, csrf())
    if (streamingId.value !== id) {
      await load(id)
    }
  }
  async function uploadAttachments(id: string, files: File[], rich: boolean) {
    const body = new FormData()
    body.set('rich', String(rich))
    for (const file of files) body.append('files', file)
    return api<Attachment[]>(`/conversations/${id}/attachments`, { method: 'POST', body }, csrf())
  }
  async function discardAttachments(id: string, attachments: Attachment[]) {
    await Promise.allSettled(
      attachments.map((file) =>
        api(`/conversations/${id}/attachments/${file.id}`, { method: 'DELETE' }, csrf()),
      ),
    )
  }
  async function send(
    id: string,
    content: string,
    reasoningEffort: ReasoningEffort = DEFAULT_REASONING_EFFORT,
    attachments: Attachment[] = [],
    outputMode: OutputMode = 'text',
  ) {
    if (streamingId.value) throw new Error('请等待当前任务完成，或先停止生成。')
    controller = new AbortController()
    const currentGeneration = generation
    streamingId.value = id
    const rows = messages.value[id] ?? (messages.value[id] = [])
    const userId = crypto.randomUUID()
    const reply: Message = {
      id: crypto.randomUUID(),
      role: 'assistant',
      content: '',
      thinking: reasoningEffort !== 'none',
      status: 'running',
      created_at: Date.now() / 1000,
      tool_events: [],
    }
    rows.push(
      {
        id: userId,
        role: 'user',
        content,
        attachments,
        status: 'completed',
        created_at: Date.now() / 1000,
        tool_events: [],
      },
      reply,
    )
    let finished = false
    let accepted = false
    const onEvent = (event: RunEvent) => {
      if (generation !== currentGeneration) return
      const item = messages.value[id]!.find((row) => row === reply || row.id === reply.id)!
      if (event.type === 'run.started') {
        accepted = true
        item.id = event.message_id
        reply.id = event.message_id
      } else if (applyDelta(item, event)) finished = true
    }
    try {
      const response = await streamRequest(
        `/conversations/${id}/runs`,
        {
          content,
          reasoning_effort: reasoningEffort,
          attachment_ids: attachments.map((file) => file.id),
          output_mode: outputMode,
        },
        csrf()!,
        controller.signal,
      )
      await readSSE(response, onEvent)
      if (!finished) throw new Error('连接中断，执行状态请刷新后确认。')
    } catch (error) {
      if (generation !== currentGeneration) return
      const item = rows.find((row) => row.id === reply.id)!
      item.status =
        error instanceof DOMException && error.name === 'AbortError' ? 'cancelled' : 'failed'
      item.error = error instanceof Error ? error.message : '请求失败'
      if (!accepted) {
        messages.value[id] = rows.filter((row) => row.id !== userId && row.id !== reply.id)
        await discardAttachments(id, attachments)
      }
      throw error
    } finally {
      if (generation === currentGeneration) {
        streamingId.value = null
        remoteRunning.value[id] = false
        controller = null
        await Promise.allSettled([refreshConversations(), load(id)])
      }
    }
  }
  function clear() {
    generation += 1
    controller?.abort()
    controller = null
    conversations.value = []
    messages.value = {}
    system.value = null
    remoteRunning.value = {}
    streamingId.value = null
    live.clear()
    revision.clear()
    recovering.clear()
  }
  return {
    conversations,
    messages,
    system,
    streamingId,
    remoteRunning,
    initialize,
    refreshSystem,
    refreshConversations,
    applyRealtime,
    create,
    load,
    rename,
    remove,
    send,
    uploadAttachments,
    discardAttachments,
    stop,
    clear,
  }
})
