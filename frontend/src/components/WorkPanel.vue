<script setup lang="ts">
// 工作面板: the right-hand half of a topic — 平级 tabs, 概览 / 现场 / 改动 / 预览 /
// 例行事务. It replaces the old 「文档 + 五个按需滑出的抽屉」 (预览/Git/现场/文件/资源):
// the drawers' float/pinned duality, their own width slider and the scrim are
// gone, and 资源 is no longer a panel at all — its numbers live in the topic
// header's usage popover.
//
// This component owns exactly two things, and deliberately nothing else:
//
//   1. WHICH tab is on screen, and WHICH tabs exist at all. Everything a tab
//      renders or fetches belongs to that tab's own SFC, so the four follow-up
//      cards each edit one file.
//   2. SIGNALS — facts about a tab that have to be right while that tab is
//      CLOSED (预览 has new content; how many files 改动 would show). They are
//      here rather than in the tabs because a closed component reports nothing.
//
// The one cross-tab wire is `open-file`: a <&path> chip in the doc (or in the
// chat, via `openFile`) opens that file where it lives — its own tab in the
// free zone when it is a room file the preview can draw, a read-only tab of the
// project's code when no task worktree holds it, the 改动 tab otherwise.
//
// 桌面上（`layout` 给了）每一格是外壳布局区里的一块：页签条是布局区画的，一格可以拖到别处、
// 和对话并排；这里只把每一格的内容传送到布局区给的落点（`WorkPane`），并把每一格的名字、
// 图标、信号交给页面（`tabMeta`）。频道页和任务页「对话」那一种摆法里（`layout.blocks`）没有
// 页签条：每一格是一块，带自己的标题栏（这里往标题栏里放「返回」和名字，`WorkPaneHead`），几块能
// 同时开着。任务页上「文件」那一块一次一份文件（标题栏上的路径换文件），终端那一块一次一个终端，
// 从对话里打开的一份产出换掉上一份。频道页上打开的一份文件、文档、技能开在「文件」那一块里，
// 换掉上一份，「返回」回到文件的列表；打开的一件任务是一块，标题栏里是它自己的页头。
// 手机上、平板的浮层里、频道里打开的一件任务里，这一栏自己画页签条，一次一格。
//
// 页签分两段。固定区（概览 / 现场 / 改动 / 预览 / 例行事务）不能关，位置记忆来自这里。自由区是
// 读者自己打开的那几份文件，可以关——变化是他自己做的，所以不算「页签自己出现和
// 消失」。单击打开的那一格是临时的，下一次打开会换掉它；双击就固定下来。不这样的
// 话，聊一小时能攒出二十个页签。
import type { ConversationFile, ConversationFiles } from '../composables/useConversationFiles'
import type { OpenFileTab } from '../composables/useTopicMemory'
import type { AgentControlState, Block, ProjectMemberRow, Topic } from '../cx_types'
import type { DocReviewRequest, OpenedDocument } from '../lib/docReview'
import type { MemberActivityLine } from '../lib/memberActivity'
import type { NavTarget } from '../lib/navTarget'
import type { PreviewLocate, SubmitPreviewQuestion } from '../lib/previewQuestion'
import type { TaskState } from '../lib/taskState'
import type { CardPhase } from '../lib/topicState'
import type { LayoutPanelSignal } from './layout-area'
import type { TabDef, TabKey } from './panels/panelTabList'
import type PanelDocHostComponent from './work/PanelDocHost.vue'
import type { WorkLayout, WorkTabMeta } from './work/workLayout'

