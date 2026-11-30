<script setup lang="ts">
// 私密频道顶上那一条：频道里的队友用某位成员电脑上的 Claude 订阅运行，这里说的话会保存在
// 那台电脑上。插在话题头下面，和问推送权限那一条（`PushPermissionPrompt`）同一个位置、
// 同一副外框。一位队友一句；× 关掉的是此刻列出的这几句。
import BaseButton from '../base/BaseButton.vue'

import { t } from '@/i18n'

defineProps<{
  /** 每位这样的队友一句，已经写成完整的话。 */
  notes: { handle: string; text: string }[]
}>()

const emit = defineEmits<{ (e: 'dismiss'): void }>()
</script>

<template>
  <div v-if="notes.length" class="sub-notice" role="status">
    <v-icon class="sub-notice__icon" size="16" icon="mdi-laptop" aria-hidden="true" />
    <div class="sub-notice__text">
      <p v-for="note in notes" :key="note.handle">{{ note.text }}</p>
    </div>
    <BaseButton
      icon="mdi-close"
      size="sm"
      :title="t('work.channel.subscriptionNotice.dismiss')"
      :aria-label="t('work.channel.subscriptionNotice.dismiss')"
      @click="emit('dismiss')"
    />
  </div>
</template>

<style scoped>
.sub-notice {
  display: flex;
  flex: 0 0 auto;
  align-items: flex-start;
  gap: 8px;
  margin: 8px 12px 0;
  padding: 6px 4px 6px 12px;
  border-radius: var(--radius-md);
  background: var(--warn-wash);
  color: var(--warn-ink);
}
.sub-notice__icon {
  flex: none;
  margin-top: 6px;
  color: var(--warn);
}
.sub-notice__text {
  flex: 1 1 auto;
  min-width: 0;
  padding: 4px 0;
  font-size: 13px;
  line-height: var(--lh-13);
}
.sub-notice__text p + p {
  margin-top: 4px;
}
</style>
