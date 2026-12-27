<script setup lang="ts">
// 项目总览（画面）：进项目落在这一页。它答的是「这个项目怎么样了」——
//
// - 现状：AI 队友读项目写下的几句，最上面一整行（后端定什么时候重写）；
// - 项目目标：人写的那一份文档，只读地显示开头，改它去文档页；还空着时可以让 AI 队友
//   起草第一版；
// - 最近进展：最近两周发生了什么，按天排（后端从已有的事实算，`project_progress`）；
// - 谁在做什么：还在进行的任务按负责人分，等你的那几件用暖色写出来；
// - 做出了什么：交出去的东西，和网站。
//
// 「需要我处理」不在这一页另列一份：它只在首页「待办」一处，这里只在行上标出来。
// 数据和去处都由容器 ProjectOverview 给。
import type { ProjectSituation } from '@/api/projectProgress'
import type { ArtifactApi } from '@/components/ArtifactManifest.vue'
import type { ProjectLearning } from '@/components/overview/LearningPracticeCard.vue'
import type { LatestHandIn, SubmissionRequirement } from '@/components/overview/SubmissionRequirementsCard.vue'
import type { RoomTask } from '@/cx_types'
import type { TaskState } from '@/lib/taskState'
import type { TaskStage, TaskStageStatus } from '@/types'
import type { ProgressItem } from '@/types/projectProgress'

import { computed, defineAsyncComponent, ref } from 'vue'
import dayjs from 'dayjs'

import ArtifactManifest from '@/components/ArtifactManifest.vue'
import BaseLoadError from '@/components/base/BaseLoadError.vue'
import AppPage from '@/components/common/AppPage.vue'
import MarkdownView from '@/components/common/MarkdownView.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import FoldTransition from '@/components/motion/FoldTransition.vue'
import LearningPracticeCard from '@/components/overview/LearningPracticeCard.vue'
import OverviewDraftForm from '@/components/overview/OverviewDraftForm.vue'
import SituationCard from '@/components/overview/SituationCard.vue'
import SubmissionRequirementsCard from '@/components/overview/SubmissionRequirementsCard.vue'
import TaskStateMark from '@/components/task/TaskStateMark.vue'
import { t } from '@/i18n'
import { relTime } from '@/lib/relTime'
import { revisionSummary, STARTER_FILE, TASK_FOLDER } from '@/lib/taskRevision'
import { taskState } from '@/lib/taskState'
import { taskTitle } from '@/lib/topicState'

/** 从一道题领出来的项目截到哪一刻。 */
/** 从一道分阶段的题领出来的项目：每个阶段，和这个项目在每个阶段上走到哪一步。 */
export interface ChallengeStages {
  stages: TaskStage[]
  statuses: TaskStageStatus[]
}

/** 领题项目的「提交要求」卡要的东西；不是领题项目、或还没读到，是 null（不画这张卡）。 */
export interface ProjectSubmission {
  entries: SubmissionRequirement[]
  hasTests: boolean
  submittable: boolean
  latest: LatestHandIn | null
}

export interface ProjectStarter {
  /** 题目第几版的起始代码。 */
  revision: number
  /** 还在放进仓库、已经放好、没放成。 */
  state: 'pending' | 'done' | 'failed'
  /** 没放成的原因，已经按读的人的语言写好；别的时候是空的。 */
  reason: string
}

export interface ChallengeDeadline {
  /** 截止那一刻（毫秒）。 */
  at: number
  /** 是这份报名自己的截止（批准时定），而不是题目的截止。 */
  mine: boolean
}

