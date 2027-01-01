<script setup lang="ts">
// Project setting "Document edits": three modes, click-to-save.
// Presentational component only; fetching and saving live in
// `composables/useProjectDocEditPolicySettings.ts`.
import type { DocEditPolicyMode, DocEditPolicyState } from '@/api'

import { computed } from 'vue'

import { t } from '@/i18n'

const props = withDefaults(
  defineProps<{
    state: DocEditPolicyState | null
    error: string
    busy: boolean
    readonly?: boolean
    agentName: string
  }>(),
  {
    readonly: false,
  }
)

const emit = defineEmits<{ (e: 'choose', mode: DocEditPolicyMode): void }>()

const options = computed<{ value: DocEditPolicyMode; title: string; detail: string }[]>(() => [
  {
    value: 'suggest_human_edited',
    title: t('work.projectSettings.docEditPolicy.suggestHumanEditedTitle'),
    detail: t('work.projectSettings.docEditPolicy.suggestHumanEditedDetail', { agent: props.agentName }),
  },
  {
    value: 'always_suggest',
    title: t('work.projectSettings.docEditPolicy.alwaysSuggestTitle'),
    detail: t('work.projectSettings.docEditPolicy.alwaysSuggestDetail', { agent: props.agentName }),
  },
  {
    value: 'always_direct',
    title: t('work.projectSettings.docEditPolicy.alwaysDirectTitle', { agent: props.agentName }),
    detail: t('work.projectSettings.docEditPolicy.alwaysDirectDetail', { agent: props.agentName }),
  },
])
</script>

<template>
  <div>
    <p class="t-body c-muted mb-4">
      {{ t('work.projectSettings.docEditPolicy.intro', { agent: agentName }) }}
    </p>
    <v-alert v-if="error" type="error" variant="tonal" class="mb-3">{{ error }}</v-alert>
    <template v-if="state">
      <div
        class="doc-policy-options"
        role="radiogroup"
        :aria-label="t('work.projectSettings.docEditPolicy.label')"
        data-testid="doc-edit-policy-mode"
      >
        <button
          v-for="o in options"
          :key="o.value"
          type="button"
          role="radio"
          class="doc-policy-option"
          :class="{ 'doc-policy-option--on': state.mode === o.value }"
          :aria-checked="state.mode === o.value"
          :disabled="busy || readonly"
          @click="emit('choose', o.value)"
        >
          <span class="doc-policy-option__dot" aria-hidden="true" />
          <span class="doc-policy-option__text">
            <span class="doc-policy-option__title">{{ o.title }}</span>
            <span class="doc-policy-option__detail c-muted">{{ o.detail }}</span>
          </span>
        </button>
      </div>
      <p v-if="readonly" class="t-body c-muted mt-3">
        {{ t('work.projectSettings.docEditPolicy.readonlyHint') }}
      </p>
    </template>
  </div>
</template>

<style scoped>
.doc-policy-options {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-width: 620px;
}

.doc-policy-option {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  text-align: left;
  transition: border-color var(--dur-quick) var(--ease-standard);
}

.doc-policy-option:hover:not(:disabled) {
  border-color: var(--line-2);
}

.doc-policy-option:disabled {
  cursor: default;
}

.doc-policy-option--on {
  border-color: var(--accent);
}

.doc-policy-option__dot {
  flex: none;
  width: 14px;
  height: 14px;
  margin-top: 4px;
  border: 2px solid var(--line-2);
  border-radius: var(--radius-pill);
  transition:
    border-color var(--dur-quick) var(--ease-standard),
    border-width var(--dur-quick) var(--ease-standard);
}

.doc-policy-option--on .doc-policy-option__dot {
  border: 4px solid var(--accent);
}

.doc-policy-option__text {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.doc-policy-option__title {
  color: var(--ink);
  font-size: 14px;
  font-weight: 500;
  line-height: var(--lh-14);
}

.doc-policy-option__detail {
  font-size: 13px;
  line-height: var(--lh-13);
}
</style>
