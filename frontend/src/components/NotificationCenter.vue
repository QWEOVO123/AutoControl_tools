<script setup lang="ts">
import { nextTick, ref } from 'vue'
import { Bell, BellOff, Trash2, Volume2, X } from '@lucide/vue'
import { useRealtime } from '../stores/realtime'

const realtime = useRealtime()
const open = ref(false)
const busy = ref(false)
const error = ref('')
const launcher = ref<HTMLButtonElement>()
const closeButton = ref<HTMLButtonElement>()
const dates = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short' })

async function toggleCenter() {
  if (open.value) {
    closeCenter()
    return
  }
  open.value = true
  error.value = ''
  await nextTick()
  closeButton.value?.focus()
  if (realtime.unread) void realtime.markRead().catch(() => {})
}

function closeCenter() {
  open.value = false
  launcher.value?.focus()
}

async function clear(id?: string) {
  busy.value = true
  error.value = ''
  try {
    await realtime.clearNotifications(id)
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : '无法清除通知'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="notification-shell" @keydown.esc="open && closeCenter()">
    <button
      ref="launcher"
      class="notification-launcher"
      aria-label="通知中心"
      :aria-expanded="open"
      aria-controls="notification-center"
      @click="toggleCenter"
    >
      <Bell :size="15" />
      <span v-if="realtime.unread" class="notification-badge">{{
        Math.min(realtime.unread, 99)
      }}</span>
    </button>

    <section v-if="open" id="notification-center" class="notification-panel" aria-label="通知中心">
      <header>
        <div>
          <h2>提醒</h2>
          <small v-if="!realtime.connected">正在重新连接</small>
        </div>
        <div class="notification-actions">
          <button
            class="icon-button"
            :aria-label="realtime.sound ? '关闭提示音' : '开启提示音'"
            :title="realtime.sound ? '关闭提示音' : '开启提示音'"
            @click="realtime.toggleSound"
          >
            <Volume2 v-if="realtime.sound" :size="14" /><BellOff v-else :size="14" />
          </button>
          <button
            ref="closeButton"
            class="icon-button"
            aria-label="关闭通知中心"
            @click="closeCenter"
          >
            <X :size="14" />
          </button>
        </div>
      </header>
      <p v-if="error" class="notification-error" role="alert">{{ error }}</p>
      <p v-if="!realtime.notifications.length" class="notification-empty">还没有提醒。</p>
      <ul v-else class="notification-list">
        <li v-for="item in realtime.notifications" :key="item.id">
          <span class="tiny-square" aria-hidden="true" />
          <div>
            <p>{{ item.message }}</p>
            <time>{{ dates.format(item.due_at * 1000) }}</time>
          </div>
          <button
            class="icon-button"
            aria-label="清除此通知"
            :disabled="busy"
            @click="clear(item.id)"
          >
            <Trash2 :size="13" />
          </button>
        </li>
      </ul>
      <footer v-if="realtime.notifications.length">
        <button class="secondary-button" :disabled="busy" @click="clear()">清除全部</button>
      </footer>
    </section>

    <div v-show="!open" class="notification-toasts" aria-live="polite">
      <TransitionGroup name="notification-toast">
        <article v-for="item in realtime.toasts" :key="item.id" class="notification-toast">
          <span class="notification-toast-icon"><Bell :size="14" /></span>
          <div>
            <strong>提醒</strong>
            <p>{{ item.message }}</p>
          </div>
          <button class="icon-button" aria-label="收起提醒" @click="realtime.dismissToast(item.id)">
            <X :size="13" />
          </button>
        </article>
      </TransitionGroup>
    </div>
  </div>
</template>
