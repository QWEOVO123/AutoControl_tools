<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useToolAccess } from '../stores/toolAccess'
import type { McpApproval } from '../types'

const access = useToolAccess()
const modal = ref<HTMLDialogElement>()
const handling = ref<McpApproval>()
const busy = ref(false)
const error = ref('')
const current = computed(() => handling.value ?? access.snapshot?.pending[0])

watch(
  [modal, current],
  ([dialog, request]) => {
    if (request && dialog && !dialog.open) dialog.showModal()
    if (!request && dialog?.open) dialog.close()
  },
  { flush: 'post' },
)

function dismissError() {
  error.value = ''
  handling.value = undefined
}

async function decide(approve: boolean) {
  const request = current.value
  if (busy.value || !request) return
  if (error.value) {
    dismissError()
    return
  }
  handling.value = request
  busy.value = true
  try {
    await access.change('/approvals/' + request.id, 'POST', { approve })
    handling.value = undefined
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '连接审批失败。'
    void access.refresh().catch(() => {})
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <dialog
    ref="modal"
    class="app-dialog"
    aria-labelledby="mcp-approval-title"
    @cancel.prevent="decide(false)"
  >
    <template v-if="current">
      <h2 id="mcp-approval-title">允许 Agent 连接 MCP？</h2>
      <p>
        {{
          current.transport === 'stdio'
            ? '允许后，后端会启动这个预配置的本地服务。'
            : '允许后，后端会连接这个 HTTP 端点。'
        }}
      </p>
      <code class="mcp-approval-target">{{ current.target }}</code>
      <p>授权后，此账号可调用该服务的工具，直到你在设置中移除连接。</p>
      <div v-if="error" class="error-banner" role="alert">{{ error }}</div>
      <div class="dialog-actions">
        <button v-if="error" class="secondary-button" type="button" @click="dismissError">
          关闭
        </button>
        <template v-else>
          <button
            class="secondary-button"
            type="button"
            autofocus
            :disabled="busy"
            @click="decide(false)"
          >
            拒绝
          </button>
          <button class="primary-button" type="button" :disabled="busy" @click="decide(true)">
            {{ busy ? '正在处理…' : '允许连接' }}
          </button>
        </template>
      </div>
    </template>
  </dialog>
</template>

<style scoped>
.mcp-approval-target {
  display: block;
  margin: 0.75rem 0;
  overflow-wrap: anywhere;
}
</style>
