<script setup lang="ts">
// 资料库 › 项目文件的容器：直接读取与实时编辑项目正式版文件、自动保存与冲突三方合并、
// 版本历史与恢复、文件树增删改，以及底部默认收起的项目级终端。画面在 `ProjectFilesView.vue`。
import type { FileArrangement } from '@/api'
import type { OpenProjectFile } from '@/components/library/ProjectFilesEditor.vue'
import type { ProjectTerminalBinder } from '@/components/library/ProjectTerminalHost.vue'
import type { ProjectChange, WorkspaceFile } from '@/cx_types'
import type { MergeConflict } from '@/types/reviewComment'

import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useDisplay } from 'vuetify'
import { useQuery } from '@tanstack/vue-query'

import { useProjectEnvironment } from '@/composables/useProjectEnvironment'
import { useProjectTerminal } from '@/composables/useProjectTerminal'
import { useProjectTerminals } from '@/composables/useProjectTerminals'

import {
  ApiError,
  arrangeProjectFile,
  downloadFile,
  listFiles,
  listProjectChanges,
  projectFileBytes,
  readFile,
  restoreProjectFile,
  workspaceFileRawUrl,
  writeFile,
} from '@/api'
import { useTopBarBack } from '@/components/common/topBarBack'
import { t } from '@/i18n'
import { mayIn } from '@/lib/projectPermissions'
import { queryClient } from '@/query/client'
import { projectQuery } from '@/query/project'
import { usePageTitleStore } from '@/stores/title'
import { useWorkspaceStore } from '@/stores/workspace'
import ProjectFilesView from '@/views/library/ProjectFilesView.vue'

const props = defineProps<{ projectId: string }>()

const route = useRoute()
const router = useRouter()
const { mdAndUp } = useDisplay()
const workspace = useWorkspaceStore()
const projectRead = useQuery(
  computed(() => projectQuery(props.projectId)),
  queryClient
)

/** Hide internal `.gitkeep` folder placeholders while keeping `.gitignore` editable. */
function hidden(path: string): boolean {
  const leaf = path.split('/').pop() ?? ''
  return leaf === '.gitkeep'
}

const project = computed(
  () => projectRead.data.value ?? workspace.projects.find((p) => p.id === props.projectId) ?? null
)
const canEdit = computed(() => {
  if (project.value?.archived_at) return false
  if (project.value?.my_permissions) return mayIn(project.value, 'edit_content')
  return true
})

// ---- 文件列表与最近改动 ---------------------------------------------------------

const files = ref<WorkspaceFile[]>([])
const dirs = ref<string[]>([])
const loading = ref(true)
const loadError = ref('')
const latest = ref<ProjectChange | null>(null)
const fileSource = ref<'live' | 'committed'>('committed')

async function load(opts: { silent?: boolean } = {}) {
  if (!opts.silent) loading.value = true
  loadError.value = ''
  try {
    const [listed, changes] = await Promise.all([
      listFiles(props.projectId, null, null, 'live'),
      listProjectChanges(props.projectId, { limit: 1 }).catch(() => [] as ProjectChange[]),
    ])
    files.value = listed.data.filter((f) => !hidden(f.path))
    dirs.value = listed.dirs ?? []
    fileSource.value = listed.source === 'live' ? 'live' : 'committed'
    latest.value = changes[0] ?? null
  } catch (e) {
    if (!opts.silent) loadError.value = e instanceof Error ? e.message : t('work.library.projectFiles.loadError')
  } finally {
    if (!opts.silent) loading.value = false
  }
}
void load()

// ---- 当前打开的文件 ------------------------------------------------------------

const filePath = computed(() => (typeof route.query.file === 'string' ? route.query.file : ''))
const readme = computed(() => files.value.find((f) => /^readme(\.[^/]*)?$/i.test(f.path)) ?? null)
const viewing = computed<WorkspaceFile | null>(
  () => files.value.find((f) => f.path === filePath.value) ?? (mdAndUp.value ? readme.value : null)
)

