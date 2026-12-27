<script setup lang="ts">
/**
 * 「本轮运行时间可能较长，完成后通知你」——问推送权限的那一条（#1084 第 5 步）。
 *
 * 什么时候问、问过没有、点了「开启通知」做什么，都在
 * `composables/usePushPermissionPrompt.ts` 那一层：组件不直接碰 `services/webPush`
 * （`.claude/rules/architecture.md` 的组件边界）。这里只管画那一条和两颗按钮。
 */
import { usePushPermissionPrompt } from '@/composables/usePushPermissionPrompt'

import BaseButton from '@/components/base/BaseButton.vue'
import FoldTransition from '@/components/motion/FoldTransition.vue'
import { t } from '@/i18n'

const props = defineProps<{
  /** 芝士此刻是不是在这个房间里运行（TopicView 按轮次生命周期给）。 */
  working: boolean
}>()

const { shown, busy, accept, decline } = usePushPermissionPrompt(() => props.working)
</script>

<template>
  <!-- It sits between the topic header and the panels: when it appears the whole room below gives way,
       so it folds out instead of pushing the page down in one step. The margin is inside the fold and
       grows with it. -->
  <div class="push-prompt">
    <FoldTransition :open="shown">
      <div class="push-ask">
        <span class="push-ask__text">{{ t('work.push.ask') }}</span>
        <div class="push-ask__actions">
          <BaseButton kind="primary" size="sm" :loading="busy" @click="accept">{{ t('work.push.enable') }}</BaseButton>
          <BaseButton kind="ghost" size="sm" :disabled="busy" @click="decline">{{ t('work.push.decline') }}</BaseButton>
        </div>
      </div>
    </FoldTransition>
  </div>
</template>

<style scoped>
.push-prompt {
  flex: 0 0 auto;
}
.push-ask {
  margin: 8px 12px 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 12px;
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  background: var(--surface);
}

.push-ask__text {
  color: var(--text);
  font-size: 13px;
}

.push-ask__actions {
  display: flex;
  align-items: center;
  gap: 4px;
}
</style>
