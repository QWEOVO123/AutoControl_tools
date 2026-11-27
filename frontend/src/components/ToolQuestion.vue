<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { api } from '../api/client'
import { useAuth } from '../stores/auth'

interface Question {
  id: string
  question: string
  options: string[]
}

const props = defineProps<{ conversationId: string; enabled: boolean }>()
const auth = useAuth()
const pending = ref<Question[]>([])
const drafts = ref<Record<string, string>>({})
const busy = ref(false)
const error = ref('')
let timer: number | undefined
let generation = 0
const endpoint = (id: string) => '/conversations/' + id + '/questions'

async function refresh() {
  const id = props.conversationId
  const version = generation
  if (!id || !props.enabled) return
  try {
    const result = await api<Question[]>(endpoint(id))
    if (version === generation) pending.value = result
  } catch {
    // The next poll can recover after a transient connection failure.
  } finally {
    if (version === generation) timer = window.setTimeout(refresh, 1500)
  }
}

function stop() {
  generation += 1
  window.clearTimeout(timer)
}

watch(
  () => [props.conversationId, props.enabled],
  () => {
    stop()
    pending.value = []
    drafts.value = {}
    error.value = ''
    void refresh()
  },
  { immediate: true },
)
onBeforeUnmount(stop)

async function send(question: Question, answer: string) {
  if (!answer.trim() || busy.value) return
  busy.value = true
  error.value = ''
  try {
    await api(
      endpoint(props.conversationId) + '/' + question.id,
      { method: 'POST', body: JSON.stringify({ answer }) },
      auth.user?.csrf_token,
    )
    pending.value = pending.value.filter((item) => item.id !== question.id)
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : '回复失败'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section
    v-for="question in pending"
    :key="question.id"
    class="tool-question info-banner"
    aria-label="智能体向你提问"
  >
    <p>{{ question.question }}</p>
    <div v-if="question.options.length" class="question-options">
      <button
        v-for="choice in question.options"
        :key="choice"
        :disabled="busy"
        @click="send(question, choice)"
      >
        {{ choice }}
      </button>
    </div>
    <form class="question-reply" @submit.prevent="send(question, drafts[question.id] ?? '')">
      <input
        v-model="drafts[question.id]"
        maxlength="8000"
        aria-label="输入回答"
        placeholder="输入回答"
      />
      <button :disabled="busy || !drafts[question.id]?.trim()">回复</button>
    </form>
    <span v-if="error" role="alert">{{ error }}</span>
  </section>
</template>

<style scoped>
.tool-question {
  display: grid;
  gap: 0.65rem;
  margin-bottom: 0.75rem;
}
.tool-question p {
  margin: 0;
  white-space: pre-wrap;
  overflow: auto;
  max-height: 14rem;
}
.question-options,
.question-reply {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}
.question-reply input {
  flex: 1 1 12rem;
  min-width: 0;
  color: inherit;
  background: transparent;
  padding: 0.45rem;
  border: 1px solid currentColor;
  border-radius: 0.4rem;
}
</style>