function select(path: string) {
  if (path === viewing.value?.path) return
  flushPendingSave()
  void router.push({ query: { ...route.query, file: path } })
}

function closeFile() {
  flushPendingSave()
  const next = { ...route.query }
  delete next.file
  void router.push({ query: next })
}

// ---- 第一层正式版实时编辑与自动保存 --------------------------------------------

const SAVE_AFTER_MS = 700
const openFile = ref<OpenProjectFile | null>(null)
const fileLoading = ref(false)
const fileError = ref('')
const dirty = ref(false)
const saving = ref(false)
const saveError = ref('')
const ignoredNotice = ref(false)
const conflict = ref(false)
const merge = ref<MergeConflict | null>(null)
const touched = ref(new Set<string>())
const arrangeError = ref('')

let fileRequest = 0
let saveTimer: ReturnType<typeof setTimeout> | null = null
let saveInFlight = false
let saveAgain = false

function clearSaveTimer() {
  if (saveTimer) {
    clearTimeout(saveTimer)
    saveTimer = null
  }
}

async function loadOpenFile(path: string) {
  const req = ++fileRequest
  fileLoading.value = true
  fileError.value = ''
  saveError.value = ''
  ignoredNotice.value = false
  conflict.value = false
  merge.value = null
  dirty.value = false
  try {
    const res = await readFile(props.projectId, path, null, null, 'live')
    if (req !== fileRequest || viewing.value?.path !== path) return
    openFile.value = {
      path,
      content: res.content ?? '',
      base: res.content ?? '',
      version: res.version,
      bytes: res.bytes,
      binary: res.binary || (res.content === null && !res.too_large),
      tooLarge: res.too_large,
    }
  } catch (e) {
    if (req !== fileRequest) return
    openFile.value = null
    fileError.value = e instanceof Error ? e.message : t('work.room.changes.readFileFailed')
  } finally {
    if (req === fileRequest) fileLoading.value = false
  }
}

watch(
  () => (mdAndUp.value ? viewing.value?.path : undefined),
  (path) => {
    clearSaveTimer()
    if (!path) {
      openFile.value = null
      fileError.value = ''
      dirty.value = false
      return
    }
    void loadOpenFile(path)
  },
  { immediate: true }
)

async function refreshChangeMeta(path: string) {
  try {
    const [found] = await listProjectChanges(props.projectId, { path, limit: 1 })
    if (viewing.value?.path === path) change.value = found ?? null
    const [projectLatest] = await listProjectChanges(props.projectId, { limit: 1 })
    if (projectLatest) latest.value = projectLatest
  } catch {
    // 元信息读不到不影响编辑本身。
  }
}

async function persist(target: OpenProjectFile) {
  if (!canEdit.value) return
  if (saveInFlight) {
    saveAgain = true
    return
  }
  saveInFlight = true
  saving.value = true
  saveError.value = ''
  try {
    const sent = { path: target.path, content: target.content, version: target.version, base: target.base }
    const res = (await writeFile(props.projectId, sent.path, sent.content, null, sent.version, null, sent.base)) as {
      path: string
      version: string
      merged?: boolean
      content?: string
      ignored?: boolean
    }
    const savedText = res.merged && typeof res.content === 'string' ? res.content : sent.content
    ignoredNotice.value = Boolean(res.ignored)
    if (openFile.value && openFile.value.path === sent.path) {
      const unchangedSinceSend = openFile.value.content === sent.content
      openFile.value = {
        ...openFile.value,
        version: res.version,
        base: savedText,
        content: unchangedSinceSend ? savedText : openFile.value.content,
      }
      dirty.value = !unchangedSinceSend
      if (!unchangedSinceSend) saveAgain = true
    } else {
      dirty.value = false
    }
    conflict.value = false
    merge.value = null
    if (!res.ignored) void refreshChangeMeta(sent.path)
  } catch (e) {
    if (e instanceof ApiError && e.status === 409) {
      const regions = (e.data as MergeConflict | undefined)?.regions
      if (regions) merge.value = e.data as MergeConflict
      else conflict.value = true
    } else {
      saveError.value = e instanceof Error ? e.message : t('global.saveState.failed')
    }
  } finally {
    saveInFlight = false
    saving.value = false
    if (saveAgain) {
      saveAgain = false
      if (openFile.value && dirty.value) void persist(openFile.value)
    }
  }
}