import { computed, defineAsyncComponent, nextTick, reactive, ref, useId, useSlots, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { avatarColor } from '@/utils/avatar'

import { provideAcceptCard } from '../composables/useAcceptCard'
import { useFollowEdits } from '../composables/useFollowEdits'
import { usePanelChanges } from '../composables/usePanelChanges'
import { useRoomFileProbe } from '../composables/useRoomFileProbe'
import { useTaskFiles } from '../composables/useTaskFiles'
import { useTaskFileTree } from '../composables/useTaskFileTree'
import { useTaskLanguage } from '../composables/useTaskLanguage'
import { useTaskSearch } from '../composables/useTaskSearch'
import { useTaskTerminals } from '../composables/useTaskTerminals'
import { useTopicMemory } from '../composables/useTopicMemory'
import { useTopicWorkSummary } from '../composables/useTopicWorkSummary'
import { fileIcon, previewCanShowInRoom } from '../lib/fileKind'
import { whenIdle } from '../lib/idle'
import { tabFile } from '../lib/viewingContext'
import { withViewTransition } from '../lib/viewTransition'

import BaseButton from './base/BaseButton.vue'
import ConfirmDialog from './base/ConfirmDialog.vue'
import CommittedCopyMark from './common/CommittedCopyMark.vue'
import ErrorBoundary from './common/ErrorBoundary.vue'
import DocumentActions from './library/DocumentActions.vue'
// 这一屏有哪几格（共用表 + 只有产品有的那几格，按频道 / 任务 / 打开的任务挑）。
import { roomTabs, TERMINAL_TAB } from './panels/panelTabList'
import PanelTabs, { type PanelTab } from './panels/PanelTabs.vue'
import { confirmAnnotationDiscard } from './panels/preview/annotationDiscard'
import { usePreviewPointer } from './panels/preview/usePreviewPointer'
import TaskNavigator, { type NavigatorView } from './panels/TaskNavigator.vue'
import RoomFilesPanelHost from './room/RoomFilesPanelHost.vue'
import RoutinePanelHost from './routine/RoutinePanelHost.vue'
import DeliveryReviewHead from './work/DeliveryReviewHead.vue'
import EditorPart, { type EditorTab } from './work/EditorPart.vue'
import { diffKey, diffPath, FILE_TABS, paneOfCentre, useEditorTabs } from './work/editorTabs'
import FollowButton from './work/FollowButton.vue'
import PanelChangesHost from './work/PanelChangesHost.vue'
import PanelPreviewHost from './work/PanelPreviewHost.vue'
import PanelSiteHost from './work/PanelSiteHost.vue'
import TaskFilePicker from './work/TaskFilePicker.vue'
import TaskFilesHost from './work/TaskFilesHost.vue'
import TerminalHost from './work/TerminalHost.vue'
import { EDITOR_BOTTOM, EDITOR_CENTRE, editorCellOf, NAVIGATOR, TERMINAL_BLOCK, workPaneId } from './work/workLayout'
import WorkPane from './work/WorkPane.vue'
import WorkPaneHead from './work/WorkPaneHead.vue'
import ProjectFileTab from './ProjectFileTab.vue'
import TopicAcceptCard from './TopicAcceptCard.vue'

import { useCommands } from '@/commands'
import { t } from '@/i18n'
import { queryClient } from '@/query/client'
import { keys } from '@/query/keys'
import { heldPreview, openRoomTasksQuery } from '@/query/room'

// 文档编辑器那一格（`PanelDocHost` 连着 tiptap + prosemirror + 文档 schema，压缩后约
// 1.1 MB）跟着这一屏的打开一起下来过：这一栏是 `TopicView` 静态引入的，而它把那一坨
// 静态引入进来，于是每个房间的首屏都背着一份点开文档才用得上的编辑器。文档那一格只有
// 真开了文档、`mounted` 里才有它，所以按需取就够了。
const PanelDocHost = defineAsyncComponent(() => import('./work/PanelDocHost.vue'))

const props = withDefaults(
  defineProps<{
    topic: Topic | null
    // 画的是这个房间里的一个任务：现场、改动、预览都是这个任务的，总览由 `overview`
    // 插槽填（任务的实况文档），没有「例行事务」。
    taskId?: string | null
    // 任务页上，改动只读（不是负责人，或任务已关）。
    taskReadOnly?: boolean
    // 我能不能在预览里的文件上写评论（频道、项目没归档，角色有「评论」）。页面按项目权限
    // 算好递下来；这一栏自己还会把归档的频道算进去，漏传也不会在归档频道里放开。
    canComment?: boolean
    // 这件任务有没有自己的分支。没有的（还没有电脑打开过它）没有工作区，「改动」那一格
    // 打不开它，文件就是项目现在的样子。
    taskHasBranch?: boolean
    submitQuestion?: SubmitPreviewQuestion
    /** 私下问个人芝士：页面递下来的能力（同 `submitQuestion`）。 */
    askPersonal?: (message: string) => void
    // Bumped by the parent on AI activity (turn-done / a platform resource the
    // turn changed) so 文档 reloads the doc 芝士 just wrote. See TopicView
    // activityTick.
    activityTick: number
    // 芝士 正在这个话题里干活 —— tab 栏据此给「现场」加一个跳动的点。
    working?: boolean
    // 会话状态的最近一帧，一路透传给现场那格的会话详情。
    agentControl?: AgentControlState | null
    // 正在跑的轮次各自的开始时间（毫秒），一路透传给现场那格：哪一组还在进行。
    siteTurns?: Record<string, number>
    // Project topics: 文档 resolves <#id> chips with it.
    topicList?: Topic[]
    // Which tab the URL asks for (`?tab=`). The address is the page's business,
    // so TopicView owns it and this component only reports its own moves — that
    // keeps the panel mountable without a router, which is how its four suites
    // exercise it. An unknown or absent value leaves the choice here.
    tab?: string
    // 一句话里那个规则名字链接（`?routine=`）指名的那一条：切到「例行事务」那一格之
    // 后，那一格选中它、展开它、滚到它跟前。地址同样是 TopicView 的，这一栏只往下传。
    routineId?: string | null
    // 采纳卡处在哪一段（还没答 = undefined）。Only used, with `working`, to pick
    // which tab a topic OPENS on, and only when the address named none — after
    // that it is the reader's choice.
    cardPhase?: CardPhase
    // 手机上对话不是左边那一栏，是这条 tab 栏的第一格——一屏放不下两栏，而这两
    // 样东西本来就是平级的。开着它的时候 `chat` 插槽就是这一格的内容。
    withChat?: boolean
    // 平板横放（960–1180）：这一档里房间只画对话，面板是一只按需拉起的浮层。进房间时
    // 自动挑中的那一格（芝士在干活 → 现场，卡等你验收 → 改动）留在面板里当「你打开时
    // 看哪一格」，但不写地址、也不把浮层拉起来——那是「你打开它」，不是「有人打开了
    // 这一格」。宽档里面板常驻、手机上又是另一套（`withChat`），都不经过这里。
    compact?: boolean
    // 房间名册 handle → 名字。现场那一格用它给每一行署名。一路透传：漏掉它不
    // 报错，只是那一格里写的是 handle。
    memberNames?: Record<string, string>
    /** 项目 AI 队友的名字（项目可以给它改名），提示和空态里用它，不写死「芝士」。 */
    agentName?: string
    /** 项目 AI 队友的 handle：文档评论里「问…」点的是它。 */
    agentHandle?: string | null
    /** 项目名册：文档里 @ 得到的人。 */
    members?: ProjectMemberRow[]
    // 此刻谁在这个房间里忙（对话栏从 socket 上学来）。现场那一格画其中在干活的队友。
    activity?: MemberActivityLine[]
    // 「支线」那一格里有我没读过的回复：页签上挂一个点。
    threadsNew?: boolean
    // 在频道里打开的一件任务（`taskId` 是它）：它的对话、改动、预览三格，开在对话上。采纳卡是这一栏自己的一份（页面上那一份是频道的），页头、「改动」页顶部和
    // 底部那一条读的都是它；这一版决定过了，「改动」只读。页签不进地址，也不进命令面板：
    // 频道页上那一栏工作面板还在，地址和命令是它的。
    review?: boolean
    // 审阅时页头那一行（桌面）：任务名、第几版、退回 / 采纳、打开任务，决定在页头上做，
    // 底部那一条只在写退回理由时出现。不给（手机，页头在顶栏里）时决定在底部那一条上。
    reviewHead?: { heading: string; version: number | null; state?: TaskState | null } | null
    // 审阅时页头那一行画到别处：频道页上这件任务那一格的标题栏里（排在「返回」后面）。null 是
    // 那个落点还没有，先不画；不给就画在这一栏顶上。
    headTarget?: HTMLElement | null
    // 审阅的那件任务又交了一版（页面在频道里看到了那一行）：变一下，这一栏的卡重读。
    reviewReload?: number
    // 主线上按了「退回」：每按一次是一个新的记号，这一栏打开写退回理由的那一块（和页头上的
    // 「退回」同一处）。没按是 null。
    askReturn?: string | null
    // 频道里打开的几件任务：固定区右边一件一格能关的页签，写着任务名，内容由页面从
    // `#delivery` 插槽（带着 `id`）递进来；`dot` 是它的交付到了、还没人点开过。
    deliveries?: { id: string; title: string; dot?: boolean }[]
    // 桌面：每一格是外壳布局区里的一块（见文件头）。不给就自己排页签。
    layout?: WorkLayout | null
    // 频道页「支线」那一块此刻显示的是一条支线（不是列表）：标题栏里名字那一段留给它的页头。
    threadOpen?: boolean
    // 这段对话的文件（页面读的那一份，概览里也列着）：「文件」那一格不再自己读一遍。
    roomFiles?: ConversationFiles | null
  }>(),
  {
    taskId: null,
    taskReadOnly: false,
    canComment: true,
    taskHasBranch: true,
    submitQuestion: undefined,
    askPersonal: undefined,
    working: false,
    agentControl: null,
    siteTurns: () => ({}),
    topicList: () => [],
    memberNames: () => ({}),
    tab: undefined,
    routineId: null,
    cardPhase: undefined,
    withChat: false,
    compact: false,
    agentName: () => t('work.room.defaultAgentName'),
    agentHandle: null,
    members: () => [],
    activity: () => [],
    review: false,
    reviewHead: null,
    headTarget: undefined,
    reviewReload: 0,
    askReturn: null,
    deliveries: () => [],
    layout: null,
    threadOpen: false,
    roomFiles: null,
  }
)
// 审阅时这一栏的采纳卡（见 `review`）。一栏一份，换一件任务就换一栏（页面按任务给 key）。
const reviewCard = props.review
  ? provideAcceptCard({
      get topicId() {
        return props.topic?.id ?? ''
      },
      get topicStatus() {
        return props.topic?.status ?? ''
      },
      get taskId() {
        return props.taskId
      },
      get projectId() {
        return props.topic?.project_id ?? null
      },
    })
  : null
watch(
  () => props.reviewReload,
  () => void reviewCard?.reload()
)
// 「改动」只读：任务页上由页面说（不是负责人、任务关了）；审阅时这一版决定过了也只读。
const changesReadOnly = computed(
  () =>
    props.topic?.status === 'archived' ||
    props.taskReadOnly ||
    (!!reviewCard && reviewCard.loaded.value && !reviewCard.pendingCard.value)
)
// 人自己的终端（每一格是一个 shell）：桌面上的任务页才有（布局区里才有「+」），审阅时、任务关了没有。
// 有哪几个 shell 是那台电脑说的：打开任务时问一次（`useTaskTerminals`），一格一个。
const TERMINAL_KEY = 'terminal:'
const offersTerminals = computed(() => !!props.taskId && !!props.layout && !props.review && !changesReadOnly.value)
const terminals = useTaskTerminals(
  () => props.taskId ?? null,
  () => offersTerminals.value
)
// 审阅时底部那一条：没有页头（手机）时一直在；有页头时只在写退回理由的那一会儿在。开着
// 对话那一种看法时不在：对话自己的输入框上面就挂着同一条。
const reviewDock = computed(
  () =>
    !!reviewCard &&
    (props.reviewHead ? !!reviewCard.pendingCard.value && reviewCard.showRejectInput.value : active.value !== 'chat')
)

const slots = useSlots()
const emit = defineEmits<{
  /** `blockId`：要定位到的那条消息（「被引用」里点的一条对话）。 */
  (e: 'open-topic', topicId: string, blockId?: string): void
  (e: 'open-card', taskId: string): void
  (e: 'mention-click', handle: string): void
  (e: 'update:tab', key: string): void
  (e: 'viewing', path: string | null): void
  // 预览面板里读者指着文档说的那一句，交给拿着对话的那一层；图上画过东西时
  // 随行带那张合成图。
  (e: 'locate', payload: PreviewLocate): void
  // 自由区里的文档被挪到别处：去它的新地址（地址是页面的事，见 `tab`）。
  (e: 'navigate', to: NavTarget): void
  // 一格任务页签的 ×：页面把那件任务拿掉。正看着它时，这一栏自己去旁边那一格或来处。
  (e: 'close-delivery', taskId: string): void
  // 主线上要的那次「退回」已经在这一栏开出来了。
  (e: 'return-asked'): void
  // 「对话」那一种摆法里一块标题栏上的「在编辑器里打开」：页面换到编辑器，`key` 是要翻到的那一格。
  (e: 'open-editor', key?: string): void
  // 编辑器里下面那一块（终端、现场）右上角的「收起」。
  (e: 'hide-bottom'): void
}>()

// 主线上按了「退回」：卡读回来、还在等人审阅时，打开写退回理由的那一块。按一次开一次。
let returnAsked: string | null = null
watch(
  [() => props.askReturn, () => reviewCard?.loaded.value],
  ([asked, loaded]) => {
    if (!reviewCard || !loaded || !asked || asked === returnAsked) return
    returnAsked = asked
    if (reviewCard.pendingCard.value) reviewCard.showRejectInput.value = true
    // 用过了：这一栏换掉、重开时不再弹一次。
    emit('return-asked')
  },
  { immediate: true }
)

// 有哪几格、各叫什么、挂哪个图标在 `panels/panelTabList.ts`：文档里的演示照着
// 同一份表画这条栏，一个名字只有一个出处。
// 地址没指定、阶段也没话说的时候落在哪一格：手机上是对话（你进话题多半是来说话
// 的），桌面上对话就在旁边那一栏，所以是总览。
// 在频道里打开一件任务（审阅那一栏）落在这件任务的对话上：任务是一条支线，先看说了什么。
const defaultTab = computed<TabKey>(() => (props.review || props.withChat ? 'chat' : 'overview'))

// 预览里的文件评论能不能写：归档的频道不收评论（和改动那一格的只读同一个判据），其余
// 听页面按项目权限算的那一句。
const previewCanComment = computed(() => props.topic?.status !== 'archived' && props.canComment)
// 旧地址还带着 ?tab=doc / ?tab=tasks —— 两个 tab 都并进概览了，所以它们指的就是
// 概览。链接不该因为我们合并了界面而失效。
const TAB_ALIASES: Record<string, TabKey> = { doc: 'overview', tasks: 'overview' }
// ---- 自由区 ----
// 一份文件一个页签，键是 `file:<路径>`，地址里的 `?tab=` 用的也是它——「你看一下
// 这份报告」得是一条能发出去的链接。
const FILE_TAB = 'file:'
// 自由区里的资料库文档，路径写成 `doc:<编号>`：和文件同一排页签，打开的是文档。
const DOC_TAB = 'doc:'
// AI 队友提议的一项技能，路径写成 `skill:<编号>`：读完就地决定存不存。内容由页面从插槽
// 递进来（`#skill`），面板自己不取数。
const SKILL_TAB = 'skill:'
// 任务工作副本里的一份文件，在「文件」那一格旁边单开一格，路径写成 `work:<路径>`：一格一份文件。
const WORK_TAB = 'work:'
function fileKey(path: string): string {
  return FILE_TAB + path
}
const openFiles = ref<OpenFileTab[]>([])
// 自由区属于房间：切去别的房间再回来，开着的那几份还在。只记在这一次会话里。
const { filesByTopic } = useTopicMemory()
// 自由区那一格是从来处开出来的，关掉最后一份时回到来处——你点开这份文件之前在做的
// 那件事（手机上是对话），比总览更像你要回去的地方。连着开几份只记第一次：回到来处
// 说的是回到你离开的固定页签，不是退回上一份文件（那是旁边那一格的事）。
const fileOrigin = ref<string | null>(null)
function noteFileOrigin() {
  if (!active.value.startsWith(FILE_TAB)) fileOrigin.value = active.value
}

// ---- 交付那一格 ----
// 固定区右边那一格能关的页签（见 `delivery`）。关掉时回到打开它之前那一格，和自由区关掉
// 最后一份回到来处是同一个道理；直接从链接打开、没有来处时回到兜底那一格。
const DELIVERY_PREFIX = 'delivery:'
const deliveryKey = (id: string) => DELIVERY_PREFIX + id
const isDelivery = (key: string | undefined) => !!key?.startsWith(DELIVERY_PREFIX)
const deliveryOrigin = ref<string | null>(null)

// 任务页「对话」那一种摆法和频道页：一样一块，几块能同时开着（`WorkLayout.blocks`）。
const blocks = computed(() => !!props.layout?.blocks)
// 频道页上的那一种：打开的文件在「文件」那一块里，返回回到文件的列表。
const channelBlocks = computed(() => blocks.value && !props.taskId)
// 任务页的编辑器那一种摆法：中间、下面两块各是一排页签（`editorTabs`），左栏单独一栏。
const editorForm = computed(() => !!props.layout?.editor)
const editorTabs = useEditorTabs(() => props.taskId)
/** 打开着几份文件（任务文件那一份在下面才有，这里先记一个数）。 */
const openFileCount = ref(0)
/** 中间那一排此刻翻到的：记着的是打开的文件、而一份都没开着时，翻到别的里最后打开的那一个。 */
const centreShown = computed(() => {
  const centre = editorTabs.centre.value
  const extra = editorTabs.extra.value
  return centre === FILE_TABS && !openFileCount.value && extra.length ? extra[extra.length - 1]! : centre
})
/** 编辑器里中间那一排翻到的那个页签显示的是哪一格。 */
const centrePane = computed(() => paneOfCentre(centreShown.value))
/** 下面那一排此刻翻到的：记着的那个终端已经不在（或还没读到）时是最后开的那个终端，没有就是现场。 */
const bottomShown = computed(() => {
  const want = editorTabs.bottom.value
  const ids = terminalIds.value
  if (want === 'site' || (want.startsWith('terminal:') && ids.includes(want.slice('terminal:'.length)))) return want
  return ids.length ? `terminal:${ids[ids.length - 1]}` : 'site'
})
/** 这件任务开着的终端（下面才读到，这里先记着）。 */
const terminalIds = ref<string[]>([])
/** 中间、下面那两块里放内容的地方（`EditorPart` 画好了交出来）。 */
const centreBody = ref<HTMLElement | null>(null)
const bottomBody = ref<HTMLElement | null>(null)

const active = ref<string>(defaultTab.value)
/** The URL's answer, if it names a tab that exists (or one that used to). */
function tabFromUrl(): string | null {
  const asked = props.tab
  if (!asked) return null
  if (isDelivery(asked)) return props.deliveries.some((d) => deliveryKey(d.id) === asked) ? asked : null
  if (asked.startsWith(FILE_TAB) && asked.length > FILE_TAB.length) return asked
  if (tabs.value.some((t) => t.key === asked)) return asked as TabKey
  return TAB_ALIASES[asked] ?? null
}
/** 地址点名了自由区的一份文件，而它还没开着：照着地址开出来（临时位）。 */
function ensureFileFromUrl(key: string | null) {
  if (!key?.startsWith(FILE_TAB)) return
  const path = key.slice(FILE_TAB.length)
  if (openFiles.value.some((f) => f.path === path)) return
  // 资料库文档的页签：名字等它自己读到了再补上。
  if (path.startsWith(DOC_TAB)) placeFile(path, { id: path.slice(DOC_TAB.length), title: '' })
  else if (path.startsWith(SKILL_TAB))
    placeFile(path, undefined, undefined, { id: path.slice(SKILL_TAB.length), title: '' })
  else placeFile(path)
}

// 窄屏上这条栏会横向滚动，所以「哪一格是选中的」和「你看得见哪一格」不再是同一
// 件事：阶段自动选中的那一格（比如开工时的现场）可能整个在屏幕外，屏幕上什么都
// 没发生。把选中那一格带回视野、以及那条下边线的量法，都在 `PanelTabs` 里——它
// 是这条栏的组件，产品页和文档里的演示共用它。

// Every move the panel makes goes through here, so the address always says what
// is on screen — 「你来看一眼这个 diff」的链接成立的前提就是这个。
//
// 换页签会离开图片那格，图上没发出去的标注就跟着没了，所以先问一句（确认不了就
// 留在原地）。切工具不算——那件小事不经过这里。
//
// `guard: false` 是给「不是用户主动离开图」的入口用的：`pulse` / `highlightTurn` /
// `reviewDoc` 是聊天里点「查看改动 / 看这一轮」掀开总览，图那格用 `v-show` 留着、笔画
// 不会丢——拦住它们只会平白弹一次框，再把这次点击变成一次没落地的空操作。
//
// 返回「到底切没切」：调用方要接着在目标那一格上做事（开文件）时，被拦下就得当场
// 放弃，不能拿着旧的引用假装做过了。
//
// `announce: false` 是「换这一格，但别告诉地址」：平板横放里进房间时自动挑中的那一格
// 就是这样——它只是「你打开面板时看哪一格」，写进地址等于把浮层也拉起来了，而那一刻
// 并没有人打开它。（宽档、手机上都用默认的 announce —— 那里地址本来就该跟着走。）
//
// 编辑器那一种摆法里，要看的那一样成为中间或下面那一排里的一个页签（`placeInEditor`），地址不跟着
// 写：编辑器开着哪几个页签是它自己记着的（`editorTabs`），不是 `?tab=`。
async function setTab(key: string, opts: { guard?: boolean; announce?: boolean } = {}): Promise<boolean> {
  if (key !== active.value && opts.guard !== false && !(await confirmAnnotationDiscard())) return false
  settled.value = true
  if (editorForm.value) key = placeInEditor(key)
  // Asked again for the tab already chosen: its cell may be folded, hidden behind a
  // maximized one or showing another tab, so the layout is asked again. A change of tab
  // reaches the layout through the watch below.
  if (key === active.value) props.layout?.show(key)
  active.value = key
  if (key === 'changes') markChangesSeen()
  if (opts.announce !== false && !editorForm.value) emit('update:tab', key)
  return true
}

// 桌面上每一格是布局区里的一块：此刻在看哪一格，不管是谁定的（地址、点了页签、关掉一格后
// 回到来处、规则的链接），布局区都把它翻到它那一格的前面，收着的那一格展开。
watch(active, (key) => props.layout?.show(key))

// 人点了一格页签：宽屏上内容区淡入淡出一下（lib/viewTransition.ts；窄屏走上面的
// tabpane-in）。确认「放弃没发的批注」要在过渡之前问完，过渡里不能等人。
async function selectTab(key: string) {
  if (key === active.value) return
  if (!(await confirmAnnotationDiscard())) return
  withViewTransition(() => setTab(key, { guard: false }))
}

// ---- 开在哪个 tab 上 (规则 3) ----
// Opening a topic is the one moment choosing a tab is not snatching the view,
// so it is the one moment the panel gets to choose: 芝士 干着活的时候你多半是来
// 看它在干什么的，卡等你验收的时候你是来看它干了什么的。
//
// `settled` is what keeps it to that moment. The card's phase arrives asynchronously —
// the accept card has to load before anyone knows a card is pending, and until
// it has the prop is undefined rather than 「没有卡」 — so this cannot run when the
// topic opens. It runs on the first phase this topic reports, and never again
// (another topic gets its own panel).
const settled = ref(false)

// 只挑有东西可看的那一格：挑中一格空的，人一进房间看到的就是一句「暂无」——
// 待验收的房间没有改动文件（比如项目还没接仓库）时，原来就落在一块报错上。
function openingTab(card: CardPhase): TabKey {
  if (!props.taskId) return defaultTab.value
  if (props.working) return 'site'
  if (card && hasContent('changes')) return 'changes'
  return defaultTab.value
}

// Back / forward, or someone pasting a link into the open topic. 手机上对话那一格
// 的地址可以不带 `?tab=`（刚进房间时就是这样），退回到它时也得回到对话。
watch(
  () => props.tab,
  () => {
    const asked = tabFromUrl() ?? (props.withChat ? defaultTab.value : null)
    ensureFileFromUrl(asked)
    // 编辑器里地址点名的一样（贴进来的链接、「审阅」）成为中间或下面那一排里的一个页签。
    if (asked && editorForm.value) void setTab(asked, { guard: false })
    else if (asked && asked !== active.value) active.value = asked
    // 地址又点名了此刻在看的那一格（关掉它那一块之后再点「查看改动」）：它那一块再打开。
    else if (asked && blocks.value) props.layout?.show(asked)
  }
)

// 地址里点名了某条规则（`?routine=`）：那一格得先开着，才轮得到它自己去选中。地址一
// 般连 `tab=routines` 一起带，这里兜的是只剩 `routine` 的链接——不用问人、也不丢东西。
watch(
  () => props.routineId,
  (id) => {
    // 任务页上没有这一格：走错门就别硬切。
    if (id && !props.taskId && active.value !== 'routines') active.value = 'routines'
  },
  { immediate: true }
)

// A tab mounts the first time it is selected and then stays mounted — which is
// what the drawer effectively did with its state (openPath, expanded folders,
// the transcript all survived a close/open). 文档 is mounted from the start
// because it is the default tab and its editor is expensive to rebuild.
const mounted = ref<Set<string>>(new Set<string>([active.value]))
function show(k: string) {
  if (!mounted.value.has(k)) mounted.value = new Set(mounted.value).add(k)
}
watch(active, show)
/**
 * 此刻在屏幕上的那几格。编辑器里中间、下面两块各显示它那一排翻到的那一格（`editorTabs`），
 * 布局区只知道那两块。
 */
const visibleKeys = computed<ReadonlySet<string>>(() => {
  const cells = props.layout?.visible ?? new Set<string>()
  if (!editorForm.value) return cells
  const keys = new Set([...cells].filter((key) => key !== EDITOR_CENTRE && key !== EDITOR_BOTTOM))
  if (cells.has(EDITOR_CENTRE)) keys.add(centrePane.value)
  if (cells.has(EDITOR_BOTTOM)) keys.add(bottomShown.value)
  return keys
})
/** 这一格此刻看得见：布局区里看它那一格，自己排页签时看是不是选中的那一格。 */
function shown(key: string): boolean {
  return props.layout ? visibleKeys.value.has(key) : active.value === key
}
/**
 * 对话看不见时（它那一格被放大的格子盖住、或收着）采纳那一条贴在哪一格底下：读者此刻在看的那一格。
 * 页面给 `dock` 插槽才有。
 */
const docked = computed(() => (props.layout && slots.dock && shown(active.value) ? active.value : null))

/** 布局区给这一格的落点；自己排页签时没有。编辑器里中间、下面那两块的是它那一排下面那一块。 */
function target(key: string): HTMLElement | undefined {
  if (editorForm.value) {
    const cell = editorCellOf(key)
    if (cell === EDITOR_CENTRE) return centreBody.value ?? undefined
    if (cell === EDITOR_BOTTOM) return bottomBody.value ?? undefined
  }
  return props.layout?.outlet(key)
}
watch(active, (now, before) => {
  if (isDelivery(now) && !isDelivery(before)) deliveryOrigin.value = before
})

// ---- 手机上换页签时内容从哪边进来 ----
// 一屏只有一格，换页签时新的那一格从它页签所在的方向挪进来（右边的页签从右边来），
// 人看得出自己是往哪边走了。动的只是进来的那一格的外层：各格一直挂着（对话的滚动
// 位置、键盘弹起时的贴底都在里面），不为了演一下重建。桌面上两栏并排，不演。
const tabOrder = computed(() => [
  ...tabs.value.map((tab) => tab.key as string),
  ...props.deliveries.map((d) => deliveryKey(d.id)),
  ...openFiles.value.map((f) => fileKey(f.path)),
])
const entering = ref<{ key: string; from: 'left' | 'right' } | null>(null)
watch(active, (now, before) => {
  if (!props.withChat) return
  const order = tabOrder.value
  entering.value = { key: now, from: order.indexOf(now) < order.indexOf(before) ? 'left' : 'right' }
})
function enterClass(key: string) {
  const e = entering.value
  return e?.key === key ? `tabpane-in tabpane-in--${e.from}` : undefined
}

const codeRef = ref<InstanceType<typeof TaskFilesHost> | null>(null)

const topicId = computed(() => props.topic?.id ?? null)
// 这一面板读的那段对话：任务页上是任务，否则是房间自己。
const conversationId = computed(() => props.taskId ?? topicId.value)
const projectId = computed(() => props.topic?.project_id ?? null)

// A turn just ended: that is the moment 芝士's commits, its working tree and
// whatever it pointed the preview at actually changed. One tick, so each tab
// decides for itself what to re-fetch — no tab needs to watch `working`.
const refreshTick = ref(0)
watch(
  () => props.working,
  (now, before) => {
    if (!before || now) return
    refreshTick.value += 1
    // 预览和改动只有任务有（见 CHANNEL_TABS）。
    if (props.taskId) {
      void pollPreviewPointer()
      void pollWorkSummary()
    }
    // 一轮里派出去的活，收工那一刻就该出现在 任务 那一格上。
    pollThreads()
  }
)

// ---- 「有新内容」 on the 预览 tab ----
// 芝士摆出来的东西不是一条消息，是一个指针（它指着这个房间此刻该看的那一份），而摆出
// 来时「预览」那一格多半没开着——所以这颗点、它问的指针、和那圈兜底轮询是一件事，都
// 在 `panels/preview/usePreviewPointer` 里。这里只要那几个名字。
const {
  path: previewPath,
  latest: previewLatest,
  hasNew: previewHasNew,
  markSeen: markPreviewSeen,
  poll: pollPreviewPointer,
  previewShown,
} = usePreviewPointer({
  conversationId,
  active,
  refreshTick,
  // 预览和改动只有任务有（见 CHANNEL_TABS）：频道没有电脑在它名下干活。
  taskScoped: computed(() => !!props.taskId),
})

// 此刻面板上开着哪一份文件（撰写框上「芝士会看到你在看什么」那一行读它）。
watch(
  () =>
    active.value === 'preview'
      ? previewPath.value
      : tabFile(active.value, FILE_TAB, DOC_TAB)?.replace(new RegExp(`^${WORK_TAB}`), '') ?? null,
  (path) => emit('viewing', path),
  { immediate: true }
)

// ---- 这一格此刻有没有东西 ----
// 四格永远都在、位置不变：人记得住「改动在第三格」，一格时有时无的 tab 栏两次打开
// 可能不一样长。没东西的那一格字变浅，点进去是它自己的「暂无」。这里只回答有没有，
// 给字的深浅用，也给「开在哪一格」用——那一刻不该挑一格空的。
//
// 这份摘要（取数、「有没有新改动」、换话题清不清空）在
// `composables/useTopicWorkSummary.ts` 那一层：组件不直接碰 API 层。
const {
  summary,
  loaded: summaryLoaded,
  hasNew: changesHasNew,
  markSeen: markChangesSeen,
  poll: readWorkSummary,
} = useTopicWorkSummary({ topicId: conversationId, projectId })

async function pollWorkSummary(opts: { seen?: boolean } = {}) {
  // A failed poll is not a state: what the tabs show stays as it was. It still
  // counts as an answer for 「开在哪一格」, which then stays on the default tab
  // rather than waiting on a summary that may never come.
  if (!(await readWorkSummary())) return
  // Arriving at a topic that already had changes is not news, exactly as it is
  // not news for the preview — the hint means 「这一轮干出来的」.
  if (opts.seen || active.value === 'changes') markChangesSeen()
}

// ---- 这个房间派出去了几件活 ----
// A signal, so 总览 can carry its count while closed and can stay out of the way
// of a room that never dispatched anything.
// 只取开着的活本身，不带对话：这里只是为了数一数有几条开着。和频道概览读同一份，
// 切回房间时上次那个数先在。
const openTasksRead = useQuery(
  computed(() => ({ ...openRoomTasksQuery(topicId.value ?? ''), enabled: !!topicId.value && !props.taskId })),
  queryClient
)
// 任务页上答 0（`threads` 是 `signalFor` 和 `tabTitle` 的唯一出处）：这一份属于房间，
// 不属于画在它里面的任务，而它会漏进来——这一格和频道概览读同一份缓存，`enabled` 挡不住。
const threads = computed<{ open: number }>(() => ({
  open: props.taskId ? 0 : (openTasksRead.data.value?.data ?? []).filter((r) => r.status === 'open').length,
}))

function pollThreads() {
  const roomId = props.topic?.id
  if (!roomId || props.taskId) return
  void queryClient.invalidateQueries({ queryKey: keys.roomTasks(roomId) })
}

function hasContent(key: TabKey): boolean {
  if (key === 'chat' || key === 'overview' || key === 'threads' || key === 'files' || key === 'code') return true
  // 「例行事务」也是永远有得看的一格：没有例行事务时它写的是「暂无例行事务，点新建」——
  // 那一格自己是让人动手建一条的地方，不是一个「暂无」。数有几条要现问后端，而这一格
  // 关着的时候不该为此多打一个请求。
  if (key === 'routines') return true
  // 改动属于**树**：一棵树 = 一个分支 = 一个 PR = 一批活，所以这份 diff 是这个
  // 房间当前这一批一起写出来的。
  if (key === 'changes') return summary.value.changedFiles.length > 0
  // 现场 is where 芝士 works: it has something once the room has run, and from the
  // first moment of the first turn (before the session id is captured).
  if (key === 'site') return summary.value.hasRun || props.working
  return !!previewLatest.value
}

const tabs = computed(() => roomTabs({ withChat: props.withChat, review: props.review, task: !!props.taskId }))
// 命令面板里「切到总览」这样的操作：页签有哪几格，这里说了算。
useCommands(() =>
  (props.review ? [] : tabs.value).map((tab) => ({
    id: `room.tab.${tab.key}`,
    title: t('navigation.palette.showTab', { tab: tab.label }),
    icon: tab.icon,
    run: () => setTab(tab.key),
  }))
)

// ---- 任务的文件和改动：这一栏拿着，几格都从这里读 ----
// 「文件」那一格（打开的文件和编辑器）、编辑器那一种摆法里左边那一栏（同一棵树、同一份改动清单）
// 和「改动」那一格读的是同一份：在一种摆法里打开的文件，换到另一种还是那一份（同一个编辑器、
// 同一份撤销记录），在左栏点一份改动，中间的「改动」就翻到它。单开在旁边的一份文件
// （`work:`）不在此列，那一格自己拿着自己那一份。
const navigatorView = ref<NavigatorView>('files')
const taskFiles = useTaskFiles({
  projectId: () => projectId.value,
  taskId: () => props.taskId,
  readOnly: () => changesReadOnly.value,
  active: () => shown('code') || shown(NAVIGATOR),
  refreshTick: () => refreshTick.value,
})
const taskTree = useTaskFileTree(taskFiles)

// 跟随：AI 队友改文件时，编辑器跟到它在改的那份、看着改动一个字一个字写出来（`useFollowEdits`）。
// 一处改动落到磁盘上，正开着的那份就重读，跟不跟随都一样；读者在编辑器里点、敲、滚，就不再跟随。
const canFollow = computed(() => !!props.taskId && !props.review && !changesReadOnly.value)
const follow = useFollowEdits({
  listed: () => taskFiles.files.value.map((file) => file.path),
  landed: (file) => {
    if (taskFiles.openPath.value === file && !taskFiles.held.value && !taskFiles.saving.value) {
      void taskFiles.open(file)
    }
  },
})
watch(
  () => props.taskId,
  () => follow.reset()
)
watch(canFollow, (allowed) => {
  if (!allowed) follow.stop()
})
/** 跟随时要看的那一份：换到「文件」那一格，打开它。 */
async function showFollowed(file: string) {
  if (!shown('code') && !(await setTab('code', { guard: false }))) return
  if (taskFiles.openPath.value !== file) await taskFiles.open(file)
}
watch(
  () => (follow.following.value ? follow.current.value?.file ?? null : null),
  (file) => file && void showFollowed(file)
)
const followAgentName = computed(() => {
  const handle = follow.current.value?.agent
  return (handle && props.memberNames[handle]) || props.agentName
})
const canFollowCentre = computed(() => canFollow.value && !centreShown.value.startsWith(FILE_TAB))
const agentEdit = computed(() => {
  const edit = follow.current.value
  if (!edit) return null
  return {
    file: edit.file,
    mark: {
      name: followAgentName.value,
      color: avatarColor(edit.agent),
      old: edit.old,
      oldPending: edit.oldPending,
      text: edit.text,
      state: edit.state === 'landed' ? ('landed' as const) : ('writing' as const),
      follow: follow.following.value,
    },
  }
})
const followColor = computed(() => avatarColor(follow.current.value?.agent ?? props.agentName))
function toggleFollow() {
  if (follow.following.value) follow.stop()
  else {
    follow.start()
    if (props.taskId && !taskFiles.listed.value && !taskFiles.listing.value) {
      void taskFiles.loadListing({ silent: true })
    }
  }
}
// 左栏「搜索」：搜这件任务的文件里的字。
const taskSearch = useTaskSearch({ projectId: () => projectId.value, taskId: () => props.taskId })
const searchFocusTick = ref(0)
/** 页面要搜（Ctrl+Shift+F）：左栏翻到「搜索」，输入框拿到焦点。 */
function searchFiles() {
  navigatorView.value = 'search'
  searchFocusTick.value += 1
}
// 跳到定义落在另一份文件里：在「文件」那一格里打开它，停在那一行。
const { link: taskLanguage } = useTaskLanguage({
  taskId: () => props.taskId,
  machine: () => taskFiles.environment.state.value,
  open: (path, line) => void taskFiles.open(path, { start: line, end: line }),
})
// 在频道里打开的一件任务（`review`）没有左栏：它的「改动」那一格自己取。
const changes = props.review
  ? null
  : usePanelChanges(
      reactive({
        topicId,
        projectId,
        taskId: computed(() => props.taskId),
        readOnly: changesReadOnly,
        active: computed(() => shown('changes') || (shown(NAVIGATOR) && navigatorView.value === 'changes')),
        refreshTick,
      })
    )
// 布局区里每一格自己显示：在屏幕上的那几格都挂上。
watch(
  () => [...visibleKeys.value],
  (keys) => keys.forEach(show),
  { immediate: true }
)

/** 左栏里点了一份文件：在中间打开它。 */
async function openFromNavigator(path: string) {
  void taskFiles.open(path)
  await setTab('code')
}
/** 左栏「搜索」里点了一行：在中间打开这份文件，停在那一行。 */
async function openLineFromNavigator(path: string, line: number) {
  void taskFiles.open(path, { start: line, end: line })
  await setTab('code')
}
/** 左栏「改动」里点了一份：中间打开这份文件的改动。 */
async function openChange(path: string) {
  if (editorForm.value) return void (await pickCentre(diffKey(path)))
  if (!(await setTab('changes'))) return
  void changes?.selectFile(path)
}

/** What the signal on a tab means, for people who reach it by hover or reader. */
function tabTitle(tab: TabDef): string {
  const detailed = (detail: string) => t('work.room.panel.tabDetail', { label: tab.label, detail })
  const pair = (first: string, second: string) => t('work.room.panel.detailPair', { first, second })
  if (tab.key === 'overview' && threads.value.open) {
    return detailed(t('work.room.panel.inProgress', { count: threads.value.open }))
  }
  if (tab.key === 'preview' && previewHasNew.value) return detailed(t('work.room.panel.newContent'))
  if (tab.key === 'changes' && summary.value.changedFiles.length) {
    const files = t('work.room.panel.fileCount', { count: summary.value.changedFiles.length })
    return detailed(changesHasNew.value ? pair(files, t('work.room.panel.newChanges')) : files)
  }
  return tab.label
}

/** 挂在页签上的那个信号。哪一格挂什么属于工作面板的账，`PanelTabs` 只负责画。 */
function signalFor(key: TabKey): PanelTab['signal'] {
  if (key === 'site' && props.working) return { kind: 'pulse' }
  if (key === 'preview' && previewHasNew.value) return { kind: 'dot' }
  if (key === 'threads' && props.threadsNew) return { kind: 'dot' }
  // 进行中的才数：关掉的再多也不是这个频道现在在忙的事。
  if (key === 'overview' && threads.value.open) return { kind: 'count', count: threads.value.open }
  if (key === 'changes' && summary.value.changedFiles.length) {
    return { kind: 'count', count: summary.value.changedFiles.length, fresh: changesHasNew.value }
  }
  return undefined
}

/** 交给 `PanelTabs` 的那几格：文案、图标、有没有东西、信号。 */
// 页签和它切换的内容区（role="tabpanel"）靠这个 id 连起来：读屏在页签上念得出它管哪一块。
const tabPanelId = `wp-panel-${useId()}`
// 内容区在错误边界里面：某一格渲染出错时它会被换成兜底提示，那时页签不再指向它。
const tabBodyRef = ref<HTMLElement | null>(null)
const keyExists = (key: string) =>
  tabs.value.some((tab) => tab.key === key) ||
  (key === TERMINAL_BLOCK && blocks.value && offersTerminals.value) ||
  (key.startsWith(TERMINAL_KEY) && terminals.ids.value.includes(key.slice(TERMINAL_KEY.length))) ||
  (isDelivery(key) && props.deliveries.some((d) => deliveryKey(d.id) === key)) ||
  openFiles.value.some((f) => fileKey(f.path) === key)
const activeTabLabel = computed(() => {
  if (isDelivery(active.value)) return props.deliveries.find((d) => deliveryKey(d.id) === active.value)?.title
  if (active.value.startsWith(TERMINAL_KEY)) return terminalTitle(active.value.slice(TERMINAL_KEY.length))
  if (active.value === TERMINAL_BLOCK) return TERMINAL_TAB.label
  return active.value.startsWith('file:')
    ? active.value.slice('file:'.length).split('/').pop()
    : panelTabs.value.find((tab) => tab.key === active.value)?.label
})

/** 交给 `PanelTabs` 的那几格能关的页签，一件任务一格。 */
const deliveryTabs = computed<PanelTab[]>(() =>
  props.deliveries.map((d) => ({
    key: deliveryKey(d.id),
    label: d.title || t('work.room.delivery.title'),
    icon: 'mdi-file-eye-outline',
    signal: d.dot ? { kind: 'dot' } : undefined,
  }))
)

// 一格任务页签的 ×：页面拿掉它；正看着它就去旁边那一格（右边，没有就左边），一格都不剩时
// 回到来处（来处已经不在、或者没有来处时回到兜底那一格）。
async function closeDelivery(key: string) {
  const wasActive = active.value === key
  if (wasActive && !(await confirmAnnotationDiscard())) return
  // 一块一块的那一种：只关掉它这一块，此刻在看的换成还开着的另一块，不去打开别的。
  if (blocks.value) {
    leaveBlock(key)
    emit('close-delivery', key.slice(DELIVERY_PREFIX.length))
    return
  }
  const list = props.deliveries.map((d) => deliveryKey(d.id))
  const at = list.indexOf(key)
  const neighbour = list[at + 1] ?? list[at - 1] ?? null
  emit('close-delivery', key.slice(DELIVERY_PREFIX.length))
  if (!wasActive) return
  if (neighbour) return void (await setTab(neighbour, { guard: false }))
  const origin = deliveryOrigin.value
  await setTab(origin && !isDelivery(origin) && keyExists(origin) ? origin : defaultTab.value, { guard: false })
}
// 每一格和别的页签一样，第一次选中时才挂上（没被选中的那几格不在后台读改动）。页面拿掉了
// 的那几格卸掉；拿掉时它正开着，回到来处。
watch(
  () => props.deliveries.map((d) => deliveryKey(d.id)).join(' '),
  () => {
    const open = new Set(props.deliveries.map((d) => deliveryKey(d.id)))
    if (isDelivery(active.value) && !open.has(active.value)) {
      // 一块一块的那一种：换成还开着的另一块（没有就不换），不去打开来处那一块。
      if (blocks.value) leaveBlock(active.value)
      else {
        const origin = deliveryOrigin.value
        active.value = origin && !isDelivery(origin) && keyExists(origin) ? origin : defaultTab.value
      }
    }
    const gone = [...mounted.value].filter((key) => isDelivery(key) && !open.has(key))
    if (!gone.length) return
    const next = new Set(mounted.value)
    for (const key of gone) next.delete(key)
    mounted.value = next
  }
)

const panelTabs = computed<PanelTab[]>(() =>
  tabs.value.map((tab) => ({
    key: tab.key,
    label: tab.label,
    icon: tab.icon,
    empty: !hasContent(tab.key),
    title: tabTitle(tab),
    signal: signalFor(tab.key),
  }))
)

// ---- 布局区里每一格的页签：名字、图标、有没有东西、信号 ----
/** 页签上写什么：文件写文件名，资料库文档写它的标题，技能写它的名字。 */
function fileTabName(f: OpenFileTab): string {
  if (f.skill) return f.skill.title || t('work.room.workCard.skill')
  if (f.path.startsWith(WORK_TAB)) return f.path.slice(WORK_TAB.length).split('/').pop() || f.path
  return f.document ? f.document.title || t('work.room.doc.untitled') : f.path.split('/').pop() || f.path
}
const asSignal = (signal: PanelTab['signal']): LayoutPanelSignal | undefined =>
  !signal
    ? undefined
    : signal.kind === 'count'
      ? { kind: 'count', count: signal.count ?? 0, fresh: signal.fresh }
      : { kind: signal.kind }
/** 固定区每一格，页面拿去交给布局区。 */
const fixedMeta = computed<WorkTabMeta[]>(() =>
  panelTabs.value.map((tab) => ({
    key: tab.key,
    title: tab.label,
    icon: tab.icon,
    faint: tab.empty,
    hint: tab.title,
    signal: asSignal(tab.signal),
    closable: tab.key === 'code',
  }))
)
/** 自由区每一份：它们随读者打开、关掉而来去。 */
const fileMeta = computed<WorkTabMeta[]>(() =>
  openFiles.value.map((f) => ({
    key: fileKey(f.path),
    title: fileTabName(f),
    icon: f.document ? 'mdi-file-document-outline' : f.skill ? 'mdi-lightbulb-outline' : fileIcon(f.path),
    temporary: !f.pinned,
    // 单开的工作文件落在「文件」那一格旁边自己的一格里，不和自由区挤一格。
    beside: f.path.startsWith(WORK_TAB) ? 'code' : undefined,
  }))
)

// ---- 人自己的终端：「+」里的「终端」新开一格 ----
const terminalMeta = computed<WorkTabMeta[]>(() =>
  offersTerminals.value
    ? [
        { key: TERMINAL_TAB.key, title: TERMINAL_TAB.label, icon: TERMINAL_TAB.icon, spawns: true, terminal: true },
        ...terminals.ids.value.map((id) => ({
          key: TERMINAL_KEY + id,
          title: terminalTitle(id),
          icon: TERMINAL_TAB.icon,
          terminal: true,
        })),
      ]
    : []
)
/** 一格终端叫什么：前台在跑的程序名；回到提示符时是「终端」「终端 2」……（号码跟着那个 shell 走）。 */
function terminalTitle(id: string): string {
  const name = terminals.names.value[id]
  if (name?.program) return name.program
  const n = name?.number ?? 1
  return n > 1 ? t('work.room.terminal.numbered', { n }) : TERMINAL_TAB.label
}
// 「对话」那一种摆法里终端是一块，一次显示一个：读者在它标题栏上挑的那一个，没挑过是最后开的
// 那一个。编辑器里翻到哪一个，这里也跟着是哪一个。
const chosenTerminal = ref<string | null>(null)
const shownTerminal = computed(() => {
  const ids = terminals.ids.value
  return chosenTerminal.value && ids.includes(chosenTerminal.value) ? chosenTerminal.value : ids[ids.length - 1] ?? null
})
watch(active, (key) => {
  if (key.startsWith(TERMINAL_KEY)) chosenTerminal.value = key.slice(TERMINAL_KEY.length)
})
/** 一个终端此刻落在哪：「对话」那一种摆法里是终端那一块（只有显示着的那一个），别处是它自己那一格。 */
function terminalTarget(id: string): HTMLElement | undefined {
  if (!blocks.value) return target(TERMINAL_KEY + id)
  return id === shownTerminal.value ? target(TERMINAL_BLOCK) : undefined
}
function terminalShown(id: string): boolean {
  return blocks.value ? id === shownTerminal.value && shown(TERMINAL_BLOCK) : shown(TERMINAL_KEY + id)
}
watch(
  () => (blocks.value && shownTerminal.value && shown(TERMINAL_BLOCK) ? shownTerminal.value : null),
  (id) => id && show(TERMINAL_KEY + id),
  { immediate: true }
)
/** 打开终端那一块：一个终端都没有时开一个。 */
function openTerminals() {
  if (!offersTerminals.value) return
  if (!terminals.ids.value.length) terminals.add()
  void setTab(TERMINAL_BLOCK)
}
const terminalChoices = computed(() => terminals.ids.value.map((id) => ({ id, title: terminalTitle(id) })))

/** 「+」里选了能开好几格的那一种：新开一格，翻到它。 */
async function spawnTab(key: string) {
  if (key !== TERMINAL_TAB.key || !offersTerminals.value) return
  const id = terminals.add()
  // The page declares the new tab, then the layout places it.
  await nextTick()
  await nextTick()
  await setTab(TERMINAL_KEY + id, { guard: false })
}
/** 前台有程序在跑的那一格终端：关掉它，程序就结束了，所以先问一句。停在提示符的直接关。 */
const askingTerminal = ref<{ key: string; program: string } | null>(null)
function askCloseTerminal(key: string) {
  const program = terminals.names.value[key.slice(TERMINAL_KEY.length)]?.program
  if (program) askingTerminal.value = { key, program }
  else closeTerminal(key)
}
function confirmCloseTerminal() {
  const asked = askingTerminal.value
  askingTerminal.value = null
  if (asked) closeTerminal(asked.key)
}
function closeTerminal(key: string) {
  const id = key.slice(TERMINAL_KEY.length)
  const before = terminals.ids.value
  terminals.close(id)
  const next = new Set(mounted.value)
  next.delete(key)
  mounted.value = next
  // 编辑器里下面那一排翻到它右边那个终端，没有就左边那个，再没有就是现场。
  if (editorForm.value && bottomShown.value === key) {
    const at = before.indexOf(id)
    const rest = before.filter((one) => one !== id)
    const neighbour = rest[at] ?? rest[at - 1]
    editorTabs.showBottom(neighbour ? TERMINAL_KEY + neighbour : 'site')
  }
  if (active.value === key) active.value = editorForm.value ? centrePane.value : defaultTab.value
}

// ---- 编辑器那一种摆法：中间那一排和下面那一排（`editorTabs`）----
watch(
  () => taskFiles.tabs.value.length,
  (n) => (openFileCount.value = n),
  { immediate: true }
)
watch(
  () => terminals.ids.value,
  (ids) => (terminalIds.value = ids),
  { immediate: true }
)
/**
 * 要看的一样在编辑器里落在哪：中间那一排里打开它的页签（开着的就翻到它），或下面那一排翻到它。
 * 回的是此刻在看的那一格。
 */
function placeInEditor(key: string): string {
  const cell = editorCellOf(key)
  if (cell === EDITOR_CENTRE) {
    editorTabs.open(key)
    // 要的是「改动」本身（「审阅」、命令面板）：全部改动那一面。
    if (key === 'changes' && changes?.openPath.value) changes.closeFile()
    return key
  }
  if (cell === EDITOR_BOTTOM) {
    const shownKey = key === TERMINAL_BLOCK ? (shownTerminal.value ? TERMINAL_KEY + shownTerminal.value : 'site') : key
    editorTabs.showBottom(shownKey)
    return shownKey
  }
  return key
}
/** 中间那一排里点了一个页签（或左栏「改动」里点了一份）：翻到它。 */
async function pickCentre(tabKey: string) {
  if (paneOfCentre(tabKey) !== active.value && !(await confirmAnnotationDiscard())) return
  settled.value = true
  editorTabs.open(tabKey)
  props.layout?.show(EDITOR_CENTRE)
}
// 中间那一排翻到了别的：此刻在看的跟着它；翻到的是改动时，「改动」那一格显示那一份文件（或全部）。
// 进编辑器时也走这里：回到上一次在编辑器里翻到的那一个。
watch(
  () => (editorForm.value ? centreShown.value : null),
  (centre) => {
    if (!centre) return
    const path = diffPath(centre)
    if (path !== null && changes && changes.openPath.value !== path) void changes.selectFile(path)
    else if (centre === 'changes' && changes?.openPath.value) changes.closeFile()
    const pane = paneOfCentre(centre)
    if (active.value !== pane) active.value = pane
    if (pane === 'changes') markChangesSeen()
  },
  { immediate: true }
)
// 「改动」那一格里打开了一份文件、或回到了全部改动：中间那一排翻到对应的那个页签。
watch(
  () => changes?.openPath.value ?? null,
  (path) => {
    if (!editorForm.value || centrePane.value !== 'changes') return
    const want = path ? diffKey(path) : 'changes'
    if (centreShown.value !== want) editorTabs.open(want)
  }
)
// 从对话里打开的一份产出关掉了（或被下一份临时打开的换掉了）：它那个页签跟着走。
watch(
  () => openFiles.value.map((f) => fileKey(f.path)),
  (keys) => {
    for (const key of editorTabs.extra.value) {
      if (key.startsWith(FILE_TAB) && !keys.includes(key)) editorTabs.close(key)
    }
  }
)
/** 下面那一排里点了一个。 */
function pickBottom(key: string) {
  settled.value = true
  editorTabs.showBottom(key)
  active.value = key
  props.layout?.show(EDITOR_BOTTOM)
}

/** 中间那一排里打开的文件那几个页签的键。 */
const OPEN_FILE = 'open:'
const baseName = (path: string) => path.slice(path.lastIndexOf('/') + 1)
/** 中间那一排里打开的文件以外的一个页签。 */
function centreTab(key: string): EditorTab | null {
  const path = diffPath(key)
  if (path !== null) {
    return { key, title: baseName(path), hint: path, tag: t('work.room.tabs.changes'), closable: true }
  }
  if (key.startsWith(FILE_TAB)) {
    const meta = fileMeta.value.find((one) => one.key === key)
    return meta ? { key, title: meta.title, temporary: meta.temporary, closable: true } : null
  }
  const fixed = panelTabs.value.find((tab) => tab.key === key)
  return fixed ? { key, title: fixed.label, hint: fixed.title, closable: true } : null
}
const centreStrip = computed<EditorTab[]>(() => {
  if (!editorForm.value) return []
  const open = taskFiles.openPath.value
  const files = taskFiles.tabs.value.map((path): EditorTab => {
    const shownHere = path === open && centreShown.value === FILE_TABS
    const tag = !shownHere
      ? undefined
      : taskFiles.committedCopy.value
        ? t('work.room.environment.committed')
        : taskFiles.file.value && !taskFiles.canEdit.value
          ? t('work.room.changes.readOnly')
          : undefined
    return {
      key: OPEN_FILE + path,
      title: baseName(path),
      hint: path,
      file: baseName(path),
      tag,
      held: taskFiles.heldTabs.value.has(path),
      closable: true,
    }
  })
  const others = editorTabs.extra.value.map(centreTab).filter((tab): tab is EditorTab => !!tab)
  return [...files, ...others]
})
const centreActive = computed(() =>
  centreShown.value === FILE_TABS
    ? taskFiles.openPath.value
      ? OPEN_FILE + taskFiles.openPath.value
      : null
    : centreShown.value
)
function selectCentre(key: string) {
  if (!key.startsWith(OPEN_FILE)) return void pickCentre(key)
  void taskFiles.open(key.slice(OPEN_FILE.length))
  void pickCentre(FILE_TABS)
}
/** 中间那一排里关掉一个页签。 */
async function closeCentre(key: string) {
  if (key.startsWith(OPEN_FILE)) return taskFiles.closeTab(key.slice(OPEN_FILE.length))
  // 从对话里打开的一份产出：它自己关掉（页签跟着它走，见上面）。
  if (key.startsWith(FILE_TAB)) return void (await closeFile(key.slice(FILE_TAB.length), { back: false }))
  editorTabs.close(key)
}
const bottomStrip = computed(() => {
  if (!editorForm.value) return { terminals: [] as EditorTab[], site: [] as EditorTab[] }
  const site = panelTabs.value.find((tab) => tab.key === 'site')
  return {
    terminals: terminals.ids.value.map((id, i): EditorTab => {
      const name = terminals.names.value[id]
      return {
        key: TERMINAL_KEY + id,
        title: t('work.room.terminal.numbered', { n: name?.number ?? i + 1 }),
        hint: name?.program ?? undefined,
        closable: true,
      }
    }),
    site: site ? [{ key: 'site', title: site.label, hint: site.title, pulse: !!props.working }] : [],
  }
})
/** 「在旁边打开」此刻打开的那份文件。 */
function openShownBeside() {
  const path = taskFiles.openPath.value
  if (path) void openBeside(path)
}

/** 布局区里读者点了一格：它就是此刻在看的那一格（地址跟着走）。 */
function activated(key: string) {
  if (!keyExists(key) || key === active.value) return
  settled.value = true
  active.value = key
  if (key === 'changes') markChangesSeen()
  if (!editorForm.value) emit('update:tab', key)
}
/** 布局区里一格能关的页签（打开的任务、自由区的文件、编辑器里打开在中间的概览之类）被关掉了。 */
function closeTab(key: string) {
  if (editorForm.value && editorCellOf(key) === EDITOR_CENTRE) void closeCentre(key)
  else if (isDelivery(key)) void closeDelivery(key)
  else if (key.startsWith(TERMINAL_KEY)) askCloseTerminal(key)
  else if (key.startsWith(FILE_TAB) && editorForm.value) {
    // 编辑器里中间旁边单开的那一份：只关掉它，此刻在看的回到中间那一排翻到的那一个。
    void closeFile(key.slice(FILE_TAB.length), { back: false }).then(() => {
      if (active.value === key) active.value = centrePane.value
    })
  } else if (key.startsWith(FILE_TAB)) void closeFile(key.slice(FILE_TAB.length), { back: !blocks.value })
  else if (blocks.value) leaveBlock(key)
  else if (key === active.value) {
    // 编辑器那一种摆法里中间关掉了一格固定的（概览、改动……）：此刻在看的回到打开的文件。
    active.value = tabs.value.some((tab) => tab.key === 'code') ? 'code' : defaultTab.value
    emit('update:tab', active.value)
  }
}
/**
 * 「对话」那一种摆法里关掉了一块：它是此刻在看的那一样时，换成还开着的另一块（地址跟着走）；
 * 一块都不剩时不换，页面收起这一侧。
 */
function leaveBlock(key: string) {
  if (key !== active.value) return
  const visible = props.layout?.visible ?? new Set<string>()
  const next = [...visible].find((one) => one !== key && keyExists(one))
  if (!next) return
  active.value = next
  emit('update:tab', next)
}
/** 标题栏里的「返回」：关掉这一格，回到打开它的那一格。 */
function goBack(key: string) {
  if (key.startsWith(FILE_TAB)) void closeFile(key.slice(FILE_TAB.length), { back: true })
  else closeTab(key)
}
/**
 * 频道页和「对话」那一种摆法里每一格标题栏里面板那一段：名字，从别处打开的那几格前面带「返回」。
 * 「文件」和终端那两块的标题栏另有自己的样子（模板里），不在这里。
 */
const paneHeads = computed<{ key: string; title?: string; back: boolean }[]>(() => {
  if (channelBlocks.value) {
    return [
      // 概览没有标题栏；「支线」那一块显示一条支线时，名字那一段是它的页头（`#threads` 的 `head`）。
      ...fixedMeta.value
        .filter((meta) => meta.key !== 'overview')
        .map((meta) => ({
          key: meta.key,
          title: meta.key === 'threads' && props.threadOpen ? undefined : meta.title,
          back: false,
        })),
      // 打开的任务：名字那一段由它自己的页头填（`headTarget`），关掉它用标题栏上的 ✕。
      ...props.deliveries.map((d) => ({ key: deliveryKey(d.id), back: false })),
      // 打开的一份文件在「文件」那一块里：返回回到文件的列表。
      ...fileMeta.value.map((meta) => ({ key: meta.key, title: meta.title, back: true })),
    ]
  }
  if (blocks.value) {
    return [
      ...fixedMeta.value
        .filter((meta) => meta.key !== 'code')
        .map((meta) => ({ key: meta.key, title: meta.title, back: false })),
      ...fileMeta.value
        .filter((meta) => !meta.beside)
        .map((meta) => ({ key: meta.key, title: meta.title, back: !!fileOrigin.value && keyExists(fileOrigin.value) })),
    ]
  }
  return []
})
/** 「文件」那一块标题栏上换了一份文件。 */
function pickFile(path: string) {
  void taskFiles.open(path)
}
/** 各格标题栏里名字那一段的落点（打开的任务把它的页头放进去）。 */
const headOutlets = reactive<Record<string, HTMLElement | null>>({})
function headOutlet(key: string, element: HTMLElement | null) {
  if (headOutlets[key] !== element) headOutlets[key] = element
}
/** 交给 `#delivery`、`#threads` 插槽的落点：频道页上是它那一块标题栏里的一段，别处不给。 */
function paneHead(key: string): HTMLElement | null | undefined {
  return channelBlocks.value ? headOutlets[key] ?? null : undefined
}
/** 自由区那一格被双击：留下来。 */
function keepTab(key: string) {
  if (key.startsWith(FILE_TAB)) pinFile(key.slice(FILE_TAB.length))
}

// Opening the topic: the address decides, 文档 when it says nothing. Baseline the
// dot against whatever this topic already had, so opening a topic — including
// straight onto 预览 from someone's link — never greets you with a hint for work
// that was there before you arrived.
{
  const id = conversationId.value
  // 一块一块的那一种进来时只有概览（之前开着的文件不跟回来）。
  openFiles.value = (id && !props.layout?.blocks && filesByTopic.get(id)) || []
  const asked = tabFromUrl()
  ensureFileFromUrl(asked)
  // 编辑器里开在上一次在编辑器里翻到的那个页签；地址点名了一样（贴进来的链接）时它成为一个页签。
  if (editorForm.value) active.value = asked ? placeInEditor(asked) : centrePane.value
  else active.value = asked ?? defaultTab.value
  // 「URL 里显式带 ?tab= 时以 URL 为准」: an address that names a tab has already
  // decided, so the phase does not get to.
  settled.value = !!asked
  markPreviewSeen(null)
  // 预览和改动两格只有任务有（频道没有电脑在它名下干活，见 CHANNEL_TABS）：频道不去问
  // 它们。频道「没有改动」是事实，不用等谁来答。
  if (!props.taskId) summaryLoaded.value = true
  if (id && props.taskId) {
    // 这件任务的当前预览，之前问过的还在缓存里（`query/room`）：命中就直接用——面板
    // 挂上来时那份答案就在手边，不必再等一轮网络。没命中才自己问。
    const warm = heldPreview(id)
    if (warm !== undefined) {
      previewPath.value = warm?.path ?? null
      markPreviewSeen(warm?.artifact_id ?? null)
    } else {
      void pollPreviewPointer({ seen: true })
    }
    // 这一条要等服务端算（几秒），而它只决定「改动」那一格的深浅、以及该开在哪一格。
    // 推到首屏画完、浏览器空下来再问：它不该和真正要把内容画出来的那些请求抢同一条
    // 网络和主线程。角标随后补上，逻辑不受影响（`summaryLoaded` 那只看的是有没有回过）。
    const openedId = id
    whenIdle(() => {
      if (conversationId.value === openedId) void pollWorkSummary({ seen: true })
    })
  }
}

// Declared after the opening block on purpose: it fires immediately on mount and
// must see the `settled` that block sets.
//
// 待验收 / 交付中要等 summary 回来才挑：开在「改动」的前提是真有改动，而两个请求
// 同时发出，谁先到说不准。等到的是一个事实，不是一场赛跑。
watch(
  [() => props.cardPhase, summaryLoaded],
  ([card, loaded]) => {
    if (settled.value || card === undefined) return
    // 编辑器那一种摆法：文件是主角，进任务时不替读者把现场、改动摆到中间。
    if (editorForm.value) {
      settled.value = true
      return
    }
    // 手机上房间永远开在对话：输入框就在那一格里，自动跳去现场等于把它藏起来。
    // 现场那一格上的呼吸点照样说着「正在工作」。
    if (props.withChat) {
      settled.value = true
      return
    }
    if (!props.working && card && !loaded) return
    const want = openingTab(card)
    if (want === active.value) settled.value = true
    // 平板横放：挑中的那一格留着当「打开时看哪一格」，但不写地址（于是也不拉开浮层）。
    else setTab(want, { announce: !props.compact })
  },
  { immediate: true }
)

// 从编辑器换回对话那一种：此刻在看的是对话旁边开着的那一块（布局区摆好之后才知道是哪一块）。
watch(editorForm, async (now, before) => {
  if (now || !before) return
  await nextTick()
  await nextTick()
  const front = [...(props.layout?.visible ?? [])].find((key) => keyExists(key))
  if (front) active.value = front
})

// 进了布局区：地址点名了哪一格就把它翻到前面；没点名就跟着那一格里此刻在前面的那一格走。
watch(
  () => !!props.layout,
  (inLayout) => {
    if (!inLayout || !props.layout) return
    if (settled.value) props.layout.show(active.value)
    else {
      const front = [...props.layout.visible].find((key) => keyExists(key))
      if (front) active.value = front
    }
  },
  { immediate: true }
)

// ---- The panel's outward API (TopicView holds a ref) ----
// 「把总览掀到眼前」（聊天里点了「查看改动 / 看这一轮」）：不是用户主动离开正在标注
// 的那张图，绕过守卫切过去。总览里是什么由 TopicView 填，掀开之后的那一下也由它做。
async function showOverview() {
  await setTab('overview', { guard: false })
  await nextTick()
}
// A chip is a path with no store, and a room has three: its own files (what 芝士
// delivered and what people uploaded — no branch, no history), a task's worktree,
// and the project's current code. So find the file FIRST and pick the tab from
// where it turned out to be. Done the other way round, a reader who clicks a file
// 芝士 just made gets the 改动 tab appearing out of nowhere, a listing that does
// not contain it, and then a read error on top — the file was never in a tree.
async function openFile(path: string) {
  // A chip may carry the lines it was pointing at (`src/a.ts:12-30`) — that part
  // names a place inside the file, not a file, and neither store knows it.
  const at = path.match(/:(\d+)(?:-(\d+))?$/)
  const want = at ? path.slice(0, at.index) : path
  // 「房间文件」这一档包含网页：内容域按路径服务房间里的任意一份，所以一份 html
  // 在这里画得出来。仓库树里的 .html 不在此列（那不是房间文件）。
  if (previewCanShowInRoom(want) && (await inRoomFiles(want))) {
    openFileTab(want)
    return
  }
  // 剩下的都是源文件，分两处：这件任务的工作副本里有它，就开在「文件」那一格；没有，
  // 就退回项目当前版本那一格只读地开它——频道里没有这一格，任务还没有分支（没有电脑
  // 打开过它）也算没有。一枚 chip 是读者指名要看的一份文件，不该因为没归到这件任务就
  // 点不开；当前版本里也没有它时，那一格自己会说，并列出改过它的任务。
  if (props.taskId && props.taskHasBranch) {
    // 画不出来的（跑着的应用）只剩预览那一格。它指着谁要现问：芝士一轮里摆出来的东西，
    // 这里手上那份记录要等这一轮结束才更新。
    await pollPreviewPointer()
    if (want === previewPath.value) {
      await setTab('preview')
      return
    }
    // 这一步是用户点了一份文件，该走守卫问一句。问不到「可以走」就当场收手：`setTab`
    // 停在原地，再往下走就是一次没有落地、也没人知道的假动作。
    if (!(await setTab('code'))) return
    await nextTick()
    if (await codeRef.value?.openFile(want, at ? { start: Number(at[1]), end: Number(at[2] ?? at[1]) } : null)) return
  }
  await openFileTab(want, { lines: at ? { start: Number(at[1]), end: Number(at[2] ?? at[1]) } : null })
}

/** 「文件」那一格树上的「在旁边打开」：这份文件单开一格，摆在「文件」旁边。 */
async function openBeside(path: string) {
  const key = WORK_TAB + path
  noteFileOrigin()
  placeFile(key)
  pinFile(key)
  await setTab(fileKey(key))
}

/** 「改动」里的「编辑」：在任务的「文件」那一格打开这份文件。 */
async function openInFiles(path: string) {
  if (!(await setTab('code'))) return
  await nextTick()
  await codeRef.value?.openFile(path)
}

// 这份文件是不是房间自己的（芝士交付的、人传上来的）。不是就去树上找。
const { exists: inRoomFiles } = useRoomFileProbe(topicId)

// 放进自由区，不切过去：开着的就不动，否则占临时位——有一格临时的就在原位换掉它，
// 没有就排到最后。
function placeFile(
  path: string,
  document?: { id: string; title: string },
  project?: OpenFileTab['project'],
  skill?: OpenFileTab['skill']
) {
  if (openFiles.value.some((f) => f.path === path)) return
  const next = [...openFiles.value]
  const tab: OpenFileTab = {
    path,
    pinned: false,
    ...(document ? { document } : {}),
    ...(project ? { project } : {}),
    ...(skill ? { skill } : {}),
  }
  const temp = next.findIndex((f) => !f.pinned)
  if (blocks.value) {
    // 一次只显示一份：新开的这一份换掉开着的那几份，不在看不见的地方攒着。编辑器里单开在旁边
    // 的工作文件不在此列（它们只在编辑器里有）。
    const stays = (f: OpenFileTab) => blocks.value && f.path.startsWith(WORK_TAB) && !path.startsWith(WORK_TAB)
    const gone = next.filter((f) => !stays(f)).map((f) => fileKey(f.path))
    if (gone.some((key) => mounted.value.has(key))) {
      const kept = new Set(mounted.value)
      for (const key of gone) kept.delete(key)
      mounted.value = kept
    }
    setFiles([...next.filter(stays), tab])
    return
  }
  if (temp >= 0) next.splice(temp, 1, tab)
  else next.push(tab)
  setFiles(next)
}

// 聊天里那张文档卡：资料库里的这份文档在自由区开一格，改过的一处处标出来。
const docRefs = new Map<string, InstanceType<typeof PanelDocHostComponent>>()
// 编辑器那一块是按需取的（那一头是 `defineAsyncComponent`，约 1.1 MB）：冷开时点「查看
// 改动」，面板已经切过去了，那一块还在网络上，ref 也就还没接上。这时候递过去会被 `?.`
// 静默吞掉——高亮不发生，也不报错。所以递不出去的先记在这儿，`keepDocRef` 接上再补一次。
const waitingReviews = new Map<string, DocReviewRequest>()
/** 「文件」那一格里点开一份：文档开成文档，附件按路径开。 */
function openConversationFile(row: ConversationFile) {
  if (row.kind === 'document') void openDocument({ id: row.id, title: row.name })
  else void openFile(row.id)
}

async function openDocument(document: OpenedDocument, review?: DocReviewRequest) {
  const path = DOC_TAB + document.id
  noteFileOrigin()
  placeFile(path, { ...document })
  if (!(await setTab(fileKey(path)))) return
  if (!review) return
  // 编辑器要等文档到了才找得到那几处；面板自己会等，这里只要它已经挂上。
  await nextTick()
  const host = docRefs.get(document.id)
  if (host) host.reviewEdits(review)
  else waitingReviews.set(document.id, review)
}
/** 对话里那张技能提议卡：在自由区开一格，读完就地决定。 */
async function openSkill(skill: { id: string; title: string }) {
  const path = SKILL_TAB + skill.id
  noteFileOrigin()
  placeFile(path, undefined, undefined, { ...skill })
  await setTab(fileKey(path))
}
function keepDocRef(id: string, el: unknown) {
  if (!el) {
    docRefs.delete(id)
    // 那一格关掉了：没递出去的「查看改动」跟着作废，不然下一次开同一份时它会突然亮。
    waitingReviews.delete(id)
    return
  }
  const host = el as InstanceType<typeof PanelDocHostComponent>
  docRefs.set(id, host)
  const review = waitingReviews.get(id)
  if (review) {
    waitingReviews.delete(id)
    host.reviewEdits(review)
  }
}
function retitle(id: string, title: string) {
  setFiles(openFiles.value.map((f) => (f.document?.id === id ? { ...f, document: { ...f.document, title } } : f)))
}

// 自由区开一格。`project` 有值时开的是「项目当前版本」那一格：只读，带着 chip 指的那几行
// （没指就是 null）。
function openFileTab(path: string, project?: OpenFileTab['project']) {
  noteFileOrigin()
  placeFile(path, undefined, project)
  if (project) setFiles(openFiles.value.map((f) => (f.path === path ? { ...f, project } : f)))
  setTab(fileKey(path))
}

function pinFile(path: string) {
  setFiles(openFiles.value.map((f) => (f.path === path ? { ...f, pinned: true } : f)))
}

// 关掉的是正看着的那一格，就落到它旁边那一格；自由区空了就回到来处。
//
// 关掉正看着的那一格＝离开一块正在标注的图，所以先问一句，问完再动手拆。后台那几格
// （没在看）不会拦：它们本就登记不上（见 `annotationDiscard`）。
//
// 「对话」那一种摆法里标题栏上的 ✕（`back: false`）只关掉这一块，不回到来处：来处那一块要是还
// 开着，它本来就在旁边。
async function closeFile(path: string, opts: { back?: boolean } = {}) {
  const at = openFiles.value.findIndex((f) => f.path === path)
  if (at < 0) return
  const key = fileKey(path)
  const wasActive = active.value === key
  if (wasActive && !(await confirmAnnotationDiscard())) return
  // 频道页上没说要返回（删掉了、挪走了这份文档）也只先让开这一块，下面再回到文件的列表。
  if (opts.back === false || (channelBlocks.value && !opts.back)) leaveBlock(key)
  const next = openFiles.value.filter((f) => f.path !== path)
  setFiles(next)
  const nextMounted = new Set(mounted.value)
  nextMounted.delete(key)
  mounted.value = nextMounted
  if (!wasActive || opts.back === false) return
  // 频道页：打开的文件在「文件」那一块里，回到文件的列表。
  if (channelBlocks.value) return void setTab('files')
  const neighbour = blocks.value ? undefined : next[Math.min(at, next.length - 1)]
  if (neighbour) {
    setTab(fileKey(neighbour.path))
    return
  }
  // 来处可能已经不在了（这件任务还没有分支、换过房间），那就还是落到兜底那一格。
  const origin = fileOrigin.value
  const back = blocks.value ? !!origin && keyExists(origin) : tabs.value.some((t) => t.key === origin)
  // 「对话」那一种摆法里没有来处可回：只关掉这一块（回到概览会让开别的几块）。
  if (blocks.value && !back) return
  setTab(origin && back ? origin : defaultTab.value)
}

// 自由区文档「⋯」里的分享、移动、删除：和资料库那一页同一套框和动作。
const docActions = ref<InstanceType<typeof DocumentActions> | null>(null)
const roomFilesRef = ref<InstanceType<typeof RoomFilesPanelHost> | null>(null)

// 删掉了：这一格关掉，别的房间里记着的那一格也拿掉（回去时不该再开出一份已经没有的
// 文档），「文件」那一格重新取一遍。
function documentRemoved(id: string) {
  const path = DOC_TAB + id
  const here = conversationId.value
  for (const [tid, files] of filesByTopic) {
    if (tid !== here && files.some((f) => f.path === path))
      filesByTopic.set(
        tid,
        files.filter((f) => f.path !== path)
      )
  }
  void closeFile(path)
  void roomFilesRef.value?.reload()
}

// 挪走了：它已经不在这个项目里，这一格关掉，再像资料库那一页一样去它的新地址。
async function documentMoved(id: string, to: NavTarget) {
  await closeFile(DOC_TAB + id)
  emit('navigate', to)
}

function setFiles(next: OpenFileTab[]) {
  openFiles.value = next
  const tid = conversationId.value
  if (tid) filesByTopic.set(tid, next)
}

// 新建一条例行事务（频道概览里那一颗「+」）：打开「例行事务」那一格，开出新建那一页。
const routinesRef = ref<InstanceType<typeof RoutinePanelHost> | null>(null)
async function newRoutine() {
  if (!(await setTab('routines'))) return
  // 那一格第一次打开时下一次渲染才挂上。
  await nextTick()
  await nextTick()
  routinesRef.value?.startNew()
}

// 对话栏的 socket 上来了现场的一行：交给现场那格。那格还没打开过就不用管，它第一次
// 打开时会整段读一遍。
const siteRef = ref<InstanceType<typeof PanelSiteHost> | null>(null)
function siteBlock(block: Block) {
  siteRef.value?.receive(block)
}

// 面板此刻在画哪一格。地址不一定写得出来——平板横放里自动挑中的那一格就没写进地址，
// 而收起浮层再打开要回到它，所以这里是那份记忆的出处（TopicView 打开浮层时来问）。
defineExpose({
  agentFrame: follow.frame,
  showOverview,
  openFile,
  openDocument,
  openSkill,
  newRoutine,
  siteBlock,
  previewShown,
  activeTab: () => active.value,
  select: (key: string) => (key === TERMINAL_BLOCK ? openTerminals() : void setTab(key)),
  fixedMeta,
  fileMeta,
  terminalMeta,
  spawnTab,
  activated,
  closeTab,
  keepTab,
  searchFiles,
})
</script>

<template>
  <div class="work-panel">
    <div v-if="!topic" class="flex-grow-1 d-flex align-center justify-center text-medium-emphasis">
      <div class="text-center">
        <v-icon size="48" class="mb-2 text-disabled">mdi-file-document-outline</v-icon>
        <div>{{ t('work.room.panel.pickTopic') }}</div>
      </div>
    </div>

    <template v-else>
      <!-- 这条栏是 `PanelTabs` 画的：产品页和文档里的动态演示共用同一个组件，演示
           的四格于是永远和这里长得一样。信号（谁在干活、有几个文件改了）和「哪一
           格此刻没东西」都由这里算好交给它。 -->
      <template v-if="review && reviewHead">
        <Teleport v-if="headTarget" :to="headTarget">
          <DeliveryReviewHead
            embedded
            :heading="reviewHead.heading"
            :state="reviewHead.state ?? null"
            :version="reviewHead.version"
            @open-task="taskId && emit('open-card', taskId)"
          />
        </Teleport>
        <DeliveryReviewHead
          v-else-if="headTarget === undefined"
          :heading="reviewHead.heading"
          :state="reviewHead.state ?? null"
          :version="reviewHead.version"
          @open-task="taskId && emit('open-card', taskId)"
        />
      </template>
      <WorkPaneHead
        v-for="head in paneHeads"
        :key="head.key"
        :target="layout?.head(head.key)"
        :back="head.back"
        :title="head.title"
        @back="goBack(head.key)"
        @outlet="headOutlet(head.key, $event)"
      />
      <!-- The conversation form's 文件 and 终端 blocks: what their title bars carry beyond a name. -->
      <template v-if="blocks">
        <WorkPaneHead :target="layout?.head('code')">
          <template #title><TaskFilePicker :files="taskFiles" @pick="pickFile" /></template>
          <template v-if="taskFiles.committedCopy.value" #after-title><CommittedCopyMark /></template>
          <FollowButton
            v-if="canFollow"
            :name="followAgentName"
            :color="followColor"
            :on="follow.following.value"
            :editing="follow.active.value"
            @toggle="toggleFollow"
          />
          <BaseButton kind="ghost" size="sm" class="block-head__action" @click="emit('open-editor', 'code')">
            {{ t('work.task.form.openInEditor') }}
          </BaseButton>
        </WorkPaneHead>
        <WorkPaneHead v-if="offersTerminals" :target="layout?.head(TERMINAL_BLOCK)" :title="TERMINAL_TAB.label">
          <template v-if="terminalChoices.length > 1" #after-title>
            <v-menu location="bottom start">
              <template #activator="{ props: menuProps }">
                <button
                  type="button"
                  class="block-head__pick"
                  v-bind="menuProps"
                  :title="t('work.room.terminal.switch')"
                  data-terminal-pick
                >
                  <span class="block-head__pick-name">{{ shownTerminal ? terminalTitle(shownTerminal) : '' }}</span>
                  <v-icon size="14" icon="mdi-chevron-down" />
                </button>
              </template>
              <v-list density="compact" :aria-label="t('work.room.terminal.switch')">
                <v-list-item
                  v-for="choice in terminalChoices"
                  :key="choice.id"
                  :title="choice.title"
                  :active="choice.id === shownTerminal"
                  @click="chosenTerminal = choice.id"
                />
              </v-list>
            </v-menu>
          </template>
          <BaseButton
            kind="ghost"
            size="sm"
            class="block-head__action"
            @click="emit('open-editor', shownTerminal ? TERMINAL_KEY + shownTerminal : undefined)"
          >
            {{ t('work.task.form.openInEditor') }}
          </BaseButton>
        </WorkPaneHead>
      </template>
      <!-- The 编辑器 form's centre and the part below it: a row of tabs each, and under it where
           the work panel teleports the content of the tab shown. Drawn once their cells exist:
           drawn in place they would stretch the page's own cell. -->
      <template v-if="editorForm && taskId">
        <Teleport v-if="layout?.outlet(EDITOR_CENTRE)" :to="layout.outlet(EDITOR_CENTRE)">
          <EditorPart
            :tabs="centreStrip"
            :active="centreActive"
            :label="t('work.room.taskFiles.openFiles')"
            @select="selectCentre"
            @close="closeCentre"
            @keep="keepTab"
            @body="centreBody = $event"
          >
            <template v-if="canFollowCentre || (centreShown === FILE_TABS && taskFiles.openPath.value)" #end>
              <FollowButton
                v-if="canFollowCentre"
                :name="followAgentName"
                :color="followColor"
                :on="follow.following.value"
                :editing="follow.active.value"
                @toggle="toggleFollow"
              />
              <BaseButton
                v-if="centreShown === FILE_TABS && taskFiles.openPath.value"
                kind="ghost"
                size="sm"
                icon="mdi-dock-right"
                :aria-label="t('work.room.taskFiles.openBeside')"
                :title="t('work.room.taskFiles.openBeside')"
                @click="openShownBeside"
              />
            </template>
          </EditorPart>
        </Teleport>
        <Teleport v-if="layout?.outlet(EDITOR_BOTTOM)" :to="layout.outlet(EDITOR_BOTTOM)">
          <EditorPart
            look="pills"
            :tabs="bottomStrip.terminals"
            :after="bottomStrip.site"
            :active="bottomShown"
            :label="t('work.task.form.terminal')"
            @select="pickBottom"
            @close="askCloseTerminal"
            @body="bottomBody = $event"
          >
            <template v-if="offersTerminals" #add>
              <BaseButton
                kind="ghost"
                size="sm"
                icon="mdi-plus"
                :aria-label="t('work.room.terminal.new')"
                :title="t('work.room.terminal.new')"
                @click="spawnTab(TERMINAL_TAB.key)"
              />
            </template>
            <template #end>
              <BaseButton
                kind="ghost"
                size="sm"
                icon="mdi-chevron-down"
                :aria-label="t('shell.layout.collapse')"
                :title="t('shell.layout.collapse')"
                @click="emit('hide-bottom')"
              />
            </template>
          </EditorPart>
        </Teleport>
      </template>
      <PanelTabs
        v-if="!layout"
        :tabs="panelTabs"
        :active="active"
        :files="openFiles"
        :phone="withChat"
        :panel-id="tabBodyRef ? tabPanelId : undefined"
        :closables="deliveryTabs"
        @select="selectTab"
        @close-tab="closeDelivery"
        @close-file="closeFile"
        @pin-file="pinFile"
      >
        <template v-if="$slots['tab-actions']" #actions><slot name="tab-actions" /></template>
      </PanelTabs>

      <!-- Panel content (not the tab strip) gets its own boundary: a tab that
           throws shows the fallback here while the strip stays usable.
           resetKey = topic id, so switching topics recovers on its own.
           桌面上每一格传送进布局区里它自己的那一块（WorkPane）；这里只剩它们的出处。 -->
      <ErrorBoundary variant="compact" :reset-key="topic.id">
        <div
          :id="tabPanelId"
          ref="tabBodyRef"
          class="tabbody"
          :class="{ 'tabbody--phone': withChat, 'tabbody--review': review, 'tabbody--layout': !!layout }"
          :role="layout ? undefined : 'tabpanel'"
          :aria-label="layout ? undefined : activeTabLabel"
        >
          <!-- 对话这一格由 TopicView 填（它拿着 ChatPanel 的那一堆接线）。一直挂着
               而不是切走就卸载：卸掉会断掉连接、丢掉滚动位置。 -->
          <div v-if="withChat || review" v-show="active === 'chat'" class="tabpane-chat" :class="enterClass('chat')">
            <slot name="chat" />
          </div>
          <WorkPane
            :shared="editorForm"
            :target="target('overview')"
            :pane-id="workPaneId('overview')"
            :shown="shown('overview')"
            :pane-class="enterClass('overview')"
          >
            <slot name="overview" />
            <template v-if="docked === 'overview'" #dock><slot name="dock" /></template>
          </WorkPane>
          <WorkPane
            v-if="!taskId && tabs.some((tab) => tab.key === 'threads')"
            :shared="editorForm"
            :target="target('threads')"
            :pane-id="workPaneId('threads')"
            :shown="shown('threads')"
            :pane-class="enterClass('threads')"
          >
            <slot name="threads" :head="paneHead('threads')" />
            <template v-if="docked === 'threads'" #dock><slot name="dock" /></template>
          </WorkPane>
          <template v-for="d in deliveries" :key="d.id">
            <WorkPane
              v-if="mounted.has(deliveryKey(d.id))"
              :shared="editorForm"
              :target="target(deliveryKey(d.id))"
              :pane-id="workPaneId(deliveryKey(d.id))"
              :shown="shown(deliveryKey(d.id))"
              :pane-class="enterClass(deliveryKey(d.id))"
            >
              <slot :id="d.id" name="delivery" :head="paneHead(deliveryKey(d.id))" />
            </WorkPane>
          </template>
          <WorkPane
            v-if="mounted.has('site')"
            :shared="editorForm"
            :target="target('site')"
            :pane-id="workPaneId('site')"
            :shown="shown('site')"
            :pane-class="enterClass('site')"
          >
            <PanelSiteHost
              ref="siteRef"
              :agent-name="agentName"
              :topic-id="conversationId"
              :project-id="projectId"
              :active="shown('site')"
              :running-turns="siteTurns"
              :refresh-tick="refreshTick"
              :member-names="memberNames"
              :working="working"
              :activity="activity"
              :agent-control="agentControl"
              @open-file="openFile"
              @open-topic="(id: string, block?: string) => emit('open-topic', id, block)"
              @mention-click="emit('mention-click', $event)"
            />
            <template v-if="docked === 'site'" #dock><slot name="dock" /></template>
          </WorkPane>
          <WorkPane
            v-if="mounted.has('changes')"
            :shared="editorForm"
            :target="target('changes')"
            :pane-id="workPaneId('changes')"
            :shown="shown('changes')"
            :pane-class="enterClass('changes')"
          >
            <PanelChangesHost
              :topic-id="topicId"
              :task-id="taskId"
              :read-only="changesReadOnly"
              :project-id="projectId"
              :active="shown('changes')"
              :refresh-tick="refreshTick"
              :can-edit="!review && tabs.some((tab) => tab.key === 'code')"
              :changes="changes"
              @edit-file="openInFiles"
            />
            <template v-if="docked === 'changes'" #dock><slot name="dock" /></template>
          </WorkPane>
          <!-- 编辑器那一种摆法里左边那一栏：任务的文件树和这件任务改过的文件。 -->
          <WorkPane
            v-if="mounted.has(NAVIGATOR) && taskId"
            :shared="editorForm"
            :target="target(NAVIGATOR)"
            :pane-id="workPaneId(NAVIGATOR)"
            :shown="shown(NAVIGATOR)"
          >
            <TaskNavigator
              v-model:view="navigatorView"
              :files="taskFiles"
              :tree="taskTree"
              :search="taskSearch"
              :search-focus-tick="searchFocusTick"
              :changed="summary.changedFiles"
              :diffs="changes?.fileDiffs.value ?? []"
              :active-change="shown('changes') ? changes?.openPath.value ?? null : null"
              :read-only="changesReadOnly"
              :version="
                changes
                  ? {
                      currentTask: changes.currentTask.value,
                      fileSource: changes.fileSource.value,
                      refreshing: changes.refreshing.value,
                    }
                  : null
              "
              @select-version="changes?.selectVersion($event)"
              @refresh="changes?.loadAll({ silent: true })"
              @open-file="openFromNavigator"
              @open-line="openLineFromNavigator"
              @open-beside="openBeside"
              @open-change="openChange"
            />
          </WorkPane>
          <!-- 任务的工作副本：人在这里浏览、编辑芝士干活的那一份文件。读者打开它（页签「+」、
               点一个文件链接、「改动」里的「编辑」）才摆出来。 -->
          <WorkPane
            v-if="mounted.has('code')"
            :shared="editorForm"
            :target="target('code')"
            :pane-id="workPaneId('code')"
            :shown="shown('code')"
            :pane-class="enterClass('code')"
          >
            <TaskFilesHost
              ref="codeRef"
              :project-id="projectId"
              :task-id="taskId"
              :read-only="changesReadOnly"
              :active="shown('code')"
              :refresh-tick="refreshTick"
              :changed="summary.changedFiles"
              :phone="withChat"
              :agent-name="agentName"
              :files="taskFiles"
              :tree="editorForm || blocks ? null : taskTree"
              :light="blocks"
              :framed="editorForm"
              :language="taskLanguage"
              :agent-edit="agentEdit"
              @open-beside="openBeside"
              @person="follow.stop()"
            />
            <template v-if="docked === 'code'" #dock><slot name="dock" /></template>
          </WorkPane>
          <WorkPane
            v-if="mounted.has('preview')"
            :shared="editorForm"
            :target="target('preview')"
            :pane-id="workPaneId('preview')"
            :shown="shown('preview')"
            :pane-class="enterClass('preview')"
          >
            <PanelPreviewHost
              :submit-question="submitQuestion"
              :ask-personal="askPersonal"
              :topic-id="conversationId"
              :project-id="projectId"
              :active="shown('preview')"
              :refresh-tick="refreshTick"
              :agent-name="agentName"
              :members="members"
              :agent-handle="agentHandle"
              :can-comment="previewCanComment"
              @loaded="markPreviewSeen"
              @locate="emit('locate', $event)"
              @open-file="openFileTab"
              @mention-click="emit('mention-click', $event)"
            />
            <template v-if="docked === 'preview'" #dock><slot name="dock" /></template>
          </WorkPane>
          <!-- 这个房间的规则：到点或发生某件事时它自己开工。取数在新的一轮结束时跟一次
             （`refreshTick`）—— 芝士可能刚在房间里起草了一条。规则交回的结果文件点开
             在这一格里（`openFile` 先认它是不是房间自己的文件，再挑开哪一格）。 -->
          <WorkPane
            v-if="mounted.has('files')"
            :shared="editorForm"
            :target="target('files')"
            :pane-id="workPaneId('files')"
            :shown="shown('files')"
            :pane-class="enterClass('files')"
          >
            <RoomFilesPanelHost
              ref="roomFilesRef"
              :files="roomFiles"
              :topic-id="taskId ?? topicId"
              :seats-only="!!topic?.members_only"
              @open="openConversationFile"
            />
            <template v-if="docked === 'files'" #dock><slot name="dock" /></template>
          </WorkPane>
          <WorkPane
            v-if="mounted.has('routines')"
            :shared="editorForm"
            :target="target('routines')"
            :pane-id="workPaneId('routines')"
            :shown="shown('routines')"
            :pane-class="enterClass('routines')"
          >
            <RoutinePanelHost
              ref="routinesRef"
              :topic-id="topicId"
              :project-id="projectId"
              :room-title="topic?.title ?? ''"
              :routine-id="routineId ?? null"
              :refresh-tick="refreshTick"
              :agent-name="agentName"
              @open-file="openFile"
            />
            <template v-if="docked === 'routines'" #dock><slot name="dock" /></template>
          </WorkPane>
          <template v-for="id in terminals.ids.value" :key="TERMINAL_KEY + id">
            <WorkPane
              v-if="taskId && mounted.has(TERMINAL_KEY + id)"
              :shared="editorForm"
              :target="terminalTarget(id)"
              :pane-id="workPaneId(TERMINAL_KEY + id)"
              :shown="terminalShown(id)"
              :pane-class="enterClass(TERMINAL_KEY + id)"
            >
              <TerminalHost
                :task-id="taskId"
                :terminal-id="id"
                :active="terminalShown(id)"
                @named="terminals.named(id, $event)"
              />
            </WorkPane>
          </template>
          <template v-for="f in openFiles" :key="fileKey(f.path)">
            <WorkPane
              v-if="mounted.has(fileKey(f.path))"
              :shared="editorForm"
              :target="target(fileKey(f.path))"
              :pane-id="workPaneId(fileKey(f.path))"
              :shown="shown(fileKey(f.path))"
              :pane-class="enterClass(fileKey(f.path))"
            >
              <PanelDocHost
                v-if="f.document"
                :ref="(el: unknown) => keepDocRef(f.document!.id, el)"
                :topic="null"
                :document="{ ...f.document, projectId: projectId ?? topic?.project_id ?? '' }"
                :activity-tick="activityTick"
                :agent-name="agentName"
                :agent-handle="agentHandle"
                :members="members"
                :topic-list="topicList"
                @titled="retitle(f.document!.id, $event)"
                @share="docActions?.share(f.document!.id)"
                @move="docActions?.move(f.document!.id)"
                @delete="docActions?.remove(f.document!)"
                @open-topic="(id: string, block?: string) => emit('open-topic', id, block)"
                @mention-click="emit('mention-click', $event)"
              />
              <ProjectFileTab
                v-else-if="f.project"
                :project-id="projectId ?? topic?.project_id ?? null"
                :channel-id="topicId"
                :path="f.path"
                :lines="f.project.lines"
                @open-task="emit('open-card', $event)"
                @navigate="emit('navigate', $event)"
              />
              <TaskFilesHost
                v-else-if="f.path.startsWith(WORK_TAB)"
                :project-id="projectId"
                :task-id="taskId"
                :read-only="changesReadOnly"
                :active="shown(fileKey(f.path))"
                :refresh-tick="refreshTick"
                :phone="withChat"
                :agent-name="agentName"
                :path="f.path.slice(WORK_TAB.length)"
              />
              <div v-else-if="f.skill" class="panel-skill">
                <slot :id="f.skill.id" name="skill" />
              </div>
              <PanelPreviewHost
                v-else
                :submit-question="submitQuestion"
                :ask-personal="askPersonal"
                :topic-id="conversationId"
                :project-id="projectId"
                :path="f.path"
                :active="shown(fileKey(f.path))"
                :refresh-tick="refreshTick"
                :agent-name="agentName"
                :members="members"
                :agent-handle="agentHandle"
                :can-comment="previewCanComment"
                @locate="emit('locate', $event)"
                @mention-click="emit('mention-click', $event)"
              />
            </WorkPane>
          </template>
        </div>
      </ErrorBoundary>
      <TopicAcceptCard
        v-if="reviewDock"
        :topic-id="topic.id"
        :task-id="taskId ?? undefined"
        :topic-status="topic.status"
      />
      <DocumentActions
        ref="docActions"
        :project-id="projectId ?? topic?.project_id ?? ''"
        @removed="documentRemoved"
        @moved="documentMoved"
      />
      <ConfirmDialog
        :model-value="!!askingTerminal"
        :title="t('work.room.terminal.closeTitle', { program: askingTerminal?.program ?? '' })"
        :confirm-label="t('work.room.terminal.close')"
        danger
        @update:model-value="askingTerminal = null"
        @confirm="confirmCloseTerminal"
      />
    </template>
  </div>
</template>

<style scoped>
/* What the conversation form's 文件 and 终端 blocks carry in their title bars after the name. */
.block-head__pick {
  display: inline-flex;
  flex: 0 1 auto;
  align-items: center;
  gap: 4px;
  min-width: 0;
  height: 26px;
  padding: 0 8px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text);
  font-size: 13px;
  cursor: pointer;
  transition: background-color var(--dur-quick) var(--ease-standard);
}
.block-head__pick:hover {
  background: var(--fill-2);
}
.block-head__pick-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.block-head__action {
  color: var(--muted);
}
.panel-skill {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 16px;
}
.work-panel {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  height: 100%;
  background: var(--surface);
}
.tabpane-chat {
  display: flex;
  width: 100%;
  min-height: 0;
  height: 100%;
}
.tabpane-slot {
  display: flex;
  width: 100%;
  min-height: 0;
}
.tabpane-in {
  animation: tabpane-in var(--dur-base) var(--ease-out);
}
.tabpane-in--right {
  --tabpane-from: 20px;
}
.tabpane-in--left {
  --tabpane-from: -20px;
}
@keyframes tabpane-in {
  from {
    opacity: 0;
    transform: translateX(var(--tabpane-from));
  }
}
@media (prefers-reduced-motion: reduce) {
  .tabpane-in {
    animation: none;
  }
}
.tabbody {
  position: relative;
  display: flex;
  flex: 1 1 auto;
  min-width: 0;
  min-height: 0;
  /* Panel tab switches cross-fade this block only (lib/viewTransition.ts). */
  view-transition-name: wp-tabbody;
}
/* 频道里审阅时这一栏套在频道那一栏的交付页签里：两块同名的内容区同时在屏幕上，浏览器会跳过
   整次过渡。外面那一栏照旧演，里面这一栏不演。 */
.tabbody--review {
  view-transition-name: none;
}
/* 每一格都占满这条 flex 行：按内容收缩的一格会让 Monaco 量到窄宽度后定死，面板右边空一条。 */
.tabbody > * {
  flex: 1 1 auto;
  min-width: 0;
}
/* 桌面上各格都传送进了布局区，这里只剩它们的出处，不占地方。 */
.tabbody--layout {
  flex: 0 0 auto;
  view-transition-name: none;
}
/* 挪进来的那 20px 不该撑出一条横向滚动。 */
.tabbody--phone {
  overflow: hidden;
}
</style>
