<script setup lang="ts">
// 资料库 › 项目文件的画面：页头写「资料库 / 项目文件」，旁边一行是最近一次改动，右侧是
// 「改动记录」与默认收起的「终端」开关。桌面上直接实时编辑正式版文件（`ProjectFilesEditor`），
// 手机上目录树和内容各占一页（`ProjectFilesBrowser`）。
//
// **只认 props**：取数、自动保存、地址、跳转都在同目录的 `ProjectFiles.vue`。
import type { FileArrangement } from '@/api'
import type { OpenProjectFile } from '@/components/library/ProjectFilesEditor.vue'
import type { ProjectTerminalBinder } from '@/components/library/ProjectTerminalHost.vue'
import type { TerminalName } from '@/composables/useTaskTerminals'
import type { ProjectChange, WorkspaceFile } from '@/cx_types'
import type { MergeConflict } from '@/types/reviewComment'

import BaseButton from '@/components/base/BaseButton.vue'
import BaseLoadError from '@/components/base/BaseLoadError.vue'
import AppPage from '@/components/common/AppPage.vue'
import ProjectChangesDialog from '@/components/library/ProjectChangesDialog.vue'
import ProjectFilesBrowser from '@/components/library/ProjectFilesBrowser.vue'
import ProjectFilesEditor from '@/components/library/ProjectFilesEditor.vue'
import { t } from '@/i18n'
import { relTime } from '@/lib/relTime'

const props = defineProps<{
  projectId: string
  files: WorkspaceFile[]
  dirs: string[]
  loading: boolean
  loadError: string
  /** 项目最近一次改动；项目还没有提交、或读不到时是 null。 */
  latest: ProjectChange | null
  query: string
  collapsedDirs: Set<string>
  viewing: WorkspaceFile | null
  openFile: OpenProjectFile | null
  fileLoading: boolean
  fileError: string
  canEdit: boolean
  dirty: boolean
  saving: boolean
  saveError: string
  arrangeError: string
  ignoredNotice: boolean
  conflict: boolean
  merge: MergeConflict | null
  touched: Set<string>
  change: ProjectChange | null
  read: ((asPdf: boolean) => Promise<ArrayBuffer>) | null
  arrange: (change: FileArrangement) => Promise<boolean>
  wide: boolean
  terminalOpen: boolean
  terminalIds: string[]
  terminalNames: Record<string, TerminalName>
  activeTerminalId: string | null
  terminalResetting: boolean
  terminalResetGeneration: number
  terminalResetError: string
  bindTerminal: ProjectTerminalBinder
  historyOpen: boolean
  historyTitle: string
  historyFileName: string
  historyCanRestore: boolean
  historyRestoringSha: string | null
  historyRestoreError: string
  history: ProjectChange[]
  historyLoading: boolean
  historyFailed: string | null
}>()

const emit = defineEmits<{
  'update:query': [value: string]
  retry: []
  select: [path: string]
  edit: [content: string]
  save: []
  'retry-file': []
  'retry-save': []
  'clear-arrange-error': []
  'reload-latest': []
  'keep-mine': []
  'resolve-merge': [content: string]
  'cancel-merge': []
  'toggle-dir': [path: string]
  /** 看改动记录：`null` 是整个项目的，给了路径就是那一份的。 */
  'show-history': [path: string | null]
  download: []
  'open-task': [taskId: string]
  'toggle-terminal': []
  'collapse-terminal': []
  'select-terminal': [id: string]
  'add-terminal': []
  'close-terminal': [id: string]
  'named-terminal': [id: string, name: Partial<TerminalName>]
  'reset-environment': []
  'clear-reset-error': []
  'restore-history': [sha: string]
  'close-history': []
  'retry-history': []
}>()
</script>

