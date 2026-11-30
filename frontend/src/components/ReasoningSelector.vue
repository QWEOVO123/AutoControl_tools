<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { Check, ChevronDown } from '@lucide/vue'
import type { ReasoningEffort } from '../types'

const model = defineModel<ReasoningEffort>({ required: true })
const levels: { value: ReasoningEffort; label: string }[] = [
  { value: 'none', label: '关闭' },
  { value: 'low', label: '低' },
  { value: 'high', label: '高' },
  { value: 'max', label: '最高' },
]
const open = ref(false)
const root = ref<HTMLElement>()
const trigger = ref<HTMLButtonElement>()

function close(restoreFocus = false) {
  open.value = false
  if (restoreFocus) trigger.value?.focus()
}

function options() {
  return Array.from(root.value?.querySelectorAll<HTMLButtonElement>('[role="option"]') ?? [])
}

async function chooseLevel() {
  if (open.value) {
    close()
    return
  }
  open.value = true
  await nextTick()
  options()[levels.findIndex((level) => level.value === model.value)]?.focus()
}

function selectLevel(value: ReasoningEffort) {
  model.value = value
  close(true)
}

function onOptionsKey(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    event.preventDefault()
    close(true)
    return
  }
  const items = options()
  const current = items.indexOf(document.activeElement as HTMLButtonElement)
  const move = { ArrowDown: current + 1, ArrowUp: current - 1, Home: 0, End: items.length - 1 }
  const index = move[event.key as keyof typeof move]
  if (index === undefined) return
  event.preventDefault()
  items[(index + items.length) % items.length]?.focus()
}

function closeOutside(event: Event) {
  if (event.target instanceof Node && !root.value?.contains(event.target)) close()
}

onMounted(() => {
  document.addEventListener('pointerdown', closeOutside)
  document.addEventListener('focusin', closeOutside)
})
onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', closeOutside)
  document.removeEventListener('focusin', closeOutside)
})
</script>

<template>
  <div ref="root" class="reasoning-selector">
    <button
      ref="trigger"
      class="reasoning-trigger"
      type="button"
      aria-haspopup="listbox"
      aria-controls="reasoning-levels"
      :aria-expanded="open"
      title="思考强度"
      @click="chooseLevel"
      @keydown.down.prevent="!open && chooseLevel()"
      @keydown.up.prevent="!open && chooseLevel()"
    >
      <span>思考</span>
      <strong>{{ levels.find((level) => level.value === model)?.label }}</strong>
      <ChevronDown :size="12" aria-hidden="true" />
    </button>
    <div
      v-show="open"
      id="reasoning-levels"
      class="reasoning-options"
      role="listbox"
      aria-label="思考强度"
      @keydown="onOptionsKey"
    >
      <button
        v-for="level in levels"
        :key="level.value"
        type="button"
        role="option"
        tabindex="-1"
        :aria-selected="level.value === model"
        @click="selectLevel(level.value)"
      >
        <span>{{ level.label }}</span>
        <Check v-if="level.value === model" :size="13" aria-hidden="true" />
      </button>
    </div>
  </div>
</template>