function onEdit(content: string) {
  const current = openFile.value
  if (!current || !canEdit.value || content === current.content) return
  openFile.value = { ...current, content }
  dirty.value = true
  saveError.value = ''
  touched.value = new Set(touched.value).add(current.path)
  clearSaveTimer()
  saveTimer = setTimeout(() => {
    saveTimer = null
    if (openFile.value && dirty.value) void persist(openFile.value)
  }, SAVE_AFTER_MS)
}

function saveNow() {
  clearSaveTimer()
  if (openFile.value && dirty.value) void persist(openFile.value)
}

function flushPendingSave() {
  if (!saveTimer && !dirty.value) return
  clearSaveTimer()
  if (openFile.value && dirty.value) void persist(openFile.value)
}

function reloadLatest() {
  clearSaveTimer()
  dirty.value = false
  if (viewing.value?.path) void loadOpenFile(viewing.value.path)
}

async function keepMine() {
  const current = openFile.value
  if (!current) return
  try {
    const latestFile = await readFile(props.projectId, current.path, null, null, 'live')
    openFile.value = {
      ...current,
      version: latestFile.version,
      base: latestFile.content ?? '',
    }
    conflict.value = false
    await persist(openFile.value)
  } catch (e) {
    saveError.value = e instanceof Error ? e.message : t('work.room.changes.readFileFailed')
  }
}

function resolveMerge(text: string) {
  const current = openFile.value
  const picked = merge.value
  if (!current || !picked) return
  openFile.value = { ...current, content: text, version: picked.version, base: picked.base }
  dirty.value = true
  void persist(openFile.value)
}

function cancelMerge() {
  merge.value = null
}

async function arrange(item: FileArrangement): Promise<boolean> {
  if (!canEdit.value) return false
  arrangeError.value = ''
  flushPendingSave()
  try {
    const done = await arrangeProjectFile(props.projectId, item)
    await load({ silent: true })
    if (item.operation === 'create') {
      select(done.path)
    } else if (item.operation === 'move' && viewing.value?.path === item.path) {
      select(done.path)
    } else if (
      item.operation === 'delete' &&
      viewing.value &&
      (viewing.value.path === item.path || viewing.value.path.startsWith(`${item.path}/`))
    ) {
      closeFile()
    }
    return true
  } catch (e) {
    arrangeError.value = e instanceof Error ? e.message : t('global.updateFailed')
    return false
  }
}

onBeforeUnmount(() => flushPendingSave())

// ---- 树折叠状态（手机视图用） --------------------------------------------------

const opened = ref(new Set<string>())
watch(
  () => viewing.value?.path,
  (path) => {
    if (!path) return
    const parts = path.split('/')
    const next = new Set(opened.value)
    for (let i = 1; i < parts.length; i++) next.add(parts.slice(0, i).join('/'))
    opened.value = next
  },
  { immediate: true }
)
const collapsedDirs = computed(() => {
  const result = new Set<string>()
  for (const f of files.value) {
    const parts = f.path.split('/')
    for (let i = 1; i < parts.length; i++) {
      const dir = parts.slice(0, i).join('/')
      if (!opened.value.has(dir)) result.add(dir)
    }
  }
  return result
})
function toggleDir(path: string) {
  const next = new Set(opened.value)
  if (next.has(path)) next.delete(path)
  else next.add(path)
  opened.value = next
}

const query = ref('')

// ---- 文件最近改动与预览下载 ----------------------------------------------------