<template>
  <AppPage
    :title="t('work.library.projectFiles.name')"
    :parent="{
      label: t('navigation.project.library'),
      to: { name: 'project-library', params: { projectId: props.projectId } },
    }"
    width="full"
    fill
  >
    <template v-if="props.latest && (props.wide || !props.viewing)" #meta>
      <span class="project-files-page__latest t-body">
        <v-icon icon="mdi-source-commit" size="18" class="c-faint" />
        <span class="c-muted">{{
          t(props.latest.task ? 'work.library.projectFiles.latestAccepted' : 'work.library.projectFiles.latestChanged')
        }}</span>
        <button
          v-if="props.latest.task"
          type="button"
          class="project-files-page__task"
          data-user-content
          @click="emit('open-task', props.latest.task.id)"
        >
          {{ t('work.library.projectFiles.taskTitle', { title: props.latest.task.title }) }}
        </button>
        <span v-if="props.wide || !props.latest.task" class="c-muted" data-user-content>{{ props.latest.author }}</span>
        <span class="c-muted">{{ relTime(props.latest.at) }}</span>
      </span>
      <BaseButton
        v-if="!props.wide"
        size="sm"
        icon="mdi-history"
        :aria-label="t('work.library.projectFiles.history')"
        @click="emit('show-history', null)"
      />
    </template>
    <template v-if="props.wide" #controls>
      <BaseButton v-if="props.latest" size="sm" prepend-icon="mdi-history" @click="emit('show-history', null)">
        {{ t('work.library.projectFiles.history') }}
      </BaseButton>
      <BaseButton
        v-if="props.canEdit"
        :kind="props.terminalOpen ? 'secondary' : 'ghost'"
        size="sm"
        prepend-icon="mdi-console"
        :aria-pressed="props.terminalOpen ? 'true' : 'false'"
        @click="emit('toggle-terminal')"
      >
        {{ t('work.library.projectFiles.terminal') }}
      </BaseButton>
    </template>

    <Transition name="m-reveal">
      <div v-if="props.loading" class="py-8 text-center" role="status" :aria-label="t('work.library.loading')">
        <v-progress-circular indeterminate size="28" color="primary" />
      </div>
      <BaseLoadError
        v-else-if="props.loadError"
        class="ma-4"
        :title="t('work.library.projectFiles.loadError')"
        :error="props.loadError"
        @retry="emit('retry')"
      />
      <ProjectFilesEditor
        v-else-if="props.wide"
        :files="props.files"
        :dirs="props.dirs"
        :viewing="props.viewing"
        :open-file="props.openFile"
        :file-loading="props.fileLoading"
        :file-error="props.fileError"
        :can-edit="props.canEdit"
        :dirty="props.dirty"
        :saving="props.saving"
        :save-error="props.saveError"
        :arrange-error="props.arrangeError"
        :ignored-notice="props.ignoredNotice"
        :conflict="props.conflict"
        :merge="props.merge"
        :touched="props.touched"
        :change="props.change"
        :read="props.read"
        :arrange="props.arrange"
        :terminal-open="props.terminalOpen"
        :terminal-ids="props.terminalIds"
        :terminal-names="props.terminalNames"
        :active-terminal-id="props.activeTerminalId"
        :terminal-resetting="props.terminalResetting"
        :terminal-reset-generation="props.terminalResetGeneration"
        :terminal-reset-error="props.terminalResetError"
        :bind-terminal="props.bindTerminal"
        @select="(path: string) => emit('select', path)"
        @edit="(content: string) => emit('edit', content)"
        @save="emit('save')"
        @retry-file="emit('retry-file')"
        @retry-save="emit('retry-save')"
        @clear-arrange-error="emit('clear-arrange-error')"
        @reload-latest="emit('reload-latest')"
        @keep-mine="emit('keep-mine')"
        @resolve-merge="(content: string) => emit('resolve-merge', content)"
        @cancel-merge="emit('cancel-merge')"
        @file-history="props.viewing && emit('show-history', props.viewing.path)"
        @download="emit('download')"
        @open-task="(id: string) => emit('open-task', id)"
        @collapse-terminal="emit('collapse-terminal')"
        @select-terminal="(id: string) => emit('select-terminal', id)"
        @add-terminal="emit('add-terminal')"
        @close-terminal="(id: string) => emit('close-terminal', id)"
        @named-terminal="(id: string, name: Partial<TerminalName>) => emit('named-terminal', id, name)"
        @reset-environment="emit('reset-environment')"
        @clear-reset-error="emit('clear-reset-error')"
      />
      <ProjectFilesBrowser
        v-else
        :query="props.query"
        :files="props.files"
        :collapsed-dirs="props.collapsedDirs"
        :viewing="props.viewing"
        :change="props.change"
        :read="props.read"
        :wide="props.wide"
        @update:query="(v: string) => emit('update:query', v)"
        @select="(path: string) => emit('select', path)"
        @toggle-dir="(path: string) => emit('toggle-dir', path)"
        @file-history="props.viewing && emit('show-history', props.viewing.path)"
        @download="emit('download')"
        @open-task="(id: string) => emit('open-task', id)"
      />
    </Transition>

    <ProjectChangesDialog
      :open="props.historyOpen"
      :title="props.historyTitle"
      :changes="props.history"
      :loading="props.historyLoading"
      :failed="props.historyFailed"
      :can-restore="props.historyCanRestore"
      :file-name="props.historyFileName"
      :restoring-sha="props.historyRestoringSha"
      :restore-error="props.historyRestoreError"
      @close="emit('close-history')"
      @retry="emit('retry-history')"
      @open-task="(id: string) => emit('open-task', id)"
      @restore="(sha: string) => emit('restore-history', sha)"
    />
  </AppPage>
</template>

<style scoped>
.project-files-page__latest {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
}

.project-files-page__task {
  padding: 0;
  overflow: hidden;
  color: var(--accent-ink);
  text-overflow: ellipsis;
  cursor: pointer;
  background: none;
  border: 0;
  font: inherit;
}
</style>
