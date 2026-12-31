<script setup lang="ts">
// 资料库 › 项目文件（桌面端）：统一的项目文件树 + 第一层正式版实时编辑 + 底部默认收起的项目级终端。
//
// 不做半吊子多标签 IDE，不保留单文件「▶ 运行」按钮，也不在编辑时创建隐藏任务：
// 左侧目录树（复用 `TaskNavigator`）支持新建/重命名/删除，右侧直接编辑当前选中的正式版文件
// （自动保存、撤销重做、冲突三方合并与历史版本恢复），底部是默认收起的项目共享容器终端
// （`ProjectTerminalDrawer`：共享文件、按人隔离 PTY shell、一键重置环境）。
import type { FileArrangement } from '@/api'
import type { ProjectTerminalBinder } from '@/components/library/ProjectTerminalHost.vue'
import type { FileTreeSource } from '@/composables/useTaskFiles'
import type { TerminalName } from '@/composables/useTaskTerminals'
import type { ProjectChange, WorkspaceFile } from '@/cx_types'
import type { MergeConflict } from '@/types/reviewComment'

import { computed, ref, watch } from 'vue'

import { useTaskFileTree } from '@/composables/useTaskFileTree'

import BaseButton from '@/components/base/BaseButton.vue'
import BaseLoadError from '@/components/base/BaseLoadError.vue'
import ConfirmDialog from '@/components/base/ConfirmDialog.vue'
import CodeEditor from '@/components/CodeEditor.vue'
import FileBytesPreview from '@/components/common/FileBytesPreview.vue'
import FileKindMark from '@/components/common/FileKindMark.vue'
import ProjectTerminalDrawer from '@/components/library/ProjectTerminalDrawer.vue'
import { TASK_FILE_TREE_WIDTH } from '@/components/panels/taskFileTreeWidth'
import TaskNavigator from '@/components/panels/TaskNavigator.vue'
import ReviewMergePicker from '@/components/review/ReviewMergePicker.vue'
import { t } from '@/i18n'
import { relTime } from '@/lib/relTime'

export interface OpenProjectFile {
  path: string
  content: string
  base: string
  version: string | null
  bytes: number
  binary: boolean
  tooLarge: boolean
}

const props = defineProps<{
  files: WorkspaceFile[]
  dirs: string[]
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
  terminalOpen: boolean
  terminalIds: string[]
  terminalNames: Record<string, TerminalName>
  activeTerminalId: string | null
  terminalResetting: boolean
  terminalResetGeneration: number
  terminalResetError: string
  bindTerminal: ProjectTerminalBinder
}>()

const emit = defineEmits<{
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
  'file-history': []
  download: []
  'open-task': [taskId: string]
  'collapse-terminal': []
  'select-terminal': [id: string]
  'add-terminal': []
  'close-terminal': [id: string]
  'named-terminal': [id: string, name: Partial<TerminalName>]
  'reset-environment': []
  'clear-reset-error': []
}>()

const source: FileTreeSource = {
  files: computed(() => props.files),
  dirs: computed(() => props.dirs),
  touched: computed(() => props.touched),
  openPath: computed(() => props.viewing?.path ?? null),
  arrange: (change) => props.arrange(change),
}
const tree = useTaskFileTree(source)

const isMarkdown = computed(() => {
  const path = props.viewing?.path.toLowerCase() ?? ''
  return path.endsWith('.md') || path.endsWith('.markdown')
})
const markdownPreview = ref(false)
watch(
  () => props.viewing?.path,
  () => {
    markdownPreview.value = false
  }
)

const textEditable = computed(
  () => !!props.openFile && !props.openFile.binary && !props.openFile.tooLarge && !markdownPreview.value
)

const pathParts = computed(() => {
  const path = props.viewing?.path ?? ''
  const at = path.lastIndexOf('/')
  return {
    folder: at < 0 ? '' : path.slice(0, at),
    name: at < 0 ? path : path.slice(at + 1),
  }
})

const saveStatus = computed(() => {
  if (!props.openFile || props.openFile.binary || props.openFile.tooLarge) return ''
  if (!props.canEdit) return t('work.room.changes.readOnly')
  if (props.saving) return t('global.saveState.saving')
  if (props.dirty) return t('global.saveState.unsaved')
  return t('global.saveState.saved')
})

const discardOpen = ref(false)
function confirmDiscard() {
  discardOpen.value = false
  emit('reload-latest')
}
</script>

