<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { Plug, ShieldCheck } from '@lucide/vue'
import { useToolAccess } from '../stores/toolAccess'

const access = useToolAccess()
const url = ref('')
const configured = ref('')
const busy = ref(false)
const error = ref('')

function showError(cause: unknown) {
  error.value = cause instanceof Error ? cause.message : '无法更新工具设置。'
}

onMounted(() => access.refresh().catch(showError))

async function change(path: string, method: string, body?: object) {
  busy.value = true
  error.value = ''
  try {
    await access.change(path, method, body)
    return true
  } catch (cause) {
    showError(cause)
    return false
  } finally {
    busy.value = false
  }
}

async function connectUrl() {
  if (await change('/connections', 'POST', { url: url.value.trim() })) url.value = ''
}

async function connectConfigured() {
  if (await change('/connections', 'POST', { configured_server: configured.value }))
    configured.value = ''
}
</script>

<template>
  <section class="settings-section tool-access-settings">
    <div class="section-heading">
      <Plug :size="20" />
      <div>
        <h2>MCP 连接</h2>
        <p>手动连接服务，或在对话中由 Agent 发起连接申请。</p>
      </div>
    </div>
    <div v-if="error" class="error-banner" role="alert">{{ error }}</div>
    <form class="connection-form" @submit.prevent="connectUrl">
      <label for="mcp-endpoint">Streamable HTTP 端点</label>
      <div>
        <input
          id="mcp-endpoint"
          v-model="url"
          type="url"
          class="text-input"
          placeholder="https://example.com/mcp"
          maxlength="2048"
          autocomplete="off"
          spellcheck="false"
          required
        />
        <button class="primary-button" :disabled="busy || !url.trim()">连接</button>
      </div>
    </form>
    <form
      v-if="access.snapshot?.configured_servers.length"
      class="connection-form"
      @submit.prevent="connectConfigured"
    >
      <label for="mcp-configured">服务端预配置</label>
      <div>
        <select id="mcp-configured" v-model="configured" class="text-input" required>
          <option value="" disabled>选择服务</option>
          <option
            v-for="server in access.snapshot.configured_servers"
            :key="server"
            :value="server"
          >
            {{ server }}
          </option>
        </select>
        <button class="secondary-button" :disabled="busy || !configured">连接预配置服务</button>
      </div>
    </form>
    <ul v-if="access.snapshot?.connections.length" class="mcp-connections">
      <li v-for="server in access.snapshot.connections" :key="server.id">
        <div>
          <strong>{{ server.name }}</strong>
          <code>{{ server.target }}</code>
          <small v-if="!server.available">配置已变更，需重新连接</small>
        </div>
        <button
          type="button"
          class="secondary-button"
          :aria-label="'移除 ' + server.name"
          :disabled="busy"
          @click="change('/connections/' + server.id, 'DELETE')"
        >
          移除
        </button>
      </li>
    </ul>
    <p v-else-if="access.snapshot" class="empty-connections">暂无已授权的 MCP 服务。</p>
  </section>
  <section class="settings-section tool-access-settings">
    <div class="section-heading">
      <ShieldCheck :size="20" />
      <div>
        <h2>高级开发工具</h2>
        <p>允许 Agent 使用后端预装的本地插件。</p>
      </div>
    </div>
    <button
      class="secondary-button"
      type="button"
      role="switch"
      aria-label="高级开发工具"
      :aria-checked="!!access.snapshot?.advanced_enabled"
      :disabled="busy || !access.snapshot"
      @click="change('/advanced', 'PUT', { enabled: !access.snapshot?.advanced_enabled })"
    >
      {{ access.snapshot?.advanced_enabled ? '已开启' : '已关闭' }}
    </button>
  </section>
</template>

<style scoped>
.connection-form {
  display: grid;
  gap: 6px;
  margin-top: 12px;
}
.connection-form > div,
.mcp-connections li {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
.connection-form .text-input {
  flex: 1 1 230px;
}
.mcp-connections {
  list-style: none;
  margin: 16px 0 0;
  padding: 0;
}
.mcp-connections li {
  justify-content: space-between;
  padding-block: 10px;
  border-top: 1px solid var(--line);
}
.mcp-connections li > div {
  min-width: 0;
  display: grid;
  gap: 4px;
}
.mcp-connections code {
  overflow-wrap: anywhere;
}
.mcp-connections small,
.empty-connections {
  color: var(--muted);
}
.empty-connections {
  margin-bottom: 0;
}
</style>
