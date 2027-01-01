<script setup lang="ts">
// One per-person PTY shell tab inside the project's shared environment drawer.
// Pure view component: receives its terminal binder via prop from `ProjectFiles.vue`
// so the view tree stays standalone (grade A).
import type { ComputedRef, Ref } from 'vue'
import type { TaskEnvironmentState } from '@/composables/useTaskEnvironment'
import type { TaskTerminalHooks, TaskTerminalReason, TaskTerminalState } from '@/composables/useTaskTerminal'

import { computed, onMounted, ref } from 'vue'

import BaseButton from '@/components/base/BaseButton.vue'
import TaskEnvironmentNote from '@/components/common/TaskEnvironmentNote.vue'
import PanelTerminal from '@/components/panels/PanelTerminal.vue'
import { t } from '@/i18n'

export interface ProjectTerminalBinding {
  state: Ref<TaskTerminalState>
  reason: Ref<TaskTerminalReason | null>
  connectingSince: Ref<number | null>
  environment: {
    state: ComputedRef<TaskEnvironmentState>
    since: ComputedRef<number | null>
    detail: ComputedRef<string>
  }
  start: () => Promise<void>
  retry: () => void
  type: (text: string) => void
  resize: () => void
}

export type ProjectTerminalBinder = (terminalId: () => string, hooks: TaskTerminalHooks) => ProjectTerminalBinding

const props = defineProps<{
  terminalId: string
  active: boolean
  bindTerminal: ProjectTerminalBinder
}>()
const emit = defineEmits<{ named: [name: { number?: number; program: string | null }] }>()

const screen = ref<InstanceType<typeof PanelTerminal> | null>(null)

const { state, reason, connectingSince, environment, start, retry, type, resize } = props.bindTerminal(
  () => props.terminalId,
  {
    output: (bytes, done) => (screen.value ? screen.value.write(bytes, done) : done()),
    reset: () => screen.value?.reset(),
    size: () => screen.value?.size() ?? { cols: 80, rows: 24 },
    named: (name) => emit('named', name),
  }
)

const REFUSALS = {
  not_owner: 'work.room.terminal.notOwner',
  unsupported: 'work.room.terminal.unsupported',
  outdated: 'work.room.terminal.outdated',
  limit: 'work.room.terminal.limit',
} as const satisfies Record<TaskTerminalReason, string>

const cover = computed(() => {
  if (state.value === 'preparing') {
    const env = environment.state.value
    if (env === 'failed' || env === 'unanswered') {
      return { note: env, since: null, message: '', detail: environment.detail.value }
    }
    return { note: 'preparing' as const, since: environment.since.value, message: '', detail: '' }
  }
  if (state.value === 'connecting') {
    return { note: 'preparing' as const, since: connectingSince.value, message: '', detail: '' }
  }
  if (state.value === 'failed') {
    return { note: 'failed' as const, since: null, message: t('work.room.terminal.cannotConnect'), detail: '' }
  }
  return null
})
const placeholder = computed(() => (state.value === 'refused' && reason.value ? t(REFUSALS[reason.value]) : null))
const note = computed(() => (state.value === 'ended' ? t('work.room.terminal.ended') : null))

onMounted(() => void start())
</script>

<template>
  <PanelTerminal
    ref="screen"
    :placeholder="placeholder"
    :covered="!!cover || state === 'cold'"
    :note="note"
    :active="active"
    @type="type"
    @resize="resize()"
  >
    <template #cover>
      <TaskEnvironmentNote
        v-if="cover"
        centered
        :state="cover.note"
        :since="cover.since"
        :message="cover.message"
        :detail="cover.detail"
        @retry="retry()"
      />
      <div v-else-if="state === 'cold'" class="term-cold">
        <span>{{ t('work.room.terminal.empty') }}</span>
        <BaseButton kind="secondary" size="sm" @click="start()">{{ t('work.room.terminal.start') }}</BaseButton>
      </div>
    </template>
  </PanelTerminal>
</template>

<style scoped>
.term-cold {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  line-height: var(--lh-13);
  color: var(--muted);
}
</style>