const props = defineProps<{
  projectId: string
  projectName: string
  /** 项目目标现在写着什么；还没读到是 null。 */
  overviewText: string | null
  /** 从一道题领出来的项目截到哪一刻：批准过的报名是它自己的截止（`mine`），否则是题目
   *  的截止；不是领题开的项目、或读不到，是 null（不写这一行）。 */
  challengeDeadline?: ChallengeDeadline | null
  /** 题目分了阶段时，用阶段时间轴代替那一行截止时间；不分阶段是 null。 */
  challengeStages?: ChallengeStages | null
  /** 代码仓库从题目第几版的起始代码开始、放好了没有；没有起始代码、或读不到，是 null。 */
  starter?: ProjectStarter | null
  /** 提交要求卡；见 ProjectSubmission。 */
  submission?: ProjectSubmission | null
  /** 学情分析与巩固练习卡；见 ProjectLearning。 */
  learning?: ProjectLearning | null
  /** 「题目更新」那几行能不能点到题目的历史版本页：看的人看得到这道题的 `题目/` 才能。 */
  taskLinked?: boolean
  /** 最近进展；还没读到是 null。 */
  progress: ProgressItem[] | null
  progressFailed: boolean
  /** 项目的任务；还没读到是 null。没读到之前不写「0」也不写「暂无」。 */
  tasks: RoomTask[] | null
  /** 项目里进行中的任务有几个。和侧栏那一行的数字、频道卡片上是同一个数：由后端
   *  `underway_counts` 数，不从 `tasks` 自己凑（清单第 14 条）。 */
  underway: number
  names: Record<string, string>
  /** 频道 id → 坐在那个频道的队友叫什么；任务没单独指定队友时用它。 */
  roomAgentNames?: Record<string, string>
  avatars: Record<string, string>
  me: string
  artifactApi: ArtifactApi
  /** 现状；还没读到是 null。 */
  situation?: ProjectSituation | null
  agentName?: string
  agentHandle?: string | null
  /** 正在把起草的材料放进资料库、准备跳去起草。 */
  drafting?: boolean
  /** 上一次没起成的原因。 */
  draftError?: string | null
}>()

const emit = defineEmits<{
  'edit-overview': []
  /** 让 AI 队友起草项目目标：补充说明和要放进资料库的材料，两样都可以是空的。 */
  'draft-overview': [draft: { note: string; files: File[] }]
  'open-task': [task: { taskId: string; roomId: string }]
  // 鼠标左键按下去了：任务页的代码是懒加载的，等松开再下就白等这几十毫秒
  //（和侧栏任务行的 `press` 同一条）。
  'press-task': [task: { taskId: string; roomId: string }]
  'open-artifact': [artifactId: string]
  'all-tasks': []
  'retry-progress': []
  /** 看题目的第几版：题目页上的历史版本。 */
  'open-task-version': [version: number]
  /** 打开项目资料库里的「题目」文件夹。 */
  'open-task-folder': []
  /** 去题目页的提交表单。 */
  'go-submit': []
  /** 去这道题所在板的「我的学习洞察」。 */
  'open-learning': []
  /** 在这个项目里新建任务写代码。 */
  'new-task': []
}>()

// Only a project from a staged task shows the timeline, so the overview loads it
// only then: every other project's first paint does not wait on it.
const TaskStageTimeline = defineAsyncComponent(() => import('@/components/tasks/TaskStageTimeline.vue'))

const nameOf = (handle: string | null | undefined) => (handle ? props.names[handle] || handle : '')

// 按看的人自己的钟点写：同一时刻，题目页、问芝士和这里说的是同一天同一分钟。
const deadlineText = computed(() => {
  const d = props.challengeDeadline
  if (!d) return ''
  const when = dayjs(d.at).format(t('tasks.roster.dateTimeFormat'))
  return d.mine ? t('work.overview.myDeadline', { when }) : t('work.overview.taskDeadline', { when })
})

// ---- 起始代码：在放、放好了、没放成，各一句 ----
const starterText = computed(() => {
  const s = props.starter
  if (!s) return ''
  if (s.state === 'pending') return t('work.overview.starterPending', { n: s.revision })
  if (s.state === 'failed') return t('work.overview.starterFailed', { n: s.revision, reason: s.reason })
  return t('work.overview.starterFrom', { n: s.revision })
})

// ---- 现状：写成过、或者正在写，才有这一块 ----
const situationShown = computed(() => !!props.situation && (!!props.situation.content || props.situation.writing))

// ---- 起草项目目标：还空着时，点了才展开补充说明那一小块 ----
const draftOpen = ref(false)

// ---- 项目总览：只显示开头，长了可以展开 ----
const overviewOpen = ref(false)
const OVERVIEW_CLIP = 600
const overviewLong = computed(() => (props.overviewText ?? '').length > OVERVIEW_CLIP)

