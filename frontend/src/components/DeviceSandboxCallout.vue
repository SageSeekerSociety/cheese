<script setup lang="ts">
// Why a machine cannot give a session a sandbox, and the command that fixes it:
// shown on the approval page and under the machine on the devices page. The
// container asks the machine again on `recheck` and passes `checking` while it waits.
import type { DeviceSandbox } from '@/types/deviceSandbox'

import { computed, ref } from 'vue'

import BaseButton from '@/components/base/BaseButton.vue'
import { t } from '@/i18n'
import { renderNoticeMessage } from '@/lib/noticeText'

const props = defineProps<{
  sandbox: DeviceSandbox
  /** The heading line; the devices page leaves it out, its status line already says it. */
  title?: boolean
  checking?: boolean
}>()
defineEmits<{ recheck: [] }>()

const reason = computed(() => renderNoticeMessage(props.sandbox.reason, ''))
// Each word with the space after it, the last one bare: joined, they are the command exactly.
const words = computed(() =>
  (props.sandbox.command ?? '').split(' ').map((word, i, all) => (i < all.length - 1 ? `${word} ` : word))
)
const copied = ref(false)

async function copy() {
  if (!props.sandbox.command) return
  try {
    await navigator.clipboard.writeText(props.sandbox.command)
    copied.value = true
    window.setTimeout(() => (copied.value = false), 1200)
  } catch {
    // clipboard blocked: the command is on screen to select by hand
  }
}
</script>

<template>
  <div class="sandbox-callout">
    <v-icon class="sandbox-callout__icon" icon="mdi-alert" size="18" aria-hidden="true" />
    <div class="sandbox-callout__body">
      <div v-if="title" class="sandbox-callout__title">{{ t('teams.compute.sandbox.title') }}</div>
      <div class="sandbox-callout__text">{{ t('teams.compute.sandbox.consequence') }}</div>
      <div v-if="reason" class="sandbox-callout__reason">{{ reason }}</div>
      <!-- One inline-block per word, its own space inside it: a narrow box wraps between words, never
           inside a flag, and the command's text (read aloud, selected, copied) keeps every space. -->
      <div v-if="sandbox.command" class="sandbox-callout__command">
        <span v-for="(word, index) in words" :key="index" class="sandbox-callout__word">{{ word }}</span>
      </div>
    </div>
    <div v-if="sandbox.command" class="sandbox-callout__actions">
      <BaseButton kind="secondary" size="sm" prepend-icon="mdi-content-copy" @click="copy">{{
        copied ? t('teams.compute.sandbox.copied') : t('teams.compute.sandbox.copy')
      }}</BaseButton>
      <BaseButton
        kind="secondary"
        size="sm"
        :class="{ 'sandbox-callout__checking': checking }"
        :aria-disabled="checking"
        @click="checking || $emit('recheck')"
      >
        <v-progress-circular v-if="checking" class="sandbox-callout__spin" indeterminate size="12" width="2" />
        {{ checking ? t('teams.compute.sandbox.checking') : t('teams.compute.sandbox.recheck') }}
      </BaseButton>
    </div>
  </div>
</template>

<style scoped>
.sandbox-callout {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  column-gap: 10px;
  padding: 12px 14px;
  background: var(--warn-wash);
  border-radius: var(--radius-md);
}

.sandbox-callout__icon {
  margin-top: 1px;
  color: var(--warn);
}

.sandbox-callout__title {
  font-size: 14px;
  font-weight: 600;
  line-height: var(--lh-14);
  color: var(--warn-ink);
}

.sandbox-callout__text,
.sandbox-callout__reason {
  text-wrap: pretty;
}

.sandbox-callout__text {
  font-size: 13px;
  line-height: var(--lh-13);
  color: var(--text);
}

.sandbox-callout__title + .sandbox-callout__text {
  margin-top: 2px;
}

.sandbox-callout__reason {
  margin-top: 10px;
  font-size: 13px;
  line-height: var(--lh-13);
  color: var(--muted);
}

.sandbox-callout__command {
  margin-top: 4px;
  padding: 8px 10px;
  overflow-wrap: break-word;
  font-family: var(--font-mono);
  font-size: 13px;
  line-height: var(--lh-13);
  color: var(--ink);
  background: var(--surface);
  border: 1px solid var(--line-2);
  border-radius: var(--radius-sm);
}

.sandbox-callout__actions {
  display: flex;
  grid-column: 1 / -1;
  gap: 8px;
  justify-content: flex-end;
  margin-top: 12px;
}

.sandbox-callout__actions :deep(.v-btn) {
  background: var(--surface);
}

.sandbox-callout__word {
  display: inline-block;
  max-width: 100%;
  white-space: pre;
}

.sandbox-callout__checking {
  color: var(--muted);
  pointer-events: none;
}

.sandbox-callout__spin {
  margin-right: 6px;
}

@media (max-width: 767.98px) {
  .sandbox-callout__actions > * {
    flex: 1;
  }
}
</style>
