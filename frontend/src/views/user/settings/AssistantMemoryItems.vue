<script setup lang="ts">
/**
 * 「芝士」设置页记忆一节的条目：每条一句描述和正文，就地改描述和正文、删除。
 * 保存在 `Assistant.vue`；改的那一格等它回来，成了才收起。
 */
import type { AssistantMemoryItem } from '@/api'

import { ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { pinLeaving } from '@/utils/motion'

import { useUnsavedChanges } from '@/composables/useUnsavedChanges'

import BaseButton from '@/components/base/BaseButton.vue'
import ConfirmDialog from '@/components/base/ConfirmDialog.vue'

const props = defineProps<{
  items: AssistantMemoryItem[]
  saving: boolean
  /** 存下改动：回来的那句是失败原因，空串是成功。 */
  edit: (name: string, description: string, text: string) => Promise<string>
}>()

const emit = defineEmits<{
  delete: [name: string]
}>()

const { t } = useI18n()

/** 正在改的那条记忆，和改到一半的两格。 */
const editing = ref<{ name: string; description: string; text: string } | null>(null)

/** 没存上时的原因，写在改的那一格里。 */
const failure = ref('')

function start(item: AssistantMemoryItem) {
  failure.value = ''
  editing.value = { name: item.name, description: item.description, text: item.text }
}

useUnsavedChanges(() => {
  const now = editing.value
  const kept = props.items.find((item) => item.name === now?.name)
  return !!now && !!kept && (now.description !== kept.description || now.text !== kept.text)
})

/** 要删的那一条：删了找不回来，先确认。 */
const deleting = ref<AssistantMemoryItem | null>(null)
function confirmDelete() {
  if (deleting.value) emit('delete', deleting.value.name)
  deleting.value = null
}

async function save() {
  const now = editing.value
  if (!now || props.saving || !now.description.trim() || !now.text.trim()) return
  failure.value = await props.edit(now.name, now.description.trim(), now.text.trim())
  if (!failure.value && editing.value === now) editing.value = null
}
</script>

<template>
  <p v-if="!items.length" class="mem__none">{{ t('account.assistant.memory.empty') }}</p>
  <TransitionGroup v-else tag="ul" name="m-list" class="mem__list" @before-leave="pinLeaving">
    <li v-for="item in items" :key="item.name" class="mem__row">
      <form v-if="editing?.name === item.name" class="mem__edit" @submit.prevent="save">
        <input
          :id="`ast-memory-${item.name}-description`"
          v-model="editing.description"
          class="mem__text"
          maxlength="150"
          autocomplete="off"
          :aria-label="t('account.assistant.memory.description')"
        />
        <textarea
          :id="`ast-memory-${item.name}-text`"
          v-model="editing.text"
          class="mem__text mem__textarea"
          rows="3"
          maxlength="1000"
          autocomplete="off"
          :aria-label="t('account.assistant.memory.text')"
        />
        <p v-if="failure" role="alert" class="mem__said c-danger">{{ failure }}</p>
        <div class="mem__actions">
          <BaseButton kind="ghost" size="sm" @click="editing = null">
            {{ t('account.assistant.routines.cancel') }}
          </BaseButton>
          <BaseButton
            kind="secondary"
            size="sm"
            type="submit"
            :loading="saving"
            :disabled="saving || !editing.description.trim() || !editing.text.trim()"
          >
            {{ t('account.assistant.memory.save') }}
          </BaseButton>
        </div>
      </form>
      <template v-else>
        <div class="mem__body">
          <p class="mem__summary">{{ item.description }}</p>
          <p class="mem__said">{{ item.text }}</p>
        </div>
        <div class="mem__actions">
          <BaseButton kind="ghost" size="sm" :disabled="saving" @click="start(item)">
            {{ t('account.assistant.memory.edit') }}
          </BaseButton>
          <BaseButton kind="ghost" size="sm" :disabled="saving" @click="deleting = item">
            {{ t('account.assistant.items.remove') }}
          </BaseButton>
        </div>
      </template>
    </li>
  </TransitionGroup>
  <ConfirmDialog
    :model-value="deleting !== null"
    :title="t('account.assistant.memory.deleteTitle', { title: deleting?.description ?? '' })"
    :confirm-label="t('account.assistant.items.remove')"
    :cancel-label="t('account.assistant.routines.cancel')"
    danger
    @update:model-value="(open: boolean) => !open && (deleting = null)"
    @confirm="confirmDelete"
    @cancel="deleting = null"
  >
    {{ t('account.assistant.memory.deleteBody') }}
  </ConfirmDialog>
</template>

<style scoped>
.mem__none {
  padding: 0 24px 20px;
  margin: 0;
  font-size: 14px;
  line-height: var(--lh-14);
  color: var(--muted);
}

.mem__list {
  padding: 0;
  margin: 0;
  list-style: none;
}

.mem__row {
  display: flex;
  gap: 12px;
  align-items: flex-start;
  justify-content: space-between;
  padding: 12px 24px;
  border-top: 1px solid var(--line);
}

.mem__body {
  min-width: 0;
}

.mem__summary {
  margin: 0;
  font-size: 14px;
  line-height: var(--lh-14);
  color: var(--ink);
  white-space: pre-line;
  overflow-wrap: anywhere;
}

.mem__said {
  margin: 4px 0 0;
  font-size: 13px;
  line-height: var(--lh-13);
  color: var(--muted);
  white-space: pre-line;
  overflow-wrap: anywhere;
}

.mem__edit {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 8px;
}

.mem__text {
  box-sizing: border-box;
  flex: 1;
  min-width: 0;
  padding: 6px 10px;
  font: inherit;
  font-size: 14px;
  color: var(--ink);
  background: var(--surface);
  border: 1px solid var(--line-2);
  border-radius: var(--radius-sm);
}

.mem__text:focus {
  outline: none;
  border-color: var(--accent);
}

.mem__textarea {
  resize: vertical;
}

.mem__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  justify-content: flex-end;
}

/* The card's own padding narrows on a phone (`settings-card.css`): these rows follow it. */
@media (max-width: 767.98px) {
  .mem__none,
  .mem__row {
    padding-inline: 16px;
  }

  .mem__row {
    flex-direction: column;
  }

  .mem__actions {
    justify-content: flex-start;
  }
}
</style>