// ---- 最近进展：按天分组，先列最近几条 ----
const PROGRESS_FIRST = 8
const progressAll = ref(false)
const progressShown = computed(() => {
  const all = props.progress ?? []
  return progressAll.value ? all : all.slice(0, PROGRESS_FIRST)
})

function dayOf(iso: string): string {
  const at = new Date(iso)
  const today = new Date()
  const start = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
  const days = Math.round((start(today) - start(at)) / 86_400_000)
  if (days === 0) return t('work.overview.today')
  if (days === 1) return t('work.overview.yesterday')
  return t('work.overview.date', { month: at.getMonth() + 1, day: at.getDate() })
}
const progressDays = computed(() => {
  const days: { day: string; items: ProgressItem[] }[] = []
  for (const item of progressShown.value) {
    const day = dayOf(item.at)
    const last = days[days.length - 1]
    if (last && last.day === day) last.items.push(item)
    else days.push({ day, items: [item] })
  }
  return days
})
function progressTitle(item: ProgressItem): string {
  if (item.kind === 'version')
    return t('work.overview.versionOf', { name: item.artifactName, version: item.version ?? 0 })
  if (item.kind === 'revised')
    return t('work.overview.revisedOf', { version: item.version ?? 0, changes: revisionSummary(item.changes) })
  return taskTitle({ title: item.taskTitle, title_source: item.taskTitleSource })
}
/** 「题目更新」那一行，看的人点不到题目的历史版本页。 */
function opensNothing(item: ProgressItem): boolean {
  return item.kind === 'revised' && !props.taskLinked
}
function openProgress(item: ProgressItem) {
  if (item.kind === 'version' && item.artifactId) emit('open-artifact', item.artifactId)
  else if (item.kind === 'revised' && item.version) emit('open-task-version', item.version)
  else if (item.taskId && item.roomId) emit('open-task', { taskId: item.taskId, roomId: item.roomId })
}

// ---- 谁在做什么：还在进行、没停住的任务，按负责人分；我在最前 ----
const PER_PERSON = 4
const going = computed(() =>
  (props.tasks ?? []).filter((task) => task.status === 'open' && task.presentation.column !== 'done' && !task.stalled)
)
const people = computed(() => {
  const byOwner = new Map<string, RoomTask[]>()
  for (const task of going.value) {
    const owner = task.owner_handle ?? ''
    if (!byOwner.has(owner)) byOwner.set(owner, [])
    byOwner.get(owner)!.push(task)
  }
  const rank = (task: RoomTask) => (task.awaits_me ? 0 : task.presentation.phrase === 'running' ? 1 : 2)
  return [...byOwner.entries()]
    .map(([owner, list]) => ({ owner, tasks: [...list].sort((a, b) => rank(a) - rank(b)) }))
    .sort((a, b) => (a.owner === props.me ? -1 : b.owner === props.me ? 1 : b.tasks.length - a.tasks.length))
})
// 状态那一格和全部任务、频道里的卡是同一个记号（`lib/taskState.ts`）。
function stateOf(task: RoomTask): TaskState {
  return taskState(task, {
    viewer: props.me,
    nameOf,
    agentName:
      (task.agent_handle && props.names[task.agent_handle]) ||
      props.roomAgentNames?.[task.room_id] ||
      props.agentName ||
      '',
  })
}
</script>

