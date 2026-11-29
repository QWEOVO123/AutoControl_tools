<script setup lang="ts">
import { nextTick, ref } from 'vue'
import { Bell, BellOff, Clock3, Trash2, Volume2, X } from '@lucide/vue'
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
      class="icon-button notification-launcher"
      aria-label="通知中心"
      :aria-expanded="open"
      aria-controls="notification-center"
      @click="toggleCenter"
    >
      <Bell :size="20" />
      <span v-if="realtime.unread" class="notification-badge">{{
        Math.min(realtime.unread, 99)
      }}</span>
    </button>

    <section v-if="open" id="notification-center" class="notification-panel" aria-label="通知中心">
      <header>
        <div>
          <h2>通知中心</h2>
          <small v-if="!realtime.connected">正在重新连接</small>
        </div>
        <div class="notification-actions">
          <button
            class="icon-button"
            :aria-label="realtime.sound ? '关闭提示音' : '开启提示音'"
            :title="realtime.sound ? '关闭提示音' : '开启提示音'"
            @click="realtime.toggleSound"
          >
            <Volume2 v-if="realtime.sound" :size="17" /><BellOff v-else :size="17" />
          </button>
          <button
            ref="closeButton"
            class="icon-button"
            aria-label="关闭通知中心"
            @click="closeCenter"
          >
            <X :size="17" />
          </button>
        </div>
      </header>
      <p v-if="error" class="notification-error" role="alert">{{ error }}</p>
      <p v-if="!realtime.notifications.length" class="notification-empty">暂无通知</p>
      <ul v-else class="notification-list">
        <li v-for="item in realtime.notifications" :key="item.id">
          <Clock3 :size="16" aria-hidden="true" />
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
            <Trash2 :size="15" />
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
          <span class="notification-toast-icon"><Bell :size="17" /></span>
          <div>
            <strong>提醒</strong>
            <p>{{ item.message }}</p>
          </div>
          <button class="icon-button" aria-label="收起提醒" @click="realtime.dismissToast(item.id)">
            <X :size="16" />
          </button>
        </article>
      </TransitionGroup>
    </div>
  </div>
</template>

<style scoped>
.notification-shell {
  position: fixed;
  inset-block-start: 15px;
  inset-inline-end: 18px;
  z-index: 55;
}
.notification-launcher {
  position: relative;
  width: 38px;
  height: 38px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface);
}
.notification-badge {
  position: absolute;
  inset-block-start: -5px;
  inset-inline-end: -5px;
  min-width: 16px;
  border-radius: 12px;
  padding: 1px 4px;
  background: #78e0aa;
  color: #11251c;
  font:
    700 10px/1.4 system-ui,
    sans-serif;
}
.notification-panel,
.notification-toast {
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--text);
  border-radius: 15px;
  box-shadow: 0 12px 42px #0006;
}
.notification-panel,
.notification-toasts {
  position: absolute;
  inset-block-start: 46px;
  inset-inline-end: 0;
  width: min(360px, calc(100vw - 28px));
}
.notification-panel header,
.notification-panel footer,
.notification-error,
.notification-empty {
  padding: 12px 14px;
  margin: 0;
}
.notification-panel header,
.notification-panel footer,
.notification-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}
.notification-panel header {
  justify-content: space-between;
}
.notification-panel footer {
  justify-content: flex-end;
}
.notification-panel h2 {
  margin: 0;
  font-size: 16px;
}
.notification-panel small,
.notification-empty,
.notification-list time {
  color: var(--muted);
}
.notification-list {
  list-style: none;
  padding: 0 14px;
  margin: 0;
  max-height: min(440px, 60vh);
  overflow: auto;
}
.notification-list li,
.notification-toast {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: start;
  gap: 10px;
}
.notification-list li {
  border-top: 1px solid var(--border);
  padding: 11px 0;
}
.notification-list p,
.notification-toast p {
  margin: 0;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
.notification-list time {
  font-size: 12px;
}
.notification-toast {
  margin-block-end: 8px;
  padding: 12px;
}
.notification-toast strong {
  display: block;
  font-size: 12px;
  margin-bottom: 3px;
}
.notification-toast-icon {
  display: grid;
  place-items: center;
  width: 30px;
  height: 30px;
  border-radius: 8px;
  color: #78e0aa;
  background: #78e0aa20;
}
.notification-toast-enter-active,
.notification-toast-leave-active {
  transition:
    opacity 160ms,
    transform 160ms;
}
.notification-toast-enter-from,
.notification-toast-leave-to {
  opacity: 0;
  transform: translateY(-6px);
}
@media (prefers-reduced-motion: reduce) {
  .notification-toast-enter-active,
  .notification-toast-leave-active {
    transition: none;
  }
}
</style>
