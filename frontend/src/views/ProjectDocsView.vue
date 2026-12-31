<script setup lang="ts">
import type { MemoryChangeOut, MemoryEntryOut } from '../api'
import type { Block, Topic } from '../cx_types'

import { computed, getCurrentInstance, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useQuery } from '@tanstack/vue-query'

import { pinLeaving } from '@/utils/motion'

import { usePageActive } from '@/composables/usePageActive'
import { useProjectAgentName } from '@/composables/useProjectAgentName'
import { holdRevealUntil } from '@/composables/useRevealGate'

import { deleteMemory, getProjectWeeklies, listMemory, listMemoryChanges, restoreMemoryChange } from '../api'
import { getProjectOverview } from '../api/projectDocuments'
import { memberName } from '../lib/agentNames'
import { mayIn } from '../lib/projectPermissions'
import { refRoute } from '../lib/refDirectory'
import { relTime } from '../lib/relTime'
import { myHandle } from '../me'

import { useCommands } from '@/commands'
import BaseButton from '@/components/base/BaseButton.vue'
import AppPage from '@/components/common/AppPage.vue'
import MarkdownView from '@/components/common/MarkdownView.vue'
import MemoryChangeList from '@/components/memory/MemoryChangeList.vue'
import PanelDocHost from '@/components/work/PanelDocHost.vue'
import i18n, { t } from '@/i18n'
import { useDialog } from '@/plugins/dialog'
import { patchQuery, queryClient } from '@/query/client'
import { keys } from '@/query/keys'
import { projectQuery, readProjectTopic } from '@/query/project'
import errorHandler from '@/services/ErrorHandler'
import { useWorkspaceStore } from '@/stores/workspace'

// 项目级文档 (spec §7.1): 项目目标 / 周报集 / 记忆 — one address each
// (`/projects/:id/docs/:kind`), inside the project frame. Which document to show
// is a route parameter, not a route NAME: as three separate named routes this
// page could be reached two different ways (a sidebar swap and a full-page push)
// that led to two different places under the same words.
type Kind = 'charter' | 'weeklies' | 'memory'
const KINDS: readonly Kind[] = ['charter', 'weeklies', 'memory']

defineOptions({ name: 'ProjectDocsView' })

const props = defineProps<{
  projectId: string
  kind?: string
}>()

const AUTHOR = myHandle()
const router = useRouter()
// 单测里这一页是孤立渲染的，没有 store：队友名字就用默认的。
const workspace = getCurrentInstance()?.appContext.config.globalProperties.$pinia ? useWorkspaceStore() : null
// 周报里写到的人读成他的名字：查看者给他设过个人备注就是备注，否则是他的原名
// （`memberName` 那一条规矩，和名册、聊天里的人名同一处）。周报不通知任何人，
// 所以是名字引用，不是 @chip。
const weeklyNames = computed(() => ({
  mentionNames: Object.fromEntries(
    (workspace?.members ?? []).map((m) => [m.user_handle, memberName(m) || m.user_handle])
  ),
  topicTitles: {},
}))
const agentName = useProjectAgentName()

const kind = computed<Kind>(() => (KINDS.includes(props.kind as Kind) ? (props.kind as Kind) : 'charter'))

// 三种文档的切换住在这一页里，不在侧栏——它们是一份文档的三个面，占不起侧栏
// 三行黄金位。切换仍然是一次 router.push：一 kind 一址的承诺不变，所以每一个
// tab 都能收藏、能分享、刷新回到同一页。
function openKind(next: unknown) {
  const k = String(next) as Kind
  if (k === kind.value) return
  void router.push({ name: 'project-docs', params: { projectId: props.projectId, kind: k } })
}

type ChangeCursors = Record<'team' | 'private', string | null>
const newestFirst = (rows: MemoryChangeOut[]) => [...rows].sort((a, b) => b.created_at.localeCompare(a.created_at))

