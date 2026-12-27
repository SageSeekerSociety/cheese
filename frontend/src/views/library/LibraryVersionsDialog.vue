<script setup lang="ts">
/**
 * 资料库里一份文件的每一版：版本号、什么时候、谁换上的、多大；每一版都能下载。
 *
 * 「恢复为当前」把选中的旧版复制成新的一版，所以只要一次轻确认。请求在
 * `composables/useLibraryVersions.ts`，这里只摆、只报动作。
 */
import type { LibraryVersion } from '@/lib/libraryApi'

import { ref } from 'vue'

import BaseButton from '@/components/base/BaseButton.vue'
import BaseEmptyState from '@/components/base/BaseEmptyState.vue'
import BaseLoadError from '@/components/base/BaseLoadError.vue'
import ConfirmDialog from '@/components/base/ConfirmDialog.vue'
import AdaptiveDialog from '@/components/common/AdaptiveDialog.vue'
import { t } from '@/i18n'
import { relTime } from '@/lib/relTime'

defineProps<{
  /** 看哪一份；null 时对话框关着。 */
  path: string | null
  versions: LibraryVersion[]
  loading: boolean
  /** 没取到时为什么；取到了是 null。 */
  failed: string | null
  actionError: string
  /** 正在恢复的那一版的 id。 */
  restoring: string | null
  /** 能不能恢复：放进、替换、恢复只有人能做。 */
  canRestore: boolean
  fmtBytes: (n: number) => string
}>()
const emit = defineEmits<{
  close: []
  retry: []
  download: [version: LibraryVersion]
  restore: [version: LibraryVersion]
}>()

const confirming = ref<LibraryVersion | null>(null)

function restore() {
  const target = confirming.value
  confirming.value = null
  if (target) emit('restore', target)
}
</script>

<template>
  <AdaptiveDialog
    :model-value="!!path"
    :title="t('work.library.versionsTitle', { name: path ?? '' })"
    :cancel-label="t('work.library.versionsClose')"
    size="md"
    @update:model-value="(open: boolean) => !open && emit('close')"
  >
    <Transition name="m-reveal">
      <BaseLoadError v-if="failed" :title="t('work.library.versionsFailed')" :error="failed" @retry="emit('retry')" />
      <p v-else-if="loading" class="lv__loading t-meta">{{ t('work.library.versionsLoading') }}</p>
      <BaseEmptyState
        v-else-if="!versions.length"
        size="inline"
        align="center"
        :title="t('work.library.versionsEmpty')"
      />
      <ol v-else class="lv__list" :aria-label="t('work.library.versionsTitle', { name: path ?? '' })">
        <li v-for="v in versions" :key="v.id" class="lv__row">
          <div class="lv__main">
            <span class="lv__num">
              {{ t('work.library.versionNumber', { n: v.version }) }}
              <span v-if="v.current" class="lv__current">{{ t('work.library.versionCurrent') }}</span>
            </span>
            <span class="lv__meta t-meta">
              {{
                [
                  v.added_by ?? t('work.library.unknownSource'),
                  v.added_at ? relTime(v.added_at) : null,
                  fmtBytes(v.bytes),
                ]
                  .filter(Boolean)
                  .join(' · ')
              }}
            </span>
          </div>
          <BaseButton size="sm" @click="emit('download', v)">{{ t('work.library.download') }}</BaseButton>
          <BaseButton
            v-if="canRestore && !v.current"
            size="sm"
            kind="secondary"
            :loading="restoring === v.id"
            :disabled="restoring !== null"
            @click="confirming = v"
          >
            {{ t('work.library.restoreVersion') }}
          </BaseButton>
        </li>
      </ol>
    </Transition>
    <Transition name="m-fade">
      <p v-if="actionError" class="lv__error" role="alert">{{ actionError }}</p>
    </Transition>

    <!-- Restoring copies the old version as a new one; nothing is deleted, so one light confirm is enough. -->
    <ConfirmDialog
      :model-value="!!confirming"
      :title="t('work.library.restoreTitle', { n: confirming?.version ?? 0 })"
      :confirm-label="t('work.library.restoreVersion')"
      @update:model-value="confirming = null"
      @confirm="restore"
    >
      {{ t('work.library.restoreBody') }}
    </ConfirmDialog>
  </AdaptiveDialog>
</template>

<style scoped>
.lv__list {
  margin: 0;
  padding: 0;
  list-style: none;
}
.lv__row {
  display: flex;
  gap: 8px;
  align-items: center;
  padding: 10px 0;
  border-bottom: 1px solid var(--line);
}
.lv__row:last-child {
  border-bottom: 0;
}
.lv__main {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.lv__num {
  color: var(--ink);
  font-size: 14px;
  line-height: var(--lh-14);
}
.lv__current {
  margin-inline-start: 6px;
  color: var(--ok-ink);
  font-size: 12px;
}
.lv__meta,
.lv__loading {
  color: var(--muted);
}
.lv__error {
  margin: 8px 0 0;
  color: var(--danger-ink);
  font-size: 13px;
  line-height: var(--lh-13);
}
</style>