<template>
  <AppPage :title="projectName" width="wide">
    <SituationCard
      v-if="situationShown && situation"
      class="ov-situation"
      :content="situation.content"
      :written-at="situation.written_at"
      :writing="situation.writing"
      :agent-name="agentName ?? ''"
      :agent-handle="agentHandle ?? null"
    />
    <SubmissionRequirementsCard
      v-if="submission && submission.entries.length + (submission.hasTests ? 1 : 0) > 0"
      :entries="submission.entries"
      :has-tests="submission.hasTests"
      :submittable="submission.submittable"
      :latest="submission.latest"
      @go-submit="emit('go-submit')"
      @new-task="emit('new-task')"
    />
    <LearningPracticeCard v-if="learning" :learning="learning" @open-learning="emit('open-learning')" />
    <div class="overview">
      <div class="overview__main">
        <!-- 项目目标：人写的那一份。显示文档本身，不替它排成字段。 -->
        <section class="ov-section" data-testid="overview-document">
          <div class="ov-head">
            <h2 class="ov-title">{{ t('work.overview.document') }}</h2>
            <button
              v-if="overviewText?.trim()"
              type="button"
              class="ov-link"
              data-testid="overview-edit"
              @click="emit('edit-overview')"
            >
              {{ t('work.overview.edit') }}
            </button>
          </div>
          <TaskStageTimeline
            v-if="challengeStages?.stages.length"
            class="ov-stages"
            :stages="challengeStages.stages"
            :statuses="challengeStages.statuses"
            data-testid="overview-stages"
          />
          <p v-else-if="deadlineText" class="ov-deadline t-body" data-testid="overview-deadline">
            {{ deadlineText }}
          </p>
          <p v-if="starterText" class="ov-deadline t-body" data-testid="overview-starter">
            {{ starterText }}
          </p>
          <p v-if="starter?.state === 'failed'" class="ov-deadline t-body c-muted" data-testid="overview-starter-next">
            <i18n-t keypath="work.overview.starterFailedNext" tag="span">
              <template #folder>
                <button
                  type="button"
                  class="ov-inline-link"
                  data-testid="overview-task-folder"
                  @click="emit('open-task-folder')"
                >
                  {{ t('work.overview.starterFolder', { folder: TASK_FOLDER }) }}
                </button>
              </template>
              <template #file>{{ STARTER_FILE }}</template>
            </i18n-t>
          </p>
          <template v-if="overviewText?.trim()">
            <div class="ov-doc" :class="{ 'ov-doc--clipped': overviewLong && !overviewOpen }" data-user-content>
              <MarkdownView class="md-content" :source="overviewText" />
            </div>
            <button
              v-if="overviewLong"
              type="button"
              class="ov-link"
              :aria-expanded="overviewOpen"
              @click="overviewOpen = !overviewOpen"
            >
              {{ overviewOpen ? t('work.overview.collapse') : t('work.overview.expand') }}
            </button>
          </template>
          <template v-else-if="overviewText !== null">
            <div class="ov-unwritten">
              <p class="ov-unwritten__text t-body c-muted">{{ t('work.overview.noDocument') }}</p>
              <p class="ov-unwritten__text t-body c-muted">{{ t('work.overview.documentHelps') }}</p>
              <div v-if="!draftOpen" class="ov-unwritten__actions">
                <button type="button" class="ov-link" data-testid="overview-write" @click="emit('edit-overview')">
                  {{ t('work.overview.write') }}
                </button>
                <button
                  v-if="agentName"
                  type="button"
                  class="ov-link"
                  data-testid="overview-draft"
                  @click="draftOpen = true"
                >
                  {{ t('work.overview.draft', { agent: agentName }) }}
                </button>
              </div>
            </div>
            <FoldTransition :open="draftOpen && !!agentName">
              <OverviewDraftForm
                :agent-name="agentName ?? ''"
                :busy="!!drafting"
                :error="draftError ?? null"
                @start="emit('draft-overview', $event)"
                @cancel="draftOpen = false"
              />
            </FoldTransition>
          </template>
        </section>

        <!-- 最近进展：最近两周的事，按天排。 -->
        <section class="ov-section" data-testid="overview-progress">
          <div class="ov-head">
            <h2 class="ov-title">{{ t('work.overview.progress') }}</h2>
          </div>
          <Transition name="m-reveal">
            <BaseLoadError
              v-if="progressFailed"
              :title="t('work.overview.progressFailed')"
              @retry="emit('retry-progress')"
            />
            <p v-else-if="progress?.length === 0" class="ov-empty t-body c-muted">
              {{ t('work.overview.noProgress') }}
            </p>
            <div v-else-if="progress" class="ov-days">
              <div v-for="group in progressDays" :key="group.day" class="ov-day">
                <h3 class="ov-day__label t-meta c-faint">{{ group.day }}</h3>
                <ul class="ov-events">
                  <li v-for="item in group.items" :key="`${item.kind}:${item.taskId ?? item.artifactId}:${item.at}`">
                    <!-- A 题目更新 row the reader cannot open is plain text, not a dead button. -->
                    <component
                      :is="opensNothing(item) ? 'div' : 'button'"
                      :type="opensNothing(item) ? undefined : 'button'"
                      class="ov-event"
                      :class="{ 'ov-event--still': opensNothing(item) }"
                      @click="opensNothing(item) || openProgress(item)"
                    >
                      <span class="ov-event__kind" :class="`ov-event__kind--${item.kind}`">
                        {{ t(`work.overview.kind.${item.kind}`) }}
                      </span>
                      <span class="ov-event__what t-body">
                        <!-- 写的人起的名字不翻译；版本那一句只有文件名是人写的。 -->
                        <span
                          class="ov-event__title"
                          :data-user-content="item.kind === 'version' ? item.artifactName : ''"
                          >{{ progressTitle(item) }}</span
                        >
                        <span v-if="item.by" class="c-faint">
                          · <span data-user-content>{{ item.byGithub ? item.by : nameOf(item.by) }}</span></span
                        >
                      </span>
                      <span class="ov-event__when t-meta c-faint">{{ relTime(item.at) }}</span>
                    </component>
                  </li>
                </ul>
              </div>
              <button
                v-if="progress.length > PROGRESS_FIRST && !progressAll"
                type="button"
                class="ov-link ov-more"
                @click="progressAll = true"
              >
                {{ t('work.overview.earlier') }}
              </button>
            </div>
          </Transition>
        </section>
      </div>

      <div class="overview__side">
        <!-- 谁在做什么：还在进行的任务按负责人分，等你的用暖色写出来。 -->
        <section class="ov-section" data-testid="overview-people">
          <div class="ov-head">
            <h2 class="ov-title">{{ t('work.overview.people') }}</h2>
            <button
              type="button"
              class="ov-link"
              data-testid="overview-all-tasks"
              :title="t('work.sidebar.underwayHint')"
              @click="emit('all-tasks')"
            >
              {{ tasks ? t('work.overview.allTasks', { count: underway }) : t('navigation.project.tasks') }}
            </button>
          </div>
          <p v-if="tasks && !people.length" class="ov-empty t-body c-muted">{{ t('work.overview.nobody') }}</p>
          <div v-for="person in people" :key="person.owner" class="ov-person">
            <div class="ov-person__who t-body">
              <UserAvatar
                :size="20"
                :name="nameOf(person.owner) || t('work.board.noAssignee')"
                :avatar="avatars[person.owner] || ''"
                :seed="person.owner"
              />
              <span class="ov-person__name" :data-user-content="person.owner ? '' : undefined">{{
                nameOf(person.owner) || t('work.board.noAssignee')
              }}</span>
              <span class="c-faint">{{ person.tasks.length }}</span>
            </div>
            <ul class="ov-person__tasks">
              <li v-for="task in person.tasks.slice(0, PER_PERSON)" :key="task.id">
                <button
                  type="button"
                  class="ov-task"
                  @click="emit('open-task', { taskId: task.id, roomId: task.room_id })"
                  @pointerdown="
                    $event.pointerType === 'mouse' &&
                      $event.button === 0 &&
                      emit('press-task', { taskId: task.id, roomId: task.room_id })
                  "
                >
                  <span class="ov-task__title t-body" :data-user-content="task.title || undefined">{{
                    taskTitle(task)
                  }}</span>
                  <TaskStateMark class="ov-task__state" :state="stateOf(task)" :emphasis="task.awaits_me === true" />
                </button>
              </li>
              <li v-if="person.tasks.length > PER_PERSON">
                <button type="button" class="ov-link ov-person__more" @click="emit('all-tasks')">
                  {{ t('work.overview.moreOf', { count: person.tasks.length - PER_PERSON }) }}
                </button>
              </li>
            </ul>
          </div>
        </section>

        <!-- 做出了什么：交出去的东西，和网站。 -->
        <section class="ov-section" data-testid="overview-made">
          <div class="ov-head">
            <h2 class="ov-title">{{ t('work.board.made') }}</h2>
          </div>
          <ArtifactManifest :project-id="projectId" :api="artifactApi" :names="names" />
        </section>
      </div>
    </div>
  </AppPage>