interface DocsPayload {
  rootTopicId: string | null
  /** 项目目标那一份文档；编辑器还要知道它在哪个项目、话题怎么读名字。 */
  rootTopic: Topic | null
  overviewId: string | null
  weeklies: Block[]
  memoryEntries: MemoryEntryOut[]
  /** 最近改动：项目共享的那一份和这个人自己的那一份合在一起，新的在前。 */
  memoryChanges: MemoryChangeOut[]
  /** 两份各自翻到哪儿了：下一页的 `before`，读到头了为空。保留期内的每一条都翻得到。 */
  memoryChangesNext: ChangeCursors
  /** 项目共享的那几条只有能配置 AI 队友的人删得动；自己的那几条自己删（#3830）。 */
  changesSharedMemory: boolean
}

// 一个 kind 一份缓存：三个 tab 是三份不同的文档，来回点不该各转一次圈。
const docsKey = computed(() => keys.projectDocs(props.projectId, kind.value))
// 回到看过的那一面先照着上一次的画，背后重取（query/client）。项目本身和根房间
// 是工作区别处也在读的那两份，刚读过就不再问。
// 保活着离开时停下，回来时过期了的再读（usePageActive）。
const pageActive = usePageActive()
const docs = useQuery(
  computed(() => ({
    enabled: pageActive.value,
    queryKey: docsKey.value,
    queryFn: async (): Promise<DocsPayload> => {
      // 「总览是哪一份」只要项目 id，和上面那份项目并行去取。串着等的话，它得排在项目
      // 那条后面才出发（实测冷开白等 115 ms，占这一页串行段的一跳）。
      const overviewRead = kind.value === 'charter' ? getProjectOverview(props.projectId) : null
      // 项目没读到、下面那条路不走了的时候，别让这一条还在飞的请求变成没人接的拒绝。
      void overviewRead?.catch(() => {})
      const project = await queryClient.fetchQuery(projectQuery(props.projectId))
      const payload: DocsPayload = {
        rootTopicId: project.root_topic_id ?? null,
        rootTopic: null,
        overviewId: null,
        weeklies: [],
        memoryEntries: [],
        memoryChanges: [],
        memoryChangesNext: { team: null, private: null },
        changesSharedMemory: mayIn(project, 'configure_agents'),
      }
      if (kind.value === 'charter' && overviewRead) {
        payload.overviewId = (await overviewRead).id
        if (project.root_topic_id) payload.rootTopic = await readProjectTopic(props.projectId, project.root_topic_id)
      } else if (kind.value === 'memory') {
        // 记忆和它的改动记录各问各的，并行去取。别人的 private 改动不在这里：后端
        // 只给本人（和读那条记忆是同一道门）。
        const [entries, team, mine] = await Promise.all([
          listMemory(props.projectId, AUTHOR),
          listMemoryChanges(props.projectId, 'team'),
          listMemoryChanges(props.projectId, 'private', AUTHOR),
        ])
        payload.memoryEntries = entries.data
        payload.memoryChanges = newestFirst([...team.data, ...mine.data])
        payload.memoryChangesNext = { team: team.next, private: mine.next }
      } else if (kind.value === 'weeklies') {
        // 一份周报是一条项目级记录，不是标题里带「周报」两个字的房间 —— 按后者
        // 认，一个叫「周报怎么发」的房间也会出现在这儿。
        payload.weeklies = (await getProjectWeeklies(props.projectId)).data
      }
      return payload
    },
  })),
  queryClient
)
holdRevealUntil(() => !docs.isPending.value)
const data = docs.data
const loading = docs.isPending
const error = computed(() => (docs.data.value ? null : docs.error.value))

const weeklies = computed<Block[]>(() => data.value?.weeklies ?? [])
const memoryEntries = computed<MemoryEntryOut[]>(() => data.value?.memoryEntries ?? [])
const mayDelete = (e: MemoryEntryOut) => e.scope === 'private' || !!data.value?.changesSharedMemory
const memoryChanges = computed<MemoryChangeOut[]>(() => data.value?.memoryChanges ?? [])
const changesNext = computed<ChangeCursors>(() => data.value?.memoryChangesNext ?? { team: null, private: null })
const moreChanges = computed(() => !!changesNext.value.team || !!changesNext.value.private)
// 恢复是一次写入，和删一条同一道门；一次新建没有「改之前」可恢复。
const mayRestore = (c: MemoryChangeOut) => !c.created && (c.scope === 'private' || !!data.value?.changesSharedMemory)
// 改动是谁做的：队友按名字，芝士按它在这个项目里的名字。
const changeNames = computed<Record<string, string>>(() => ({
  ...weeklyNames.value.mentionNames,
  ...(workspace?.agentHandle ? { [workspace.agentHandle]: agentName.value } : {}),
}))
const errorMessage = computed<string | null>(() =>
  error.value ? error.value.message || t('project.docs.loadFailed') : null
)

