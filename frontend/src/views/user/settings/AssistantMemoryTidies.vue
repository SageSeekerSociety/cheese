<script setup lang="ts">
/**
 * 「芝士」设置页记忆一节下方的「自动整理」：最近的每一次整理新记、改写、删除了哪几条，
 * 每一次可以整个撤销；撤不了时显示原因。只吃 props、只发事件。
 */
import type { AssistantMemoryTidy } from '@/api'

import { useI18n } from 'vue-i18n'

import BaseButton from '@/components/base/BaseButton.vue'
import { relTime } from '@/lib/relTime'

defineProps<{
  /** 最近的自动整理，新的在前。 */
  tidies: AssistantMemoryTidy[]
  /** 上一次整个撤销没成的原因；成了是空串。 */
  error: string
  saving: boolean
}>()

const emit = defineEmits<{ undo: [id: string] }>()

const { t } = useI18n()
</script>

<template>
  <div v-if="tidies.length" class="tidies">
    <h3 class="tidies__title">{{ t('account.assistant.memory.tidies.title') }}</h3>
    <ul class="tidies__list">
      <li v-for="tidy in tidies" :key="tidy.id" class="tidies__row">
        <div class="tidies__body">
          <p class="tidies__summary">
            {{
              t('account.assistant.memory.tidies.summary', {
                created: tidy.created.length,
                updated: tidy.updated.length,
                deleted: tidy.deleted.length,
              })
            }}
          </p>
          <p class="tidies__meta">
            <time :datetime="tidy.at">{{ relTime(tidy.at) }}</time>
            <span>{{ [...tidy.created, ...tidy.updated, ...tidy.deleted].join(', ') }}</span>
          </p>
        </div>
        <span v-if="tidy.undone" class="tidies__meta">{{ t('account.assistant.memory.tidies.undone') }}</span>
        <BaseButton v-else kind="ghost" size="sm" :disabled="saving" @click="emit('undo', tidy.id)">
          {{ t('account.assistant.memory.tidies.undo') }}
        </BaseButton>
      </li>
    </ul>
    <p v-if="error" class="tidies__error" role="alert">{{ error }}</p>
  </div>
</template>

<style scoped>
.tidies {
  border-top: 1px solid var(--line);
}

.tidies__title {
  padding: 12px 24px 0;
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  line-height: var(--lh-13);
  color: var(--muted);
}

.tidies__list {
  padding: 0;
  margin: 0;
  list-style: none;
}

.tidies__row {
  display: flex;
  gap: 12px;
  align-items: flex-start;
  justify-content: space-between;
  padding: 12px 24px;
}

.tidies__row + .tidies__row {
  border-top: 1px solid var(--line);
}

.tidies__body {
  min-width: 0;
}

.tidies__summary {
  margin: 0;
  font-size: 14px;
  line-height: var(--lh-14);
  color: var(--ink);
}

.tidies__meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 16px;
  margin: 4px 0 0;
  font-size: 13px;
  line-height: var(--lh-13);
  color: var(--muted);
  overflow-wrap: anywhere;
}

.tidies__error {
  padding: 0 24px 12px;
  margin: 0;
  font-size: 13px;
  line-height: var(--lh-13);
  color: var(--danger-ink);
}
</style>