const change = ref<ProjectChange | null>(null)
watch(
  () => viewing.value?.path,
  async (path) => {
    change.value = null
    if (!path) return
    try {
      const [found] = await listProjectChanges(props.projectId, { path, limit: 1 })
      if (viewing.value?.path === path) change.value = found ?? null
    } catch {
      // 读不到就不写这一行：文件照样能看能改。
    }
  },
  { immediate: true }
)

const read = computed(() => {
  const path = viewing.value?.path
  return path ? () => projectFileBytes(props.projectId, path, fileSource.value) : null
})

function download() {
  const file = viewing.value
  if (!file) return
  void downloadFile(
    workspaceFileRawUrl(props.projectId, file.path, undefined, null, fileSource.value),
    file.path.split('/').pop() ?? file.path
  )
}

// ---- 改动记录与历史恢复 --------------------------------------------------------

const historyOf = ref<{ path: string | null } | null>(null)
const history = ref<ProjectChange[]>([])
const historyLoading = ref(false)
const historyFailed = ref<string | null>(null)
const historyRestoringSha = ref<string | null>(null)
const historyRestoreError = ref('')

async function loadHistory() {
  const target = historyOf.value
  if (!target) return
  historyLoading.value = true
  historyFailed.value = null
  historyRestoreError.value = ''
  try {
    history.value = await listProjectChanges(props.projectId, { path: target.path ?? undefined, limit: 50 })
  } catch (e) {
    historyFailed.value = e instanceof Error ? e.message : t('work.library.projectFiles.historyFailed')
  } finally {
    historyLoading.value = false
  }
}

function showHistory(path: string | null) {
  historyOf.value = { path }
  history.value = []
  void loadHistory()
}

const historyTitle = computed(() =>
  historyOf.value?.path
    ? t('work.library.projectFiles.fileHistoryTitle', { name: historyOf.value.path.split('/').pop() ?? '' })
    : t('work.library.projectFiles.historyTitle')
)
const historyFileName = computed(() => historyOf.value?.path?.split('/').pop() ?? '')
const historyCanRestore = computed(() => canEdit.value && !!historyOf.value?.path)

async function restoreHistory(sha: string) {
  const path = historyOf.value?.path
  if (!path || historyRestoringSha.value) return
  historyRestoringSha.value = sha
  historyRestoreError.value = ''
  try {
    const restored = await restoreProjectFile(props.projectId, path, sha)
    if (openFile.value && openFile.value.path === path && typeof restored.content === 'string') {
      openFile.value = {
        ...openFile.value,
        content: restored.content,
        base: restored.content,
        version: restored.version,
      }
      dirty.value = false
      conflict.value = false
      merge.value = null
    }
    historyOf.value = null
    void refreshChangeMeta(path)
  } catch (e) {
    historyRestoreError.value = e instanceof Error ? e.message : t('work.library.projectFiles.restoreFailed')
  } finally {
    historyRestoringSha.value = null
  }
}

function openTask(taskId: string) {
  historyOf.value = null
  void router.push({ name: 'workspace-task', params: { projectId: props.projectId, taskId } })
}

// ---- 底部项目级终端（默认收起） ------------------------------------------------

const terminalOpen = ref(false)
const environment = useProjectEnvironment(() => (terminalOpen.value ? props.projectId : null))
const terminals = useProjectTerminals(
  () => props.projectId,
  () => terminalOpen.value
)
const activeTerminalId = ref<string | null>(null)
const terminalResetError = ref('')

watch(
  () => terminals.ids.value,
  (ids) => {
    if (!ids.length) {
      activeTerminalId.value = null
      return
    }
    if (!activeTerminalId.value || !ids.includes(activeTerminalId.value)) {
      activeTerminalId.value = ids[ids.length - 1]
    }
  },
  { immediate: true }
)

watch(
  terminalOpen,
  (open) => {
    if (!open) return
    void environment.check().then((state) => {
      if (terminalOpen.value && (state === 'absent' || state === 'unknown')) void environment.bringUp()
    })
  },
  { immediate: true }
)

function toggleTerminal() {
  terminalOpen.value = !terminalOpen.value
}