// ---- 项目目标: what the project is to achieve, by when, and what it leaves out
// for now; every 芝士 reads it in every conversation. The same doc
// panel the 综合 overview draws, on a page: one live document, toolbar,
// selection bubble, `/` menu and comments, so the two never drift apart. ----
const rootTopicId = computed<string | null>(() => data.value?.rootTopicId ?? null)
const rootTopic = computed<Topic | null>(() => data.value?.rootTopic ?? null)
const overviewDoc = computed(() =>
  data.value?.overviewId
    ? { id: data.value.overviewId, projectId: props.projectId, title: t('project.docs.kind.charter') }
    : null
)

function fmtDate(d: string | null): string {
  if (!d) return ''
  return d.length >= 10 ? d.slice(0, 10) : d
}

// 一份周报讲的那一周。窗口是它的身份：并排摆着的几份周报，是这一行把它们分开的。
//
// 按 UTC 读：窗口是**这段时间的标签**，不是某个时刻。用本地时区渲染的话，同一个
// 窗口在西半球会整体前移一天（8月31日 00:00Z 在 PDT 是 8月30日），而写它的人按
// 日期想事情。生产端把不带时区的日期按 UTC 读（见 `_parse_moment`），这里按 UTC
// 显示，两边就一直是同一个日子。
function fmtDay(iso: unknown): string {
  if (typeof iso !== 'string' || !iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10)
  const sameYear = d.getUTCFullYear() === new Date().getUTCFullYear()
  return new Intl.DateTimeFormat(i18n.global.locale.value, {
    year: sameYear ? undefined : 'numeric',
    month: 'short',
    day: 'numeric',
    timeZone: 'UTC',
  }).format(d)
}
function weeklyWindow(w: Block): string {
  const since = fmtDay(w.meta?.since)
  const until = fmtDay(w.meta?.until)
  return since && until ? `${since} – ${until}` : fmtDate(w.created_at)
}

// ---- 记忆 (spec §8.4 记忆可见): entries 芝士 remembered, human-prunable ----
// 一份是项目共享的（`team`），一份是这个人自己的（`private`）；两个作用域怎么分、
// 各自叫什么，见 `docs/manual/dev/memory.md`。标签按 `private` 分叉：这一份是
// 「关于我」，另一份是「项目」。
const dialog = useDialog()

// 删一条要写回缓存里的那份，不然离开这一页再回来它又出现了。
// 删掉之后芝士就不再记得它，先确认（§3.7）：行里的入口是灰的，红只出现在这一下确认上。
async function removeMemory(id: string) {
  const confirmed = await dialog
    .confirm(t('project.docs.memoryDeleteBody', { name: agentName.value }), {
      title: t('project.docs.memoryDeleteTitle'),
      confirmLabel: t('project.docs.memoryDelete'),
      danger: true,
    })
    .wait()
    .catch(() => false)
  if (!confirmed) return
  await deleteMemory(id)
  await patchQuery<DocsPayload>(docsKey.value, (held) => ({
    ...held,
    memoryEntries: held.memoryEntries.filter((e) => e.id !== id),
  }))
  // 这一次删除也是一条改动，重读一次让它出现在「最近改动」里。
  await queryClient.invalidateQueries({ queryKey: docsKey.value })
}

// 从一条改动恢复：后端把改之前那一份写回去，记忆和改动记录都变了，整份重读。不先
// 确认：恢复本身也是一条改动，错了再从它恢复回来就是（决策方法 §2.5：能撤回、错了
// 一眼看得出的，直接做）。
const restoring = ref<string | null>(null)
async function restoreChange(id: string) {
  restoring.value = id
  try {
    await restoreMemoryChange(props.projectId, id)
    await queryClient.invalidateQueries({ queryKey: docsKey.value })
  } catch (err) {
    void errorHandler.handle(err as Error)
  } finally {
    restoring.value = null
  }
}

