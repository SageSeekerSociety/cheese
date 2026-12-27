<script setup lang="ts">
/**
 * 设置区块底下那一条：有改动时从内容的下边缘展开，写着「有未保存的改动」，
 * 右边并排撤销与保存两颗；保存完（或还剩失败）时收起按钮，只留一行
 * `SaveStatus` 的回执，再淡出。docs/design-system.md §3.11。
 *
 * 它是从 `views/user/settings/Profile.vue` 的 footer 抽出来的：那一条的形状
 * （展开、`--canvas` 底、上边一道 `--line`）在设置页里重复，这里收成一个。
 *
 * 谁决定展开：`dirty`（本地改动）、`saving` / `saved` / `error`（`useSaveState`
 * 给的四态）。这四样的来源是 `useSaveState`，这一件只画。
 *
 * 文字都可由调用方给，默认是全局的「有未保存的改动」/「撤销」/「保存」；已经有
 * 自己说法的页面（如 Profile）把自己的传进来，不改它的文案。
 */
import BaseButton from './BaseButton.vue'
import SaveStatus from './SaveStatus.vue'

import FoldTransition from '@/components/motion/FoldTransition.vue'
import { t } from '@/i18n'

withDefaults(
  defineProps<{
    /** 本地草稿和已保存的值不同：展开、放出撤销与保存。 */
    dirty: boolean
    saving?: boolean
    saved?: boolean
    error?: string | null
    /** 表单不合法时禁掉保存那颗。 */
    disabled?: boolean
    note?: string
    revertLabel?: string
    saveLabel?: string
    savedText?: string
    failedText?: string
  }>(),
  {
    saving: false,
    saved: false,
    error: null,
    disabled: false,
    note: undefined,
    revertLabel: undefined,
    saveLabel: undefined,
    savedText: undefined,
    failedText: undefined,
  }
)

defineEmits<{ revert: []; save: [] }>()
</script>

<template>
  <div>
    <FoldTransition :open="dirty || saving || saved || !!error">
      <div class="save-bar__rail">
        <SaveStatus :saving="saving" :saved="saved" :error="error" :saved-text="savedText" :failed-text="failedText">
          <template #idle>
            <span v-if="dirty" key="unsaved" class="save-bar__note">{{ note ?? t('global.saveState.unsaved') }}</span>
          </template>
        </SaveStatus>
        <div class="save-bar__spacer" />
        <Transition name="m-fade">
          <div v-if="dirty" class="save-bar__actions">
            <BaseButton :disabled="saving" @click="$emit('revert')">
              {{ revertLabel ?? t('global.saveState.revert') }}
            </BaseButton>
            <BaseButton kind="primary" type="button" :disabled="disabled" :loading="saving" @click="$emit('save')">
              {{ saveLabel ?? t('global.save') }}
            </BaseButton>
          </div>
        </Transition>
      </div>
    </FoldTransition>
  </div>
</template>

<style scoped>
.save-bar__rail {
  display: flex;
  gap: 8px;
  align-items: center;
  padding: 16px 24px;
  background: var(--canvas);
  border-top: 1px solid var(--line);
}

.save-bar__actions {
  display: flex;
  gap: 8px;
}

.save-bar__note {
  display: inline-block;
  font-size: 13px;
  line-height: var(--lh-13);
  color: var(--muted);
}

.save-bar__spacer {
  flex-grow: 1;
  /* 按钮那么高：保存完按钮收走，只剩一行回执时这一条不跳矮。 */
  min-height: 36px;
}

/* 手机外壳（窄于 768 —— 共享 token，见 `styles/breakpoints.scss`、`settings-card.css`）。 */
@media (max-width: 767.98px) {
  .save-bar__rail {
    padding: 12px 16px;
  }
}
</style>