</template>

<style scoped>
.overview {
  container-type: inline-size;
  display: grid;
  grid-template-columns: minmax(0, 1fr) 340px;
  gap: 48px;
  padding-bottom: 32px;
}
.overview__main,
.overview__side {
  display: flex;
  flex-direction: column;
  gap: 32px;
  min-width: 0;
}
@media (width < 1000px) {
  .overview {
    grid-template-columns: minmax(0, 1fr);
    gap: 32px;
  }
}
.ov-section {
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.ov-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--line-2);
}
.ov-title {
  flex: 1 1 auto;
  margin: 0;
  font-size: 14px;
  line-height: var(--lh-14);
  font-weight: 600;
  color: var(--ink);
}
.ov-link {
  position: relative;
  align-self: flex-start;
  padding: 4px 0;
  border: 0;
  background: none;
  color: var(--accent-ink);
  font-family: inherit;
  font-size: 13px;
  line-height: var(--lh-13);
  cursor: pointer;
}
.ov-link:hover {
  text-decoration: underline;
}
.ov-link::after {
  /* 字小，点的地方不能也小：往四周扩出 44px 高的可点区域。 */
  content: '';
  position: absolute;
  inset: -12px -8px;
}
.ov-deadline {
  margin: 0 0 8px;
  color: var(--muted);
}
.ov-stages {
  margin: 0 0 16px;
}
.ov-situation {
  margin-bottom: 32px;
}
.ov-unwritten {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 12px 0;
}
.ov-unwritten__text {
  margin: 0;
}
.ov-unwritten__actions {
  display: flex;
  gap: 20px;
  margin-top: 4px;
}
.ov-empty {
  display: flex;
  align-items: center;
  gap: 12px;
  margin: 0;
  padding: 12px 0;
}
.ov-doc {
  position: relative;
  padding-top: 12px;
  color: var(--text);
}
.ov-doc--clipped {
  max-height: 240px;
  overflow: hidden;
}
.ov-doc--clipped::after {
  content: '';
  position: absolute;
  inset: auto 0 0;
  height: 56px;
  background: linear-gradient(transparent, var(--surface));
}
.ov-days {
  display: flex;
  flex-direction: column;
}
.ov-day__label {
  margin: 0;
  padding: 16px 0 4px;
  font-weight: 400;
}
.ov-events,
.ov-person__tasks {
  margin: 0;
  padding: 0;
  list-style: none;
}
.ov-event {
  display: grid;
  grid-template-columns: 56px minmax(0, 1fr) auto;
  gap: 12px;
  align-items: center;
  width: 100%;
  min-height: 44px;
  padding: 0;
  border: 0;
  border-bottom: 1px solid var(--line);
  background: transparent;
  color: var(--text);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: background-color var(--dur-quick) var(--ease-standard);
}
.ov-event:hover {
  background: var(--fill);
}
.ov-inline-link {
  padding: 0;
  border: 0;
  background: none;
  color: var(--accent-ink);
  font: inherit;
  cursor: pointer;
}

