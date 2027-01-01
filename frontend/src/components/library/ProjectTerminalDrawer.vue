<script setup lang="ts">
// Bottom collapsible project-level terminal drawer: shared project container with per-person
// isolated PTY shells and one-click environment reset. Pure props/emits view so the scene stays
// standalone (grade A).
import type { ProjectTerminalBinder } from '@/components/library/ProjectTerminalHost.vue'
import type { TerminalName } from '@/composables/useTaskTerminals'

import { computed, onBeforeUnmount, ref } from 'vue'

import BaseButton from '@/components/base/BaseButton.vue'
import ConfirmDialog from '@/components/base/ConfirmDialog.vue'
import ProjectTerminalHost from '@/components/library/ProjectTerminalHost.vue'
import { t } from '@/i18n'

const props = defineProps<{
  /** Drawer is expanded; defaults to collapsed in ProjectFiles so non-code projects stay clean. */
  open: boolean
  terminalIds: string[]
  terminalNames: Record<string, TerminalName>
  activeTerminalId: string | null
  resetting: boolean
  resetGeneration: number
  resetError: string
  bindTerminal: ProjectTerminalBinder
}>()

const emit = defineEmits<{
  collapse: []
  'select-terminal': [id: string]
  'add-terminal': []
  'close-terminal': [id: string]
  'named-terminal': [id: string, name: Partial<TerminalName>]
  'reset-environment': []
  'clear-reset-error': []
}>()

function labelOf(id: string, index: number): string {
  const info = props.terminalNames[id]
  const base = `${t('work.library.projectFiles.terminal')} ${info?.number ?? index + 1}`
  return info?.program ? `${base} · ${info.program}` : base
}

const resetDialog = ref(false)
function confirmReset() {
  resetDialog.value = false
  emit('reset-environment')
}

// ---- vertical resize sash ----
const MIN_HEIGHT = 160
const MAX_HEIGHT = 560
const DEFAULT_HEIGHT = 260
const height = ref(DEFAULT_HEIGHT)
const dragging = ref(false)
let stopDrag: (() => void) | null = null

function startResize(event: PointerEvent) {
  if (event.button !== 0) return
  event.preventDefault()
  const handle = event.currentTarget as HTMLElement
  handle.setPointerCapture?.(event.pointerId)
  const startY = event.clientY
  const startHeight = height.value
  dragging.value = true
  const move = (e: PointerEvent) => {
    const next = Math.round(startHeight + (startY - e.clientY))
    height.value = Math.max(MIN_HEIGHT, Math.min(MAX_HEIGHT, next))
  }
  const stop = () => {
    handle.removeEventListener('pointermove', move)
    handle.removeEventListener('pointerup', stop)
    handle.removeEventListener('pointercancel', stop)
    dragging.value = false
    stopDrag = null
  }
  handle.addEventListener('pointermove', move)
  handle.addEventListener('pointerup', stop)
  handle.addEventListener('pointercancel', stop)
  stopDrag = stop
}

function onSashKey(event: KeyboardEvent) {
  if (event.key === 'ArrowUp') height.value = Math.min(MAX_HEIGHT, height.value + 24)
  else if (event.key === 'ArrowDown') height.value = Math.max(MIN_HEIGHT, height.value - 24)
  else if (event.key === 'Home') height.value = DEFAULT_HEIGHT
  else return
  event.preventDefault()
}

onBeforeUnmount(() => stopDrag?.())

const drawerStyle = computed(() => ({ height: `${height.value}px` }))
</script>

