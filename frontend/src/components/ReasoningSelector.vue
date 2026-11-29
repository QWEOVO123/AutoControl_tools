<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { BrainCircuit, Check, ChevronDown } from '@lucide/vue'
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
      @click="chooseLevel"
      @keydown.down.prevent="!open && chooseLevel()"
      @keydown.up.prevent="!open && chooseLevel()"
    >
      <BrainCircuit :size="16" aria-hidden="true" />
      <span>思考强度</span>
      <strong>{{ levels.find((level) => level.value === model)?.label }}</strong>
      <ChevronDown :size="14" aria-hidden="true" />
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
        <Check v-if="level.value === model" :size="15" aria-hidden="true" />
      </button>
    </div>
  </div>
</template>

<style scoped>
.reasoning-selector {
  position: relative;
  flex-shrink: 0;
  font-size: 0.78rem;
}
.reasoning-trigger,
.reasoning-options button {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--ink);
  white-space: nowrap;
}
.reasoning-trigger {
  min-height: 34px;
  padding: 0 8px;
  border: 1px solid #97cbb63b;
  border-radius: 9px;
  background: #85bfa518;
}
.reasoning-trigger > span {
  color: var(--muted);
}
.reasoning-trigger strong,
.reasoning-trigger > svg:first-child,
.reasoning-options button[aria-selected='true'] {
  color: var(--accent);
}
.reasoning-trigger[aria-expanded='true'] > svg:last-child {
  transform: rotate(180deg);
}
.reasoning-options {
  position: absolute;
  z-index: 30;
  inset-inline-end: 0;
  inset-block-end: calc(100% + 8px);
  width: 140px;
  padding: 5px;
  border: 1px solid #a0d0bb55;
  border-radius: 12px;
  background: #172a2bdc;
  box-shadow: 0 10px 32px #0008;
  backdrop-filter: blur(16px) saturate(1.3);
}
.reasoning-options button {
  justify-content: space-between;
  width: 100%;
  min-height: 34px;
  padding: 5px 10px;
  border-radius: 7px;
}
.reasoning-trigger:hover,
.reasoning-options button:hover,
.reasoning-options button:focus-visible,
.reasoning-options button[aria-selected='true'] {
  background-color: #99d6b329;
}
.reasoning-options button:focus-visible {
  outline: 1px solid var(--accent);
  outline-offset: -1px;
}
</style>
