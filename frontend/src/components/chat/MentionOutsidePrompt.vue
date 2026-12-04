<script setup lang="ts">
// 我刚发的那条 @ 了不在这个频道里的人：贴在输入框上方问一句要不要加进来，只有我看得见
// （Slack 的 "X isn't in this channel"）。文档里也一样：我在一份私密频道的文档里 @ 了
// 频道外的人，他打不开这份文档，就在文档上方问这一句。私密频道里他们看不到这条消息，所以要说出来；
// 公开频道里他们照样收到通知、读得到，只是没加入。我加不了人时不给那颗按钮，说清楚为什么。
import BaseButton from '../base/BaseButton.vue'

import { t } from '@/i18n'

defineProps<{
  /** 不在频道里的那几位，已经连成一串名字。 */
  names: string
  /** 一共几位：问句里说「TA」还是「他们」。 */
  count: number
  /** 私密频道：不在里面的人看不到这条消息。 */
  membersOnly: boolean
  /** 我能不能把他们加进来。 */
  mayAdd: boolean
  adding: boolean
  /** 说的是一份文档里的 @，不是一条消息：私密频道外的人打不开的是那份文档。 */
  inDocument?: boolean
  /** 贴在输入框顶上，当输入框的那一种提示条（RoomComposer 的 `strip` 插槽）：不再自己画框。 */
  docked?: boolean
}>()

const emit = defineEmits<{
  (e: 'add'): void
  (e: 'dismiss'): void
}>()
</script>

<template>
  <div class="mention-outside" :class="{ 'mention-outside--docked': docked }" role="status">
    <div class="mention-outside__text t-body">
      <!-- 能加人时问一句（按钮就是回答）；加不了时只陈述，再说为什么。 -->
      <span v-if="mayAdd">{{
        membersOnly && inDocument
          ? t('work.room.mentionOutside.askPrivateDoc', { names }, count)
          : membersOnly
            ? t('work.room.mentionOutside.askPrivate', { names }, count)
            : t('work.room.mentionOutside.askPublic', { names }, count)
      }}</span>
      <span v-else>{{
        membersOnly && inDocument
          ? t('work.room.mentionOutside.notInPrivateDoc', { names })
          : membersOnly
            ? t('work.room.mentionOutside.notInPrivate', { names })
            : t('work.room.mentionOutside.notInPublic', { names })
      }}</span>
      <!-- may_add 由后端按频道的加人规则判（may_bring_in）：不是频道管理者，角色也不能拉人进频道。 -->
      <span v-if="!mayAdd" class="mention-outside__why">{{ t('work.room.mentionOutside.noPermission') }}</span>
    </div>
    <div class="mention-outside__actions">
      <template v-if="mayAdd">
        <BaseButton kind="ghost" size="sm" :disabled="adding" @click="emit('dismiss')">{{
          t('work.room.mentionOutside.dismiss')
        }}</BaseButton>
        <BaseButton kind="secondary" size="sm" :loading="adding" @click="emit('add')">{{
          t('work.room.mentionOutside.add')
        }}</BaseButton>
      </template>
      <BaseButton v-else kind="ghost" size="sm" @click="emit('dismiss')">{{
        t('work.room.mentionOutside.close')
      }}</BaseButton>
    </div>
  </div>
</template>

<style scoped>
.mention-outside {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin: 0 16px 8px;
  padding: 8px 12px;
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  background: var(--fill);
}
.mention-outside--docked {
  margin: 0;
  padding: 4px 4px 4px 12px;
  border: none;
  border-radius: 0;
  background: none;
  font-size: 13px;
}
.mention-outside--docked .mention-outside__text {
  font-size: 13px;
  line-height: var(--lh-13);
}
.mention-outside__text {
  display: flex;
  flex-direction: column;
  min-width: 0;
  color: var(--text);
}
.mention-outside__why {
  color: var(--muted);
}
.mention-outside__actions {
  display: flex;
  gap: 4px;
  margin-left: auto;
}
</style>
