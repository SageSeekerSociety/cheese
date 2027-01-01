<script setup lang="ts">
// 项目文件的改动记录：整个项目的，或一份文件的。每次改动一行——来自哪件任务（平台采纳
// 合并的才有）、谁、什么时候；来自任务的那几行能进那件任务；单文件历史支持一键恢复。
//
// **只认 props**：取数在 `views/library/ProjectFilesView.vue`。
import type { ProjectChange } from '@/cx_types'

import { ref } from 'vue'

import BaseButton from '@/components/base/BaseButton.vue'
import BaseEmptyState from '@/components/base/BaseEmptyState.vue'
import BaseLoadError from '@/components/base/BaseLoadError.vue'
import ConfirmDialog from '@/components/base/ConfirmDialog.vue'
import AdaptiveDialog from '@/components/common/AdaptiveDialog.vue'
import { t } from '@/i18n'
import { relTime } from '@/lib/relTime'

const props = withDefaults(
  defineProps<{
    open: boolean
    title: string
    changes: ProjectChange[]
    loading: boolean
    /** 没取到时为什么；取到了是 null。 */
    failed: string | null
    /** 是否显示单文件版本的「恢复到此版本」入口。 */
    canRestore?: boolean
    /** 当前查看单文件历史时的文件名（用于确认弹窗标题）。 */
    fileName?: string
    /** 正在恢复的提交 SHA；没有为 null。 */
    restoringSha?: string | null
    /** 恢复失败的错误信息。 */
    restoreError?: string
  }>(),
  {
    canRestore: false,
    fileName: '',
    restoringSha: null,
    restoreError: '',
  }
)

const emit = defineEmits<{
  close: []
  retry: []
  'open-task': [taskId: string]
  restore: [sha: string]
}>()

const pendingSha = ref<string | null>(null)
function askRestore(sha: string) {
  pendingSha.value = sha
}
function confirmRestore() {
  const sha = pendingSha.value
  pendingSha.value = null
  if (sha) emit('restore', sha)
}
</script>

<template>
  <AdaptiveDialog
    :model-value="props.open"
    :title="props.title"
    :cancel-label="t('work.library.versionsClose')"
    size="md"
    @update:model-value="(open: boolean) => !open && emit('close')"
  >
    <p v-if="props.restoreError" class="changes__error t-meta" role="alert">{{ props.restoreError }}</p>
    <Transition name="m-reveal">
      <BaseLoadError
        v-if="props.failed"
        :title="t('work.library.projectFiles.historyFailed')"
        :error="props.failed"
        @retry="emit('retry')"
      />
      <p v-else-if="props.loading" class="changes__loading t-meta">
        {{ t('work.library.projectFiles.historyLoading') }}
      </p>
      <BaseEmptyState
        v-else-if="!props.changes.length"
        size="inline"
        align="center"
        :title="t('work.library.projectFiles.historyEmpty')"
      />
      <ol v-else class="changes__list" :aria-label="props.title">
        <li v-for="(change, index) in props.changes" :key="change.sha" class="changes__row">
          <div class="changes__main">
            <span class="changes__what t-body" data-user-content>{{
              change.task ? t('work.library.projectFiles.taskTitle', { title: change.task.title }) : change.subject
            }}</span>
            <span class="changes__meta t-meta c-muted">
              <span data-user-content>{{ change.author }}</span>
              <span>{{ relTime(change.at) }}</span>
            </span>
          </div>
          <div class="changes__actions">
            <BaseButton
              v-if="props.canRestore && index > 0"
              kind="ghost"
              size="sm"
              prepend-icon="mdi-history"
              :loading="props.restoringSha === change.sha"
              :disabled="!!props.restoringSha && props.restoringSha !== change.sha"
              @click="askRestore(change.sha)"
            >
              {{ t('work.library.projectFiles.restore') }}
            </BaseButton>
            <BaseButton v-if="change.task" size="sm" @click="emit('open-task', change.task.id)">
              {{ t('work.library.projectFiles.openTask') }}
            </BaseButton>
          </div>
        </li>
      </ol>
    </Transition>
    <ConfirmDialog
      :model-value="!!pendingSha"
      :title="t('work.library.projectFiles.restoreConfirmTitle', { name: props.fileName })"
      :confirm-label="t('work.library.projectFiles.restore')"
      @update:model-value="(open: boolean) => !open && (pendingSha = null)"
      @confirm="confirmRestore"
    >
      {{ t('work.library.projectFiles.restoreConfirmText') }}
    </ConfirmDialog>
  </AdaptiveDialog>
</template>

<style scoped>
.changes__error {
  margin: 0 0 8px;
  padding: 6px 10px;
  color: var(--danger-ink);
  background: var(--danger-wash);
  border-radius: var(--radius-sm);
}

.changes__list {
  margin: 0;
  padding: 0;
  list-style: none;
}

.changes__row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 0;
  border-bottom: 1px solid var(--line);
}

.changes__row:last-child {
  border-bottom: 0;
}

.changes__main {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.changes__actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: 6px;
}

.changes__what {
  overflow-wrap: anywhere;
  color: var(--ink);
}

.changes__meta {
  display: flex;
  gap: 12px;
}

.changes__loading {
  margin: 0;
  color: var(--muted);
}
</style>