function addTerminal() {
  activeTerminalId.value = terminals.add()
}

function closeTerminal(id: string) {
  const current = terminals.ids.value
  const at = current.indexOf(id)
  terminals.close(id)
  if (activeTerminalId.value !== id) return
  const remaining = terminals.ids.value
  if (remaining.length) activeTerminalId.value = remaining[Math.min(at, remaining.length - 1)]
  else terminalOpen.value = false
}

async function resetEnvironment() {
  terminalResetError.value = ''
  const ok = await environment.reset(true)
  if (!ok) {
    terminalResetError.value = t('work.library.projectFiles.resetEnvFailed')
    return
  }
  activeTerminalId.value = terminals.resetTabs()
  void load({ silent: true })
}

const bindTerminal: ProjectTerminalBinder = (terminalId, hooks) =>
  useProjectTerminal(() => props.projectId, terminalId, hooks)

// ---- 手机上的顶栏 --------------------------------------------------------------

useTopBarBack(() =>
  !mdAndUp.value && filePath.value ? { label: t('work.library.projectFiles.backToTree'), onBack: closeFile } : null
)
const titles = usePageTitleStore()
watch(
  () =>
    !mdAndUp.value && viewing.value
      ? viewing.value.path.split('/').pop() ?? viewing.value.path
      : t('work.library.projectFiles.name'),
  (title) => titles.setDynamicTitle(title, 'project-library-files'),
  { immediate: true }
)
</script>

<template>
  <ProjectFilesView
    v-model:query="query"
    :project-id="projectId"
    :files="files"
    :dirs="dirs"
    :loading="loading"
    :load-error="loadError"
    :latest="latest"
    :collapsed-dirs="collapsedDirs"
    :viewing="viewing"
    :open-file="openFile"
    :file-loading="fileLoading"
    :file-error="fileError"
    :can-edit="canEdit"
    :dirty="dirty"
    :saving="saving"
    :save-error="saveError"
    :arrange-error="arrangeError"
    :ignored-notice="ignoredNotice"
    :conflict="conflict"
    :merge="merge"
    :touched="touched"
    :change="change"
    :read="read"
    :arrange="arrange"
    :wide="mdAndUp"
    :terminal-open="terminalOpen"
    :terminal-ids="terminals.ids.value"
    :terminal-names="terminals.names.value"
    :active-terminal-id="activeTerminalId"
    :terminal-resetting="environment.resetting.value"
    :terminal-reset-generation="environment.resetGeneration.value"
    :terminal-reset-error="terminalResetError"
    :bind-terminal="bindTerminal"
    :history-open="!!historyOf"
    :history-title="historyTitle"
    :history-file-name="historyFileName"
    :history-can-restore="historyCanRestore"
    :history-restoring-sha="historyRestoringSha"
    :history-restore-error="historyRestoreError"
    :history="history"
    :history-loading="historyLoading"
    :history-failed="historyFailed"
    @retry="load"
    @select="select"
    @edit="onEdit"
    @save="saveNow"
    @retry-file="viewing && loadOpenFile(viewing.path)"
    @retry-save="saveNow"
    @clear-arrange-error="arrangeError = ''"
    @reload-latest="reloadLatest"
    @keep-mine="keepMine"
    @resolve-merge="resolveMerge"
    @cancel-merge="cancelMerge"
    @toggle-dir="toggleDir"
    @show-history="showHistory"
    @download="download"
    @open-task="openTask"
    @toggle-terminal="toggleTerminal"
    @collapse-terminal="terminalOpen = false"
    @select-terminal="(id: string) => (activeTerminalId = id)"
    @add-terminal="addTerminal"
    @close-terminal="closeTerminal"
    @named-terminal="(id, name) => terminals.named(id, name)"
    @reset-environment="resetEnvironment"
    @clear-reset-error="terminalResetError = ''"
    @restore-history="restoreHistory"
    @close-history="historyOf = null"
    @retry-history="loadHistory"
  />
</template>
