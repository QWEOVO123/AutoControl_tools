<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { Eye, EyeOff } from '@lucide/vue'
import { useAuth } from '../stores/auth'
const auth = useAuth(),
  router = useRouter()
const username = ref(''),
  password = ref(''),
  visible = ref(false),
  busy = ref(false),
  error = ref('')
async function submit() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await auth.login(username.value.trim(), password.value)
    password.value = ''
    await router.replace('/chat')
  } catch (e) {
    error.value = e instanceof Error ? e.message : '暂时无法登录'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="login-page">
    <section class="login-story">
      <div class="brand">
        <span class="brand-mark"><i /><i /><i /><i /></span>
        <span>
          <span class="brand-name">Agent Studio</span>
          <span class="brand-note">本地工作台</span>
        </span>
      </div>
      <div class="login-story-body">
        <span class="eyebrow">本机运行</span>
        <h1>读文件、跑命令、查资料，<br />都在这台电脑上。</h1>
        <p class="login-story-copy">会话记录、工具输出和附件都留在本地目录，不上传到别处。</p>
        <ul class="login-facts">
          <li><i />仅监听 127.0.0.1</li>
          <li><i />单账户，没有默认密码</li>
          <li><i />工具调用可以逐条追溯</li>
        </ul>
      </div>
      <div class="login-foot">AGENT STUDIO · 本地工作空间</div>
    </section>
    <section class="login-form-side">
      <div class="login-form-wrap">
        <span class="eyebrow">登录</span>
        <h2>使用你的账户</h2>
        <p class="login-description">账户在本机创建，数据也保存在本机。</p>
        <form @submit.prevent="submit">
          <label for="username">账户</label>
          <input
            id="username"
            v-model="username"
            class="text-input"
            autocomplete="username"
            placeholder="账户名称"
            maxlength="32"
            required
            autofocus
          />
          <label for="password">密码</label>
          <div class="password-input">
            <input
              id="password"
              v-model="password"
              :type="visible ? 'text' : 'password'"
              class="text-input"
              autocomplete="current-password"
              placeholder="登录密码"
              maxlength="128"
              required
            />
            <button
              type="button"
              class="icon-button"
              :aria-label="visible ? '隐藏密码' : '显示密码'"
              @click="visible = !visible"
            >
              <EyeOff v-if="visible" :size="15" /><Eye v-else :size="15" />
            </button>
          </div>
          <div v-if="error" class="error-banner" role="alert">{{ error }}</div>
          <button type="submit" class="primary-button login-submit" :disabled="busy">
            {{ busy ? '正在验证…' : '进入工作台' }}
          </button>
        </form>
        <div class="login-note">账户由本机命令 <code>my-ai-agent-user create</code> 创建。</div>
      </div>
    </section>
  </div>
</template>