<template>
  <div class="project-files-editor" :style="{ '--tree-width': `${TASK_FILE_TREE_WIDTH.initial}px` }">
    <TaskNavigator
      class="project-files-editor__left"
      :files="source"
      :tree="tree"
      view="files"
      :views="['files']"
      :read-only="!props.canEdit"
      :can-split="false"
      @open-file="emit('select', $event)"
    />
    <div class="project-files-editor__main">
      <div class="project-files-editor__workspace">
        <div
          v-if="props.arrangeError"
          class="project-files-editor__strip project-files-editor__strip--error"
          role="alert"
        >
          <span class="project-files-editor__strip-text">{{ props.arrangeError }}</span>
          <BaseButton
            kind="ghost"
            size="sm"
            icon="mdi-close"
            :aria-label="t('global.close')"
            @click="emit('clear-arrange-error')"
          />
        </div>
        <div v-if="props.saveError" class="project-files-editor__strip project-files-editor__strip--error" role="alert">
          <span class="project-files-editor__strip-text">{{ props.saveError }}</span>
          <BaseButton kind="ghost" size="sm" @click="emit('retry-save')">{{ t('global.loadError.retry') }}</BaseButton>
        </div>
        <div v-if="props.ignoredNotice" class="project-files-editor__strip" role="status">
          <span class="project-files-editor__strip-text">{{ t('work.library.projectFiles.ignoredNotice') }}</span>
        </div>
        <ReviewMergePicker
          v-if="props.merge"
          :regions="props.merge.regions"
          :agent-name="props.change?.author || t('work.library.projectFiles.name')"
          :busy="props.saving"
          @resolve="emit('resolve-merge', $event)"
          @cancel="emit('cancel-merge')"
        />
        <div
          v-else-if="props.conflict"
          class="project-files-editor__strip project-files-editor__strip--error"
          role="alert"
        >
          <span class="project-files-editor__strip-text">{{ t('work.room.changes.conflict') }}</span>
          <BaseButton kind="ghost" size="sm" @click="discardOpen = true">{{
            t('work.room.changes.reloadLatest')
          }}</BaseButton>
          <BaseButton kind="danger" size="sm" :loading="props.saving" @click="emit('keep-mine')">
            {{ t('work.room.changes.saveAnyway') }}
          </BaseButton>
        </div>

        <template v-if="props.viewing">
          <header class="project-files-editor__bar">
            <div class="project-files-editor__title" :title="props.viewing.path">
              <FileKindMark :name="pathParts.name" />
              <span v-if="pathParts.folder" class="project-files-editor__folder">{{ pathParts.folder }} / </span>
              <span class="project-files-editor__name" data-user-content>{{ pathParts.name }}</span>
            </div>
            <div v-if="props.change" class="project-files-editor__meta t-meta c-muted">
              <button
                v-if="props.change.task"
                type="button"
                class="project-files-editor__link"
                data-user-content
                @click="emit('open-task', props.change.task.id)"
              >
                {{ t('work.library.projectFiles.taskTitle', { title: props.change.task.title }) }}
              </button>
              <span data-user-content>{{ props.change.author }}</span>
              <span>{{ relTime(props.change.at) }}</span>
            </div>
            <div class="project-files-editor__actions">
              <span v-if="saveStatus" class="project-files-editor__status t-meta c-muted">{{ saveStatus }}</span>
              <BaseButton
                v-if="isMarkdown && props.openFile && !props.openFile.tooLarge"
                kind="ghost"
                size="sm"
                :prepend-icon="markdownPreview ? 'mdi-pencil-outline' : 'mdi-eye-outline'"
                @click="markdownPreview = !markdownPreview"
              >
                {{ t(markdownPreview ? 'work.library.projectFiles.editSource' : 'work.library.projectFiles.preview') }}
              </BaseButton>
              <BaseButton
                kind="ghost"
                size="sm"
                icon="mdi-history"
                :aria-label="t('work.library.projectFiles.history')"
                :title="t('work.library.projectFiles.history')"
                @click="emit('file-history')"
              />
              <BaseButton
                kind="ghost"
                size="sm"
                icon="mdi-download-outline"
                :aria-label="t('work.library.download')"
                :title="t('work.library.download')"
                @click="emit('download')"
              />
            </div>
          </header>

          <div v-if="props.fileError" class="project-files-editor__failed">
            <BaseLoadError
              :title="t('work.room.changes.readFileFailed')"
              :error="props.fileError"
              @retry="emit('retry-file')"
            />
          </div>
          <div v-else-if="props.fileLoading && !props.openFile" class="project-files-editor__center">
            <v-progress-circular indeterminate size="24" color="primary" />
          </div>
          <CodeEditor
            v-else-if="textEditable && props.openFile"
            class="project-files-editor__code"
            :model-value="props.openFile.content"
            :filename="props.openFile.path"
            :readonly="!props.canEdit"
            @update:model-value="emit('edit', $event)"
            @save="emit('save')"
          />
          <div v-else class="project-files-editor__preview">
            <FileBytesPreview
              v-if="props.read"
              :filename="props.viewing.path"
              :source="props.viewing.path"
              :read="props.read"
            />
          </div>
        </template>
        <p v-else class="t-body c-muted project-files-editor__empty">{{ t('work.room.taskFiles.noOpenFile') }}</p>
      </div>

      <ProjectTerminalDrawer
        v-if="props.canEdit"
        :open="props.terminalOpen"
        :terminal-ids="props.terminalIds"
        :terminal-names="props.terminalNames"
        :active-terminal-id="props.activeTerminalId"
        :resetting="props.terminalResetting"
        :reset-generation="props.terminalResetGeneration"
        :reset-error="props.terminalResetError"
        :bind-terminal="props.bindTerminal"
        @collapse="emit('collapse-terminal')"
        @select-terminal="emit('select-terminal', $event)"
        @add-terminal="emit('add-terminal')"
        @close-terminal="emit('close-terminal', $event)"
        @named-terminal="(id, name) => emit('named-terminal', id, name)"
        @reset-environment="emit('reset-environment')"
        @clear-reset-error="emit('clear-reset-error')"
      />
    </div>

    <ConfirmDialog
      v-model="discardOpen"
      :title="t('work.room.taskFiles.discardTitle', { name: pathParts.name })"
      :confirm-label="t('work.room.taskFiles.discard')"
      danger
      @confirm="confirmDiscard"
    />
  </div>