// 更早的改动：两份里还没读到头的各再读一页，并进缓存里那一份。
const loadingMoreChanges = ref(false)
async function loadOlderChanges() {
  const next = changesNext.value
  loadingMoreChanges.value = true
  try {
    const [team, mine] = await Promise.all([
      next.team ? listMemoryChanges(props.projectId, 'team', undefined, next.team) : null,
      next.private ? listMemoryChanges(props.projectId, 'private', AUTHOR, next.private) : null,
    ])
    await patchQuery<DocsPayload>(docsKey.value, (held) => ({
      ...held,
      memoryChanges: newestFirst([...held.memoryChanges, ...(team?.data ?? []), ...(mine?.data ?? [])]),
      memoryChangesNext: {
        team: team ? team.next : held.memoryChangesNext.team,
        private: mine ? mine.next : held.memoryChangesNext.private,
      },
    }))
  } catch (err) {
    void errorHandler.handle(err as Error)
  } finally {
    loadingMoreChanges.value = false
  }
}

// A source-topic link: open that topic in the same project frame.
function topicTo(topicId: string | null | undefined) {
  if (!topicId) return { name: 'workspace-project', params: { projectId: props.projectId } }
  return { name: 'workspace-topic', params: { projectId: props.projectId, topicId } }
}
// 周报是芝士在项目房间里写的，页头带人过去。
useCommands(() => {
  const room = rootTopicId.value
  if (!room) return []
  if (kind.value === 'weeklies' && weeklies.value.length > 0)
    return [
      {
        id: 'docs.askInRoom',
        title: t('project.docs.askInRoom'),
        icon: 'mdi-message-arrow-right-outline',
        header: { primary: true },
        to: topicTo(room),
      },
    ]
  return []
})
</script>