.ov-inline-link:hover {
  text-decoration: underline;
}

.ov-event--still {
  cursor: default;
}
.ov-event--still:hover {
  background: transparent;
}
.ov-event__kind {
  font-size: 13px;
  line-height: var(--lh-13);
  color: var(--muted);
}
.ov-event__kind--accepted,
.ov-event__kind--completed {
  color: var(--ok-ink);
}
.ov-event__kind--returned {
  color: var(--warn-ink);
}
.ov-event__kind--stalled,
.ov-event__kind--closed {
  color: var(--faint);
}
.ov-event__what {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ov-event__title {
  color: var(--ink);
}
.ov-event__when {
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.ov-more {
  margin-top: 8px;
}
.ov-person {
  padding: 12px 0;
  border-bottom: 1px solid var(--line);
}
.ov-person__who {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
  color: var(--ink);
}
.ov-person__name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ov-task {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-height: 44px;
  padding: 0 0 0 28px;
  border: 0;
  background: transparent;
  color: var(--text);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: background-color var(--dur-quick) var(--ease-standard);
}
.ov-task:hover {
  background: var(--fill);
}
.ov-task__title {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ov-task__state {
  flex-shrink: 0;
  font-size: 13px;
  line-height: var(--lh-13);
}
.ov-person__more {
  margin-left: 28px;
}
</style>