<template>
  <section
    v-if="props.open"
    class="project-terminal"
    :style="drawerStyle"
    :aria-label="t('work.library.projectFiles.terminal')"
  >
    <!-- eslint-disable-next-line vuejs-accessibility/no-static-element-interactions -- focusable horizontal splitter -->
    <div
      class="project-terminal__sash"
      :class="{ 'project-terminal__sash--drag': dragging }"
      role="separator"
      aria-orientation="horizontal"
      tabindex="0"
      :aria-valuenow="height"
      :aria-valuemin="MIN_HEIGHT"
      :aria-valuemax="MAX_HEIGHT"
      :aria-label="t('work.library.projectFiles.terminalResize')"
      @pointerdown="startResize"
      @keydown="onSashKey"
      @dblclick="height = DEFAULT_HEIGHT"
    />
    <header class="project-terminal__head">
      <div class="project-terminal__tabs" role="group" :aria-label="t('work.library.projectFiles.terminal')">
        <div
          v-for="(id, index) in props.terminalIds"
          :key="id"
          class="project-terminal__pill"
          :class="{ 'project-terminal__pill--on': id === props.activeTerminalId }"
        >
          <button
            type="button"
            class="project-terminal__pill-main"
            :aria-current="id === props.activeTerminalId ? 'true' : undefined"
            @click="emit('select-terminal', id)"
          >
            <v-icon icon="mdi-console" size="14" class="project-terminal__icon" />
            <span class="project-terminal__name">{{ labelOf(id, index) }}</span>
          </button>
          <button
            type="button"
            class="project-terminal__pill-close"
            :aria-label="t('work.room.taskFiles.closeTab', { name: labelOf(id, index) })"
            :title="t('work.room.taskFiles.closeTab', { name: labelOf(id, index) })"
            @click="emit('close-terminal', id)"
          >
            <v-icon icon="mdi-close" size="13" />
          </button>
        </div>
        <BaseButton
          kind="ghost"
          size="sm"
          icon="mdi-plus"
          :aria-label="t('work.room.terminal.new')"
          :title="t('work.room.terminal.new')"
          @click="emit('add-terminal')"
        />
      </div>
      <div class="project-terminal__end">
        <span class="project-terminal__hint t-meta">{{ t('work.library.projectFiles.terminalHint') }}</span>
        <BaseButton
          kind="ghost"
          size="sm"
          prepend-icon="mdi-restart"
          :loading="props.resetting"
          @click="resetDialog = true"
        >
          {{ t('work.library.projectFiles.resetEnv') }}
        </BaseButton>
        <BaseButton
          kind="ghost"
          size="sm"
          icon="mdi-chevron-down"
          :aria-label="t('work.library.projectFiles.terminalHide')"
          :title="t('work.library.projectFiles.terminalHide')"
          @click="emit('collapse')"
        />
      </div>
    </header>
    <div v-if="props.resetError" class="project-terminal__error" role="alert">
      <span>{{ props.resetError }}</span>
      <BaseButton
        kind="ghost"
        size="sm"
        icon="mdi-close"
        :aria-label="t('global.close')"
        @click="emit('clear-reset-error')"
      />
    </div>
    <div class="project-terminal__body">
      <ProjectTerminalHost
        v-for="id in props.terminalIds"
        v-show="id === props.activeTerminalId"
        :key="`${id}-${props.resetGeneration}`"
        :terminal-id="id"
        :active="props.open && id === props.activeTerminalId"
        :bind-terminal="props.bindTerminal"
        @named="emit('named-terminal', id, $event)"
      />
    </div>
    <ConfirmDialog
      v-model="resetDialog"
      :title="t('work.library.projectFiles.resetEnvTitle')"
      :confirm-label="t('work.library.projectFiles.resetEnvConfirm')"
      danger
      @confirm="confirmReset"
    >
      {{ t('work.library.projectFiles.resetEnvText') }}
    </ConfirmDialog>
  </section>
</template>

<style scoped>
.project-terminal {
  display: flex;
  flex: none;
  flex-direction: column;
  min-height: 160px;
  background: var(--terminal-surface);
  border-top: 1px solid var(--line);
}

.project-terminal__sash {
  position: relative;
  flex: none;
  height: 5px;
  cursor: row-resize;
  touch-action: none;
  background: var(--surface);
}

.project-terminal__sash::after {
  content: '';
  position: absolute;
  top: 2px;
  left: 50%;
  width: 32px;
  height: 2px;
  margin-left: -16px;
  background: var(--faint);
  border-radius: var(--radius-pill);
  transition: background-color var(--dur-quick) var(--ease-standard);
}

.project-terminal__sash:hover::after,
.project-terminal__sash:focus-visible::after,
.project-terminal__sash--drag::after {
  background: var(--muted);
}

.project-terminal__sash:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: -2px;
}

.project-terminal__head {
  display: flex;
  flex: none;
  align-items: center;
  gap: 8px;
  height: 36px;
  padding: 0 8px;
  background: var(--canvas);
  border-bottom: 1px solid var(--line);
}

.project-terminal__tabs {
  display: flex;
  flex: 1 1 auto;
  align-items: center;
  gap: 4px;
  min-width: 0;
  overflow-x: auto;
  scrollbar-width: none;
}

.project-terminal__pill {
  display: inline-flex;
  flex: none;
  align-items: center;
  height: 26px;
  padding-right: 4px;
  color: var(--muted);
  border-radius: var(--radius-sm);
  transition:
    background-color var(--dur-quick) var(--ease-standard),
    color var(--dur-quick) var(--ease-standard);
}

.project-terminal__pill:hover {
  color: var(--text);
}

.project-terminal__pill--on,
.project-terminal__pill--on:hover {
  color: var(--ink);
  font-weight: 600;
  background: var(--fill-2);
}

.project-terminal__pill-main {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 100%;
  padding: 0 6px 0 8px;
  color: inherit;
  font: inherit;
  font-size: 13px;
  line-height: var(--lh-13);
  cursor: pointer;
  background: transparent;
  border: 0;
}

.project-terminal__icon {
  flex: none;
  color: var(--muted);
}

.project-terminal__name {
  max-width: 180px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.project-terminal__pill-close {
  display: grid;
  flex: none;
  place-items: center;
  width: 18px;
  height: 18px;
  padding: 0;
  color: var(--faint);
  cursor: pointer;
  background: transparent;
  border: 0;
  border-radius: var(--radius-sm);
}

.project-terminal__pill-close:hover {
  color: var(--ink);
  background: var(--line-2);
}

.project-terminal__end {
  display: flex;
  flex: none;
  align-items: center;
  gap: 4px;
}

.project-terminal__hint {
  margin-right: 4px;
  color: var(--muted);
  white-space: nowrap;
}

.project-terminal__error {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 4px 12px;
  color: var(--danger-ink);
  font-size: 13px;
  background: var(--danger-wash);
  border-bottom: 1px solid var(--line);
}

.project-terminal__body {
  position: relative;
  flex: 1 1 auto;
  min-height: 0;
}
</style>
