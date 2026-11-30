<script setup lang="ts">
import { computed, onBeforeUnmount, watch } from 'vue'
import { useRoute } from 'vue-router'
import AppSidebar from './components/AppSidebar.vue'
import ElevationDialog from './components/ElevationDialog.vue'
import McpApprovalDialog from './components/McpApprovalDialog.vue'
import NotificationCenter from './components/NotificationCenter.vue'
import { useAppearance } from './stores/appearance'
import { useAuth } from './stores/auth'
import { useRealtime } from './stores/realtime'
const route = useRoute()
const login = computed(() => route.path === '/login')
const appearance = useAppearance()
const auth = useAuth()
const realtime = useRealtime()
const notificationsEnabled = computed(() => !login.value && !!auth.user)
watch(
  () => (notificationsEnabled.value ? auth.user?.id : undefined),
  (userId) => {
    if (userId)
      realtime.start(userId, () => (typeof route.params.id === 'string' ? route.params.id : ''))
    else realtime.disconnect()
  },
  { immediate: true },
)
onBeforeUnmount(realtime.disconnect)
const wallpaper = computed(() =>
  appearance.background ? { '--workspace-image': `url("${appearance.background}")` } : {},
)
</script>

<template>
  <div
    :class="[
      'app-frame',
      {
        'login-frame': login,
        'custom-wallpaper': !login && !!appearance.background,
        'has-notifications': notificationsEnabled,
      },
    ]"
    :style="login ? {} : wallpaper"
  >
    <div class="shell">
      <AppSidebar v-if="!login" />
      <main class="main-frame"><RouterView /></main>
    </div>
    <NotificationCenter v-if="notificationsEnabled" />
    <McpApprovalDialog v-if="notificationsEnabled" />
    <ElevationDialog v-if="notificationsEnabled" />
  </div>
</template>