<template>
  <!-- 项目目标是一整篇文档，自己带工具条、自己滚、评论栏停在它旁边：这一页不滚，把高度让给它。 -->
  <!-- The weekly report and the memory log are prose the person reads through, so
       they take the reading column (`--page-w-read`), not the wider form / card-list
       width. Lists and forms elsewhere stay on `--page-w`. -->
  <AppPage
    :title="t('navigation.project.docs')"
    :width="kind === 'charter' ? 'full' : 'prose'"
    :fill="kind === 'charter'"
  >
    <div :class="kind === 'charter' ? 'docs-head docs-head--page' : 'mb-6'">
      <div class="docs-tabs">
        <v-tabs
          :model-value="kind"
          density="compact"
          color="on-surface"
          slider-color="primary"
          @update:model-value="openKind"
        >
          <v-tab v-for="k in KINDS" :key="k" :value="k" class="text-none">{{ t(`project.docs.kind.${k}`) }}</v-tab>
        </v-tabs>
        <!-- 项目目标的顶栏（在线的人、建议、评论……）画在这一行的右边，不另起一行。 -->
        <div v-if="kind === 'charter'" id="charter-doc-bar" class="docs-tabs__bar" />
      </div>
      <p v-if="kind === 'charter'" class="t-body c-muted mt-2">
        {{ t('project.docs.charterHint', { name: agentName }) }}
      </p>
    </div>

    <div v-if="loading" class="d-flex justify-center py-10">
      <v-progress-circular indeterminate color="primary" />
    </div>
    <v-alert v-if="errorMessage" type="error" density="comfortable" class="mb-4">
      {{ errorMessage }}
    </v-alert>

    <template v-if="!loading && !error">
      <Transition name="m-reveal" appear>
        <!-- ===== 记忆: what 芝士 remembers, human-prunable ===== -->
        <div v-if="kind === 'memory'">
          <div v-if="memoryEntries.length === 0" class="text-medium-emphasis text-body-2 py-6 text-center">
            <v-icon size="28" class="text-disabled mb-2">mdi-brain</v-icon>
            <div>{{ t('project.docs.memoryEmpty') }}</div>
            <div class="text-caption mt-1">{{ t('project.docs.memoryHint') }}</div>
          </div>
          <TransitionGroup name="m-list" tag="div" class="memory-list" @before-leave="pinLeaving">
            <v-card v-for="e in memoryEntries" :key="e.id" class="memory-card mb-2" variant="flat">
              <div class="d-flex align-start ga-3 pa-3">
                <v-icon size="16" class="c-muted mt-1">
                  {{ e.scope === 'private' ? 'mdi-account-outline' : 'mdi-source-repository' }}
                </v-icon>
                <div class="flex-grow-1">
                  <div class="memory-card__desc">{{ e.description || e.name }}</div>
                  <div v-if="e.body" class="memory-card__content">{{ e.body }}</div>
                  <!-- copy: needs product sign-off -->
                  <div class="t-meta c-muted mt-1">
                    {{ t(`project.docs.memoryType.${e.type}`) }} · {{ t(`project.docs.memoryScope.${e.scope}`) }} ·
                    {{ relTime(e.updated_at) }}
                  </div>
                </div>
                <BaseButton
                  v-if="mayDelete(e)"
                  icon="mdi-delete-outline"
                  kind="ghost"
                  size="sm"
                  class="memory-card__del"
                  :title="t('project.docs.memoryDelete')"
                  @click="removeMemory(e.id)"
                />
              </div>
            </v-card>
          </TransitionGroup>
          <MemoryChangeList
            :changes="memoryChanges"
            :names="changeNames"
            :may-restore="mayRestore"
            :restoring="restoring"
            :more="moreChanges"
            :loading-more="loadingMoreChanges"
            @restore="restoreChange"
            @more="loadOlderChanges"
          />
        </div>

        <!-- ===== 项目目标: the project's own doc panel, on a page ===== -->
        <PanelDocHost
          v-else-if="kind === 'charter' && overviewDoc"
          bare
          bar-to="#charter-doc-bar"
          class="charter-doc"
          :topic="rootTopic"
          :document="overviewDoc"
          :activity-tick="0"
          :agent-name="workspace?.agentName"
          :agent-handle="workspace?.agentHandle"
          :members="workspace?.members ?? []"
          :topic-list="workspace?.topics ?? []"
          @open-topic="(id: string, block?: string) => router.push(refRoute(projectId, id, block))"
        />
        <div v-else-if="kind === 'charter'" class="text-medium-emphasis text-body-2 py-2">
          {{ t('project.docs.noCharter') }}
        </div>

        <!-- ===== 周报集 ===== -->
        <div v-else>
          <!-- 空态说实话。以前这里写「周报由芝士定期产出」——平台既没有生成器，
               也没有任何定期的东西，那句话是句承诺而不是一句描述。现在周报真的
               由芝士写，所以要说清的是**怎么让它写**，不是它已经在写了。 -->
          <div v-if="weeklies.length === 0" class="text-medium-emphasis text-body-2 py-6 text-center">
            <div>{{ t('project.docs.weekliesEmpty') }}</div>
            <div class="text-caption mt-1">{{ t('project.docs.weekliesHint', { name: agentName }) }}</div>
            <BaseButton
              v-if="rootTopicId"
              :to="topicTo(rootTopicId)"
              kind="secondary"
              size="sm"
              class="mt-2"
              append-icon="mdi-arrow-right"
            >
              {{ t('project.docs.goToRoom') }}
            </BaseButton>
          </div>
          <!-- 一份周报是一份读的东西，不是一行导航：它有自己的窗口、自己的正文，
               还有「写在哪」。所以整卡摊开。 -->
          <div v-else class="d-flex flex-column ga-3">
            <v-card v-for="w in weeklies" :key="w.id" class="weekly-card">
              <div class="pa-4">
                <div class="d-flex align-center ga-2 mb-2">
                  <v-icon size="17" class="c-faint">mdi-calendar-week-outline</v-icon>
                  <span class="t-body" style="font-weight: 500">{{ weeklyWindow(w) }}</span>
                  <span class="t-meta">{{ t('project.docs.recordedOn', { date: fmtDate(w.created_at) }) }}</span>
                  <v-spacer />
                  <BaseButton
                    v-if="w.conversation_id"
                    :to="topicTo(w.conversation_id)"
                    kind="ghost"
                    size="sm"
                    append-icon="mdi-arrow-top-right"
                  >
                    {{ t('project.docs.fromTopic') }}
                  </BaseButton>
                </div>
                <MarkdownView class="md-content text-body-2" :source="w.content" :names="weeklyNames" />
              </div>
            </v-card>
          </div>
        </div>
      </Transition>
    </template>
  </AppPage>
