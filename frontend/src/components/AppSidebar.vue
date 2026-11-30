<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Plus,
  AudioLines,
  MessagesSquare,
  Settings2,
  LogOut,
  MoreHorizontal,
  Moon,
  Pencil,
  Sun,
  Trash2,
  Menu,
  X,
} from '@lucide/vue'
import { useAppearance } from '../stores/appearance'
import { useChat } from '../stores/chat'
import { useAuth } from '../stores/auth'
import type { Conversation } from '../types'
import ConversationDialog from './ConversationDialog.vue'

const chat = useChat(),
  auth = useAuth(),
  appearance = useAppearance(),
  route = useRoute(),
  router = useRouter()
const mobileOpen = ref(false),
  menu = ref<string | null>(null),
  error = ref('')
const dialog = ref<{ item: Conversation; action: 'rename' | 'delete' } | null>(null)
const pending = ref(false)
function newChat() {
  void router.push('/chat')
  mobileOpen.value = false
}
function selectConversation() {
  mobileOpen.value = false
  menu.value = null
}
function manageConversation(item: Conversation, action: 'rename' | 'delete') {
  dialog.value = { item, action }
  menu.value = null
}
onMounted(async () => {
  try {
    await chat.initialize()
  } catch (e) {
    error.value = String(e instanceof Error ? e.message : e)
  }
})
async function logout() {
  if (chat.streamingId) await chat.stop(chat.streamingId).catch(() => {})
  chat.clear()
  await auth.logout().catch(() => {})
  await router.push('/login')
}
async function confirm(value: string) {
  if (!dialog.value) return
  pending.value = true
  error.value = ''
  try {
    const { item, action } = dialog.value
    if (action === 'rename') await chat.rename(item.id, value)
    else {
      await chat.remove(item.id)
      if (route.params.id === item.id) await router.push('/chat')
    }
    dialog.value = null
  } catch (e) {
    error.value = e instanceof Error ? e.message : '操作失败'
  } finally {
    pending.value = false
  }
}
</script>

<template>
  <button v-if="!mobileOpen" class="mobile-menu" aria-label="打开导航" @click="mobileOpen = true">
    <Menu :size="18" />
  </button>
  <div v-if="mobileOpen" class="sidebar-shade" @click="mobileOpen = false" />
  <aside :class="['sidebar', { 'mobile-open': mobileOpen }]" @keydown.esc="mobileOpen = false">
    <RouterLink to="/chat" class="brand" @click="mobileOpen = false">
      <span class="brand-mark" aria-hidden="true" />
      <span>
        <span class="brand-name">Agent Studio</span>
        <span class="brand-note">本地工作台</span>
      </span>
    </RouterLink>
    <button class="new-chat" @click="newChat"><Plus :size="15" />新对话</button>
    <div class="nav-label">工作区</div>
    <RouterLink
      to="/chat"
      :class="['nav-item', { active: route.path.startsWith('/chat') }]"
      @click="mobileOpen = false"
    >
      <MessagesSquare :size="16" />对话<span class="nav-count">{{
        chat.conversations.length
      }}</span>
    </RouterLink>
    <RouterLink
      to="/media"
      :class="['nav-item', { active: route.path === '/media' }]"
      @click="mobileOpen = false"
    >
      <AudioLines :size="16" />识别
    </RouterLink>
    <div class="nav-label">最近</div>
    <nav class="conversation-list" aria-label="历史会话">
      <p v-if="!chat.conversations.length" class="sidebar-empty">
        还没有会话。开始一次对话，它会出现在这里。
      </p>
      <div
        v-for="item in chat.conversations"
        :key="item.id"
        :class="['conversation-row', { selected: route.params.id === item.id }]"
      >
        <RouterLink :to="`/chat/${item.id}`" @click="selectConversation">
          <span>{{ item.title }}</span>
        </RouterLink>
        <button
          class="conversation-more icon-button"
          :aria-label="`管理会话 ${item.title}`"
          :aria-expanded="menu === item.id"
          @click="menu = menu === item.id ? null : item.id"
        >
          <MoreHorizontal :size="15" />
        </button>
        <div v-if="menu === item.id" class="conversation-menu">
          <button @click="manageConversation(item, 'rename')"><Pencil :size="13" />重命名</button>
          <button class="danger-text" @click="manageConversation(item, 'delete')">
            <Trash2 :size="13" />删除
          </button>
        </div>
      </div>
    </nav>
    <div class="sidebar-bottom">
      <div class="env-line">
        <i />
        <span>{{ chat.system?.platform ?? '未连接' }}</span>
        <span>·</span>
        <span>{{ chat.system?.model ?? '—' }}</span>
      </div>
      <RouterLink
        to="/settings"
        :class="['nav-item', { active: route.path === '/settings' }]"
        @click="mobileOpen = false"
      >
        <Settings2 :size="16" />设置与工具
      </RouterLink>
      <div class="account-row">
        <span class="avatar">{{ auth.user?.username.slice(0, 1).toUpperCase() }}</span>
        <div>
          <strong>{{ auth.user?.username }}</strong>
          <small>已登录</small>
        </div>
        <button
          class="icon-button"
          :aria-label="appearance.theme === 'dark' ? '切换到浅色' : '切换到深色'"
          :title="appearance.theme === 'dark' ? '切换到浅色' : '切换到深色'"
          @click="appearance.toggleTheme()"
        >
          <Sun v-if="appearance.theme === 'dark'" :size="15" />
          <Moon v-else :size="15" />
        </button>
        <button class="icon-button" aria-label="退出登录" title="退出登录" @click="logout">
          <LogOut :size="15" />
        </button>
      </div>
    </div>
  </aside>
  <ConversationDialog
    v-if="dialog"
    :item="dialog.item"
    :action="dialog.action"
    :pending="pending"
    :error="error"
    @close="dialog = null"
    @confirm="confirm"
  />
  <div v-else-if="error" class="global-notice" role="alert">
    <span>{{ error }}</span>
    <button class="icon-button" aria-label="关闭提示" @click="error = ''">
      <X :size="14" />
    </button>
  </div>
</template>
