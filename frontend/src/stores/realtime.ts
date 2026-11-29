import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api } from '../api/client'
import { useAuth } from './auth'
import { useChat } from './chat'
import { useToolAccess } from './toolAccess'
import type { RealtimeEvent, ReminderNotification } from '../types'

const TOAST_DURATION = 5500
const SOUND_SETTING = 'agent-studio.notification-sound'

export const useRealtime = defineStore('realtime', () => {
  const notifications = ref<ReminderNotification[]>([])
  const toasts = ref<ReminderNotification[]>([])
  const connected = ref(false)
  const sound = ref(true)
  const unread = computed(() => notifications.value.filter((item) => !item.read).length)
  const toastTimers = new Map<string, number>()
  const liveNotifications = new Set<string>()
  let socket: WebSocket | undefined
  let retryTimer: number | undefined
  let heartbeatTimer: number | undefined
  let audio: AudioContext | undefined
  let owner = ''
  let epoch = 0
  let revision = 0
  let retries = 0
  let getConversation = () => ''

  function loadSoundSetting() {
    try {
      sound.value = window.localStorage.getItem(SOUND_SETTING) !== 'off'
    } catch {
      sound.value = true
    }
  }

  function unlockSound() {
    if (!sound.value || typeof AudioContext === 'undefined' || !owner) return
    try {
      audio ??= new AudioContext()
      if (audio.state !== 'running') void audio.resume().catch(() => {})
    } catch {
      // A blocked audio device does not prevent visual delivery.
    }
  }

  function toggleSound() {
    sound.value = !sound.value
    try {
      window.localStorage.setItem(SOUND_SETTING, sound.value ? 'on' : 'off')
    } catch {
      // Keep the session preference even when local storage is unavailable.
    }
    if (sound.value) {
      unlockSound()
      void audio
        ?.resume()
        .then(playSound)
        .catch(() => {})
    }
  }

  function playSound() {
    if (!sound.value || audio?.state !== 'running') return
    const time = audio.currentTime
    for (const [index, hz] of [660, 880].entries()) {
      const tone = audio.createOscillator()
      const volume = audio.createGain()
      const start = time + index * 0.12
      tone.type = 'sine'
      tone.frequency.value = hz
      volume.gain.setValueAtTime(0.001, start)
      volume.gain.linearRampToValueAtTime(0.12, start + 0.025)
      volume.gain.exponentialRampToValueAtTime(0.001, start + 0.16)
      tone.connect(volume).connect(audio.destination)
      tone.start(start)
      tone.stop(start + 0.17)
    }
  }

  function dismissToast(id: string) {
    window.clearTimeout(toastTimers.get(id))
    toastTimers.delete(id)
    toasts.value = toasts.value.filter((item) => item.id !== id)
  }

  async function refreshNotifications(retry = true) {
    const session = epoch
    const before = revision
    const rows = await api<ReminderNotification[]>('/notifications')
    if (session !== epoch) return
    if (before === revision) notifications.value = rows
    else if (retry) await refreshNotifications(false)
  }

  function onNotificationChange(action: 'read' | 'clear', id: string | null) {
    revision += 1
    if (action === 'read') {
      notifications.value = notifications.value.map((item) =>
        !id || item.id === id ? { ...item, read: true } : item,
      )
      return
    }
    notifications.value = id ? notifications.value.filter((item) => item.id !== id) : []
    for (const item of toasts.value) if (!id || item.id === id) dismissToast(item.id)
  }

  function receive(event: RealtimeEvent) {
    if (event.type === 'ping') return
    if (event.type === 'ready') {
      connected.value = true
      retries = 0
      const chat = useChat()
      const active = getConversation()
      void Promise.allSettled([
        refreshNotifications(),
        chat.refreshConversations(),
        useToolAccess().refresh(),
        chat.refreshSystem(),
        ...(active ? [chat.load(active)] : []),
      ])
    } else if (event.type === 'notification.created') {
      const item = event.notification
      if (liveNotifications.has(item.id)) return
      liveNotifications.add(item.id)
      if (liveNotifications.size > 256)
        liveNotifications.delete(liveNotifications.values().next().value!)
      revision += 1
      if (!notifications.value.some((row) => row.id === item.id)) {
        notifications.value = [item, ...notifications.value].slice(0, 200)
      }
      if (toasts.value.length >= 3) dismissToast(toasts.value[0]!.id)
      toasts.value.push(item)
      toastTimers.set(
        item.id,
        window.setTimeout(() => dismissToast(item.id), TOAST_DURATION),
      )
      playSound()
    } else if (event.type === 'notifications.changed') {
      onNotificationChange(event.action, event.notification_id)
    } else if (event.type === 'tool_access.changed') {
      void Promise.allSettled([useToolAccess().refresh(), useChat().refreshSystem()])
    } else {
      useChat().applyRealtime(event)
    }
  }

  function connect() {
    if (!owner || socket) return
    window.clearTimeout(retryTimer)
    const url = new URL('/api/events', window.location.origin)
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
    const connection = new WebSocket(url)
    socket = connection
    const heartbeat = () => {
      window.clearTimeout(heartbeatTimer)
      heartbeatTimer = window.setTimeout(() => connection.close(), 50000)
    }
    heartbeat()
    connection.onmessage = (message) => {
      if (socket !== connection || typeof message.data !== 'string') return
      heartbeat()
      receive(JSON.parse(message.data) as RealtimeEvent)
    }
    connection.onclose = (event) => {
      if (socket !== connection) return
      window.clearTimeout(heartbeatTimer)
      socket = undefined
      connected.value = false
      if (event.code === 4401 || !owner) return
      void useToolAccess()
        .refresh()
        .catch(() => {})
      retryTimer = window.setTimeout(connect, Math.min(1000 * 2 ** retries++, 20000))
    }
  }

  function disconnect() {
    owner = ''
    epoch += 1
    retries = 0
    connected.value = false
    window.clearTimeout(retryTimer)
    window.clearTimeout(heartbeatTimer)
    const connection = socket
    socket = undefined
    connection?.close()
    for (const id of toastTimers.keys()) dismissToast(id)
    notifications.value = []
    useToolAccess().clear()
    liveNotifications.clear()
    window.removeEventListener('click', unlockSound, true)
    window.removeEventListener('keydown', unlockSound, true)
    if (audio) void audio.close().catch(() => {})
    audio = undefined
  }

  function start(userId: string, activeConversation: () => string) {
    if (owner === userId) return
    disconnect()
    owner = userId
    getConversation = activeConversation
    loadSoundSetting()
    window.addEventListener('click', unlockSound, true)
    window.addEventListener('keydown', unlockSound, true)
    void refreshNotifications().catch(() => {})
    void useToolAccess()
      .refresh()
      .catch(() => {})
    connect()
  }

  async function markRead() {
    const session = epoch
    await api('/notifications/read', { method: 'POST' }, useAuth().user?.csrf_token)
    if (session === epoch && !connected.value) await refreshNotifications()
  }

  async function clearNotifications(id?: string) {
    const session = epoch
    await api(
      '/notifications' + (id ? '/' + id : ''),
      { method: 'DELETE' },
      useAuth().user?.csrf_token,
    )
    if (session === epoch && !connected.value) {
      onNotificationChange('clear', id ?? null)
      await refreshNotifications()
    }
  }

  return {
    connected,
    notifications,
    toasts,
    unread,
    sound,
    toggleSound,
    start,
    disconnect,
    markRead,
    clearNotifications,
    dismissToast,
  }
})
