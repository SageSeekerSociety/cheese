<script setup lang="ts">
// 要在终端里运行的一段命令，右边一颗按钮把它原样复制走。
import BaseButton from '@/components/base/BaseButton.vue'
import { t } from '@/i18n'
import { copyText } from '@/lib/copy'

defineProps<{ command: string }>()
</script>

<template>
  <div class="command-block">
    <pre>{{ command }}</pre>
    <BaseButton
      kind="ghost"
      size="sm"
      icon="mdi-content-copy"
      :aria-label="t('teams.compute.sandbox.copy')"
      :title="t('teams.compute.sandbox.copy')"
      @click="copyText(command, t('navigation.copy.done'))"
    />
  </div>
</template>

<style scoped>
.command-block {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  padding: 8px 8px 8px 12px;
  background: var(--fill);
  border-radius: var(--radius-md);
}

.command-block pre {
  flex: 1;
  min-width: 0;
  padding: 4px 0;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
  font-size: 13px;
  line-height: var(--lh-13);
  color: var(--text);
}
</style>