</template>

<style scoped>
.project-files-editor {
  display: grid;
  grid-template-columns: var(--tree-width) minmax(0, 1fr);
  height: 100%;
  min-height: 0;
  border-top: 1px solid var(--line);
}

.project-files-editor__left {
  min-width: 0;
  border-right: 1px solid var(--line);
}

.project-files-editor__main {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background: var(--surface);
}

.project-files-editor__workspace {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

.project-files-editor__strip {
  display: flex;
  flex: none;
  align-items: center;
  gap: 8px;
  min-height: 32px;
  padding: 0 12px;
  color: var(--muted);
  font-size: 13px;
  line-height: var(--lh-13);
  background: var(--fill);
  border-bottom: 1px solid var(--line);
}

.project-files-editor__strip--error {
  color: var(--danger-ink);
  background: var(--danger-wash);
}

.project-files-editor__strip-text {
  flex: 1 1 auto;
  min-width: 0;
}

.project-files-editor__bar {
  display: flex;
  flex: none;
  align-items: center;
  gap: 12px;
  min-height: 38px;
  padding: 0 12px;
  background: var(--canvas);
  border-bottom: 1px solid var(--line);
}

.project-files-editor__title {
  display: flex;
  flex: 0 1 auto;
  align-items: center;
  gap: 6px;
  min-width: 0;
  overflow: hidden;
  font-size: 13px;
  line-height: var(--lh-13);
  white-space: nowrap;
}

.project-files-editor__folder {
  overflow: hidden;
  color: var(--muted);
  text-overflow: ellipsis;
}

.project-files-editor__name {
  color: var(--ink);
  font-weight: 600;
}

.project-files-editor__meta {
  display: flex;
  flex: 0 1 auto;
  align-items: center;
  gap: 8px;
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
}

.project-files-editor__link {
  padding: 0;
  overflow: hidden;
  color: var(--accent-ink);
  text-overflow: ellipsis;
  cursor: pointer;
  background: none;
  border: 0;
  font: inherit;
}

.project-files-editor__actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: 4px;
  margin-left: auto;
}

.project-files-editor__status {
  margin-right: 4px;
  white-space: nowrap;
}

.project-files-editor__code {
  flex: 1 1 auto;
  min-height: 0;
}

.project-files-editor__preview {
  flex: 1 1 auto;
  min-height: 0;
  overflow: auto;
}

.project-files-editor__center {
  display: flex;
  flex: 1 1 auto;
  align-items: center;
  justify-content: center;
}

.project-files-editor__failed {
  padding: 16px 12px;
}

.project-files-editor__empty {
  margin: auto;
}
</style>
