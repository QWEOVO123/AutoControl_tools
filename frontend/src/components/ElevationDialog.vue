<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useToolAccess } from '../stores/toolAccess'

const access = useToolAccess()
const modal = ref<HTMLDialogElement>()
const deferred = ref('')
const current = computed(() => access.snapshot?.elevation_requests?.[0])

watch(
  [modal, current, deferred],
  ([dialog, request, delayedId]) => {
    if (!dialog) return
    if (request && request.id !== delayedId) {
      if (!dialog.open) dialog.showModal()
    } else if (dialog.open) dialog.close()
  },
  { flush: 'post' },
)
</script>

<template>
  <dialog
    ref="modal"
    class="app-dialog"
    aria-labelledby="elevation-title"
    @cancel.prevent="deferred = current?.id ?? ''"
  >
    <template v-if="current">
      <h2 id="elevation-title">Agent 请求管理员权限</h2>
      <p>
        <code>{{ current.tool }}</code>
      </p>
      <p>{{ current.reason }}</p>
      <p>请在独立审批页核对参数并决定是否允许这次操作。</p>
      <div class="dialog-actions">
        <button class="secondary-button" type="button" @click="deferred = current.id">
          稍后处理
        </button>
        <a
          class="primary-button"
          :href="current.approval_url"
          target="_blank"
          rel="noopener noreferrer"
        >
          查看并审批
        </a>
      </div>
    </template>
  </dialog>
  <button
    v-if="current && deferred === current.id"
    type="button"
    class="secondary-button elevation-pending"
    @click="deferred = ''"
  >
    待提权审批
  </button>
</template>

<style scoped>
.elevation-pending {
  position: fixed;
  inset: auto 1rem 1rem auto;
  z-index: 20;
}
</style>