</template>

<style scoped>
/* 几种文档的切换带。它以前是侧栏里几行常驻的一级导航，占着黄金位养的却是
   二级页面；收成这一条 tab 带之后，侧栏只留一行「项目文档」。 */
.docs-tabs {
  display: flex;
  align-items: center;
  gap: 16px;
  min-width: 0;
  border-bottom: 1px solid var(--line);
}
.docs-tabs__bar {
  display: flex;
  flex: 1 1 auto;
  justify-content: flex-end;
  min-width: 0;
}

/* 项目目标：编辑器整页宽、占满剩下的高度、自己滚；页签那一行仍摆在阅读宽度的那一栏里，
   切到周报集、记忆时不跳。周报集、记忆那一档走 --page-w-read（AppPage 的 prose），
   所以这里也跟着用 --page-w-read——两处对不上，切页签时那一行就会横跳一下。 */
.docs-head--page {
  box-sizing: border-box;
  width: 100%;
  max-width: calc(var(--page-w-read) + 32px);
  margin-inline: auto;
  padding: 24px 16px 8px;
}
.charter-doc {
  flex: 1 1 auto;
  min-height: 0;
}

/* 周报集: 一份周报 = 一个对象，卡片保留（描边来自全局 VCard 默认的
   flat + border=thin，没有阴影）。 */
.weekly-card {
  /* 正文里的长表格/代码块不许冲出 12px 圆角。 */
  overflow: hidden;
  /* 离屏的卡片不渲染（正文、表格、代码块都省下），但留在 DOM 里 —— Ctrl+F、
     读屏、选中都还找得到它，这是「不虚拟化」。`auto 120px` 是「窗口 + 标题 + 一段
     正文」的估计高度，只在这张卡**从未渲染过**时用来占位；`auto` 让渲染过的卡
     记住真实高度，于是常态滚动不因估计值漂。见 lib/contentVisibility。 */
  content-visibility: auto;
  contain-intrinsic-size: auto 120px;
}
</style>

<style scoped>
/* 记忆和正文一样是一篇读的长文：一条记忆是一块。离屏的那一块不渲染，但留在
   DOM 里（Ctrl+F、读屏、选中都还找得到它）。`auto` 让渲染过的卡记住真实高度，
   只对从未渲染过的那几张用估计值占位。这一页没有测量（没有翻页、没有 scrollIntoView），
   但把测量帧的关掉一并写上：`.cv-measure` 挂在滚动容器上时（AppPage 的 body），
   这一页的块按真实高度铺开 —— 见 lib/contentVisibility。 */
.memory-list {
  position: relative;
}

.memory-card {
  border: 1px solid var(--line-2);
  border-radius: var(--radius-lg);
  content-visibility: auto;
  contain-intrinsic-size: auto 72px;
}
.cv-measure .memory-card,
.cv-measure .weekly-card {
  content-visibility: visible;
}
/* 一条记忆先读它的描述（索引里读到的也是这一行），正文在下面。 */
.memory-card__desc {
  margin-bottom: 2px;
  font-size: 0.9rem;
  font-weight: 600;
  line-height: 1.55;
  color: var(--ink);
}
.memory-card__content {
  font-size: 0.9rem;
  line-height: 1.55;
  white-space: pre-wrap;
}
.memory-card__del {
  opacity: 0;
  transition: opacity var(--dur-quick) var(--ease-standard);
}
.memory-card:hover .memory-card__del {
  opacity: 1;
}
/* 窄屏这一行放不下：三个 tab 加上右边的状态和动作，状态那句「没连上」被裁成
   半截、最后一个 tab 被挤出可视区。让状态栏整条换到 tab 下面去 —— 它在那一行
   上有全宽可用，tab 也不用再让位。 */
@media (max-width: 599.98px) {
  .docs-tabs {
    flex-wrap: wrap;
    row-gap: 4px;
  }
  .docs-tabs__bar {
    flex: 0 0 100%;
  }
}
/* 没有 hover 的设备上（手机、平板）等不到它出现，所以常驻。按输入方式判断，不按
   视口宽度，和话题侧栏的行操作同一个判断。 */
@media (hover: none) {
  .memory-card__del {
    opacity: 1;
  }
}
</style>
