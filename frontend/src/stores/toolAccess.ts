import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api } from '../api/client'
import type { ToolAccessSnapshot } from '../types'
import { useAuth } from './auth'
import { useChat } from './chat'

export const useToolAccess = defineStore('toolAccess', () => {
  const snapshot = ref<ToolAccessSnapshot>()
  let revision = 0

  function clear() {
    revision++
    snapshot.value = undefined
  }

  async function refresh() {
    const current = ++revision
    const data = await api<ToolAccessSnapshot>('/tool-access')
    if (current === revision) snapshot.value = data
  }

  async function change(path: string, method: string, body?: object) {
    const owner = useAuth().user?.id
    await api(
      '/tool-access' + path,
      { method, body: body && JSON.stringify(body) },
      useAuth().user?.csrf_token,
    )
    if (owner && owner === useAuth().user?.id) {
      await Promise.allSettled([refresh(), useChat().refreshSystem()])
    }
  }

  return { snapshot, clear, refresh, change }
})
