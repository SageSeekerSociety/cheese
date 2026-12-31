<script setup lang="ts">
/**
 * 「芝士」（`/users/settings/assistant`）。取数、保存在这里，画法在同目录的
 * `AssistantView.vue`。勾选、添加、删除一条、改一条记忆都是改一下存一下；
 * 一次自动整理可以整个撤销。
 */
import type {
  AssistantActivityItem,
  AssistantMemory,
  AssistantMemoryTidy,
  AssistantRoutine,
  AssistantRoutineForm,
  AssistantRules,
} from '@/api'

import { onMounted, ref } from 'vue'

import { useSaveState } from '@/composables/useSaveState'

import AssistantView from './AssistantView.vue'

import {
  clearAssistantMemory,
  createAssistantRoutine,
  deleteAssistantMemoryItem,
  getAssistantActivity,
  getAssistantMemory,
  getAssistantMemoryTidies,
  getAssistantRoutines,
  getAssistantRules,
  saveAssistantMemoryItem,
  saveAssistantRules,
  setAssistantMemoryEnabled,
  setAssistantRoutine,
  undoAssistantMemoryTidy,
  updateAssistantRoutine,
} from '@/api'
import { axiosErrorMessage } from '@/api/axiosHttp'
import { t } from '@/i18n'
import { openAgentConversation } from '@/stores/agent'

const rules = ref<AssistantRules | null>(null)
const memory = ref<AssistantMemory | null>(null)
const tidies = ref<AssistantMemoryTidy[]>([])
const tidyError = ref('')
const routines = ref<AssistantRoutine[]>([])
const recent = ref<AssistantActivityItem[]>([])
const loading = ref(true)
const failed = ref(false)

const { saving, saved, error, run } = useSaveState({
  feedback: 'inline',
  messages: { failed: t('account.assistant.saveFailed') },
  describeError: () => t('account.assistant.saveFailed'),
})

async function load() {
  loading.value = true
  failed.value = false
  try {
    const [got, done, mine, kept, tidied] = await Promise.all([
      getAssistantRules(),
      getAssistantActivity(),
      getAssistantRoutines(),
      getAssistantMemory(),
      getAssistantMemoryTidies(),
    ])
    rules.value = got
    memory.value = kept
    tidies.value = tidied.items
    recent.value = done.items
    routines.value = mine.routines
  } catch {
    failed.value = true
  } finally {
    loading.value = false
  }
}

onMounted(load)

type Lists = Pick<AssistantRules, 'ask' | 'askItems' | 'allowItems'>

async function save(next: Lists) {
  const previous = rules.value
  if (!previous) return
  rules.value = { ...previous, ...next }
  await run(async () => {
    try {
      rules.value = await saveAssistantRules(next)
    } catch (e) {
      rules.value = previous
      throw e
    }
  })
}

function lists(): Lists | null {
  const current = rules.value
  return current ? { ask: current.ask, askItems: current.askItems, allowItems: current.allowItems } : null
}

function toggle(code: string) {
  const now = lists()
  if (!now) return
  const ask = now.ask.includes(code) ? now.ask.filter((c) => c !== code) : [...now.ask, code]
  void save({ ...now, ask })
}

function addItem(list: 'ask' | 'allow', text: string) {
  const now = lists()
  if (!now) return
  if (list === 'ask') void save({ ...now, askItems: [...now.askItems, text] })
  else void save({ ...now, allowItems: [...now.allowItems, text] })
}

function removeItem(list: 'ask' | 'allow', index: number) {
  const now = lists()
  if (!now) return
  if (list === 'ask') void save({ ...now, askItems: now.askItems.filter((_, i) => i !== index) })
  else void save({ ...now, allowItems: now.allowItems.filter((_, i) => i !== index) })
}

async function remembered(call: () => Promise<AssistantMemory>) {
  await run(async () => {
    memory.value = await call()
  })
}

/** 整个撤销一次自动整理：记忆跟着重读。撤不了（整理之后又改过）时说后端给的原因。 */
async function undoTidy(id: string) {
  tidyError.value = ''
  await run(async () => {
    try {
      tidies.value = (await undoAssistantMemoryTidy(id)).items
    } catch (e) {
      tidyError.value = e instanceof Error ? e.message : String(e)
      throw e
    }
    memory.value = await getAssistantMemory()
  })
}

/** 全部清除连整理记录一起删掉：列表跟着清空。 */
async function clearMemory() {
  await run(async () => {
    memory.value = await clearAssistantMemory()
    tidies.value = (await getAssistantMemoryTidies()).items
  })
}

/** 改一条记忆：回来的那句是失败原因，空串是成功；改的那一格据此收起或留着。 */
async function editMemory(name: string, description: string, text: string): Promise<string> {
  let said = ''
  await run(async () => {
    try {
      memory.value = await saveAssistantMemoryItem(name, description, text)
    } catch (e) {
      said = axiosErrorMessage(e, t('account.assistant.saveFailed'))
      throw e
    }
  })
  return said
}

async function routine(id: string, action: 'pause' | 'resume' | 'delete' | 'run-now') {
  await run(async () => {
    const now = await setAssistantRoutine(id, action)
    routines.value = now.routines
  })
}

/** The form: one rule saved, or one changed. The backend fills whatever was
 *  left blank in it before the rule runs. */
async function saveRoutine(id: string | null, body: AssistantRoutineForm): Promise<string> {
  let said = ''
  await run(async () => {
    try {
      const now = id ? await updateAssistantRoutine(id, body) : await createAssistantRoutine(body)
      routines.value = now.routines
    } catch (e) {
      said = axiosErrorMessage(e, t('account.assistant.saveFailed'))
      throw e
    }
  })
  return said
}
</script>

<template>
  <AssistantView
    :rules="rules"
    :memory="memory"
    :tidies="tidies"
    :tidy-error="tidyError"
    :routines="routines"
    :recent="recent"
    :loading="loading"
    :failed="failed"
    :saving="saving"
    :saved="saved"
    :error="error"
    :save-routine="saveRoutine"
    :memory-edit="editMemory"
    @retry="load"
    @toggle="toggle"
    @add-item="addItem"
    @remove-item="removeItem"
    @routine="routine"
    @memory-enabled="(on: boolean) => remembered(() => setAssistantMemoryEnabled(on))"
    @memory-delete="(name: string) => remembered(() => deleteAssistantMemoryItem(name))"
    @memory-clear="clearMemory"
    @tidy-undo="undoTidy"
    @open-conversation="openAgentConversation"
  />
</template>
