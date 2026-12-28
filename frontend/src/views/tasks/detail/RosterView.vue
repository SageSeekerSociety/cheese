<template>
  <!-- 「领取者」页签的画面：批领取申请、评审提交、设截止、看逐版提交，都在这一张表里，按状态筛。
       取数和写操作在 `Roster.vue`，这里只报「对谁做什么」。 -->
  <div class="rs">
    <div class="rs__bar">
      <div v-roving-tabs class="rs__seg" role="tablist" :aria-label="t('tasks.roster.filterLabel')">
        <button
          v-for="f in filters"
          :key="f.key"
          type="button"
          role="tab"
          class="rs__seg-item"
          :class="{ 'rs__seg-item--on': filter === f.key }"
          :aria-selected="filter === f.key"
          @click="filter = f.key"
        >
          {{ f.label }}<RollingNumber :value="f.count" class="t-num" />
        </button>
        <SlidingMark kind="pill" class="rs__mark" />
      </div>
      <label class="rs__search">
        <v-icon size="16">mdi-magnify</v-icon>
        <input v-model="query" type="search" :placeholder="t('tasks.roster.search')" autocomplete="off" />
      </label>
    </div>

    <p v-if="loading" class="rs__note">{{ t('tasks.roster.loading') }}</p>
    <p v-else-if="denied" class="rs__note">{{ t('tasks.roster.denied') }}</p>
    <!-- 除了「不给你看」，还有一种「这次没读到」。原来两种合成了一条 catch，500 也被
         说成没权限 —— 出题人会去查自己的权限，而该做的是再试一次。 -->
    <BaseLoadError
      v-else-if="failed"
      class="rs__note"
      :title="t('tasks.roster.loadFailed')"
      :error="failureReason"
      @retry="emit('retry')"
    />
    <BaseEmptyState
      v-else-if="!visible.length"
      size="inline"
      align="center"
      class="rs__note"
      :title="rows.length ? t('tasks.roster.noMatch') : t('tasks.roster.empty')"
    />

    <BaseTable
      v-else
      class="rs__grid"
      :cols="cols"
      :label="t('tasks.roster.tableLabel')"
      :min-width="minWidth"
      :sort-key="sortKey"
      :sort-dir="sortDir"
      @sort="onSort"
    >
      <template #head>
        <tr>
          <BaseTableTh>{{ t('tasks.roster.col.who') }}</BaseTableTh>
          <BaseTableTh>{{ t('tasks.roster.col.claimedAt') }}</BaseTableTh>
          <BaseTableTh>{{ t('tasks.roster.col.status') }}</BaseTableTh>
          <BaseTableTh>{{ t('tasks.roster.col.latest') }}</BaseTableTh>
          <BaseTableTh>{{ t('tasks.roster.col.deadline') }}</BaseTableTh>
          <!-- 「额度用量」这一列谁都有：题目不按额度计分时它只是一个参考数。点表头
               排序，升序就是「用得少的在前」。 -->
          <BaseTableTh align="end" sort-key="credits">{{ t('tasks.roster.col.credits') }}</BaseTableTh>
          <!-- 「额度得分」只在评分要点里有额度那一行的题上画 —— 别的题没有这个分。 -->
          <BaseTableTh v-if="hasUsage" align="end" sort-key="usageScore">
            {{ t('tasks.roster.col.usageScore') }}
          </BaseTableTh>
          <!-- 「测试点」只在挂了测试点的题上画：每人最新一版通过几个。 -->
          <BaseTableTh v-if="hasTests" align="end" sort-key="tests">
            {{ t('tasks.judge.roster.col') }}
          </BaseTableTh>
          <BaseTableTh>
            <span class="rs__sr">{{ t('tasks.roster.col.ops') }}</span>
          </BaseTableTh>
        </tr>
      </template>
      <template v-for="row in sorted" :key="row.id">
        <tr
          class="rs__row"
          :data-status="row.status"
          @contextmenu="row.approved === 'APPROVED' && rowMenu.open(row.id, $event)"
        >
          <td>
            <button
              type="button"
              class="rs__who"
              :aria-expanded="expanded === row.id"
              :disabled="!row.hasDetails"
              @click="expanded = expanded === row.id ? null : row.id"
            >
              <UserAvatar
                class="rs__avatar"
                :size="22"
                :kind="row.teamSize ? 'org' : 'person'"
                :name="row.name"
                :seed="row.m.member?.username ?? ''"
                :avatar="row.m.member?.avatarId != null ? getAvatarUrl(row.m.member.avatarId) : ''"
              />
              <span class="rs__name">{{ row.name }}</span>
              <small v-if="row.teamSize" class="rs__small">{{ t('tasks.roster.teamSize', { n: row.teamSize }) }}</small>
              <FoldChevron
                v-if="row.hasDetails"
                :open="expanded === row.id"
                closed="down"
                :size="14"
                class="rs__chev"
              />
            </button>
          </td>
          <td class="rs__meta t-num">{{ day(row.claimedAt) }}</td>
          <td>
            <span class="rs__status" :class="`rs__status--${STATUS[row.status].tone}`">
              {{ t(STATUS[row.status].label) }}
            </span>
          </td>
          <td>
            <template v-if="row.latest">{{
              t('tasks.roster.latest', { n: row.latest.version, when: when(row.latest.createdAt) })
            }}</template>
            <span v-else class="rs__meta">—</span>
          </td>
          <td class="rs__meta t-num">{{ row.deadline ? day(row.deadline) : '—' }}</td>
          <td class="rs__credits t-num">
            <template v-if="row.credits != null">
              {{ fmtNum(row.credits) }}
              <span class="rs__meter" aria-hidden="true"><span :style="{ width: creditBar(row.credits) }" /></span>
            </template>
            <span v-else class="rs__meta">—</span>
          </td>
          <td v-if="hasUsage" class="rs__usage t-num">
            <template v-if="row.usage?.score != null">
              {{ t('tasks.roster.usageOf', { score: row.usage.score, points: row.usage.line?.points ?? 0 }) }}
              <span v-if="row.usage.final === false" class="rs__tag">{{ t('tasks.roster.tentative') }}</span>
            </template>
            <span v-else class="rs__meta">{{ t('tasks.roster.usageNotYet') }}</span>
          </td>
          <td v-if="hasTests" class="rs__usage t-num" data-testid="roster-tests-cell">
            <template v-if="row.judge?.state === 'done'">
              {{ t('tasks.judge.roster.passed', { n: row.judge.passedCases, total: row.judge.caseCount }) }}
            </template>
            <span v-else-if="row.judge?.state === 'failed'" class="rs__fail">{{ t('tasks.judge.roster.failed') }}</span>
            <span v-else-if="row.judge" class="rs__meta">{{ t('tasks.judge.roster.running') }}</span>
            <span v-else class="rs__meta">—</span>
          </td>
          <td>
            <div class="rs__ops">
              <template v-if="row.status === 'CLAIM_PENDING'">
                <BaseButton kind="primary" size="sm" :loading="busyId === row.id" @click="emit('approve', row.id)">
                  {{ t('tasks.roster.approve') }}
                </BaseButton>
                <BaseButton kind="ghost" size="sm" @click="openReject(row)">{{ t('tasks.roster.reject') }}</BaseButton>
              </template>
              <BaseButton v-else-if="row.status === 'REVIEW_PENDING'" kind="primary" size="sm" @click="openReview(row)">
                {{ t('tasks.roster.review') }}
              </BaseButton>
              <BaseButton v-else-if="row.latest" kind="ghost" size="sm" @click="openReview(row)">
                {{ t('tasks.roster.view') }}
              </BaseButton>
              <AdaptiveMenu v-if="row.approved === 'APPROVED'" v-bind="rowMenu.bind(row.id)" :actions="rowActions(row)">
                <template #activator="{ props: menu }">
                  <BaseButton v-bind="menu" icon="mdi-dots-horizontal" size="sm" :aria-label="t('tasks.roster.more')" />
                </template>
              </AdaptiveMenu>
            </div>
          </td>
        </tr>
        <FoldRow :open="expanded === row.id" :colspan="cols.length" class="rs__detail">
          <dl>
            <div v-if="row.m.realNameInfo?.realName">
              <dt>{{ t('tasks.roster.detail.realName') }}</dt>
              <dd>{{ realNameLine(row.m.realNameInfo) }}</dd>
            </div>
            <div v-if="row.m.teamMembers?.length">
              <dt>{{ t('tasks.roster.detail.teamMembers') }}</dt>
              <dd>
                <span v-for="(member, i) in row.m.teamMembers" :key="i" class="rs__member">
                  {{
                    member.isLeader ? t('tasks.roster.detail.leader', { name: memberName(member) }) : memberName(member)
                  }}
                </span>
              </dd>
            </div>
            <div v-if="row.m.phone">
              <dt>{{ t('tasks.roster.detail.phone') }}</dt>
              <dd>{{ row.m.phone }}</dd>
            </div>
            <div v-if="row.m.email">
              <dt>{{ t('tasks.roster.detail.email') }}</dt>
              <dd>{{ row.m.email }}</dd>
            </div>
            <div v-if="row.m.applyReason">
              <dt>{{ t('tasks.roster.detail.applyReason') }}</dt>
              <dd>{{ row.m.applyReason }}</dd>
            </div>
            <div v-if="row.m.personalAdvantage">
              <dt>
                {{ row.teamSize ? t('tasks.roster.detail.teamAdvantage') : t('tasks.roster.detail.personalAdvantage') }}
              </dt>
              <dd>{{ row.m.personalAdvantage }}</dd>
            </div>
          </dl>
        </FoldRow>
      </template>
    </BaseTable>
    <!-- 「额度用量」这几个字第一次出现在这里（评分要点那一页才有它的定义），所以表下
         补一句它算的是什么。 -->
    <p v-if="!loading && !denied && !failed && visible.length" class="rs__note rs__usage-note">
      {{ t('tasks.roster.usageNote') }}
    </p>
    <!-- 挂了测试点的题：改了测试点以后，把每人最新那一版按现在这一版再评一次。 -->
    <div v-if="hasTests && !loading && !denied && !failed && rows.length" class="rs__rejudge">
      <BaseButton
        kind="secondary"
        size="sm"
        prepend-icon="mdi-refresh"
        :loading="rejudging"
        data-testid="roster-rejudge"
        @click="rejudgeOpen = true"
        >{{ t('tasks.judge.rejudge.button') }}</BaseButton
      >
    </div>
    <ConfirmDialog
      v-model="rejudgeOpen"
      :title="t('tasks.judge.rejudge.title')"
      :confirm-label="t('tasks.judge.rejudge.confirm')"
      :loading="rejudging"
      @confirm="confirmRejudge"
    >
      {{ t('tasks.judge.rejudge.body') }}
    </ConfirmDialog>

    <AdaptiveDialog
      v-model="deadlineOpen"
      :title="t('tasks.roster.deadlineTitle')"
      :primary-label="t('tasks.roster.save')"
      :primary-disabled="!deadlineValue || saving"
      :primary-loading="saving"
      :close-disabled="saving"
      size="sm"
      @primary="saveDeadline"
    >
      <p class="rs__dialog-lead">{{ t('tasks.roster.deadlineFor', { name: selected?.name ?? '' }) }}</p>
      <v-text-field
        v-model="deadlineValue"
        type="datetime-local"
        variant="outlined"
        density="comfortable"
        :min="minDeadline"
        hide-details
      />
      <p v-if="saveError" role="alert" class="t-body c-danger rs__dialog-error">{{ saveError }}</p>
    </AdaptiveDialog>

    <AdaptiveDialog
      v-model="rejectOpen"
      :title="t('tasks.roster.rejectTitle')"
      :primary-label="t('tasks.roster.reject')"
      primary-danger
      :primary-loading="saving"
      :primary-disabled="saving"
      :close-disabled="saving"
      size="sm"
      @primary="confirmReject"
    >
      <p class="rs__dialog-lead">{{ t('tasks.roster.rejectLead', { name: selected?.name ?? '' }) }}</p>
      <v-textarea
        v-model="rejectReason"
        autocomplete="off"
        :label="t('tasks.roster.rejectReasonLabel')"
        variant="outlined"
        rows="3"
        counter="200"
        maxlength="200"
      />
      <p v-if="saveError" role="alert" class="t-body c-danger rs__dialog-error">{{ saveError }}</p>
    </AdaptiveDialog>
  </div>
</template>

<script setup lang="ts">
import type { SortDir } from '@/components/base/tableSort'
import type { MenuAction } from '@/components/common/menuAction'
import type {
  Task,
  TaskJudgeSummary,
  TaskMembership,
  TaskParticipantRealNameInfo,
  TaskRubricLine,
  TaskSubmissionReview,
  TaskTeamParticipantMemberSummary,
  TaskUsage,
} from '@/types'
import type { ReviewTarget } from '@/views/tasks/events'

import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import dayjs from 'dayjs'

import { getAvatarUrl } from '@/utils/materials'

import { useRowMenu } from '@/composables/useRowMenu'

import BaseButton from '@/components/base/BaseButton.vue'
import BaseEmptyState from '@/components/base/BaseEmptyState.vue'
import BaseLoadError from '@/components/base/BaseLoadError.vue'
import BaseTable from '@/components/base/BaseTable.vue'
import BaseTableTh from '@/components/base/BaseTableTh.vue'
import ConfirmDialog from '@/components/base/ConfirmDialog.vue'
import { compareBy } from '@/components/base/tableSort'
import AdaptiveDialog from '@/components/common/AdaptiveDialog.vue'
import AdaptiveMenu from '@/components/common/AdaptiveMenu.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import FoldChevron from '@/components/motion/FoldChevron.vue'
import FoldRow from '@/components/motion/FoldRow.vue'
import RollingNumber from '@/components/motion/RollingNumber.vue'
import SlidingMark from '@/components/motion/SlidingMark.vue'
import { memberName as rosterName } from '@/lib/agentNames'
import { calendarDaysAgo, clockTime, dayTimeText } from '@/lib/dateText'
import { vRovingTabs } from '@/lib/rovingTabs'
import { fmtNum } from '@/lib/usageFormat'

/** 一行的状态：先看领取申请批没批，批了再看最新那一版提交判没判。 */
type Status = 'CLAIM_PENDING' | 'CLAIM_REJECTED' | 'IN_PROGRESS' | 'REVIEW_PENDING' | 'PASSED' | 'FAILED'

// 第一列是谁来领的（名字、团队人数），吃剩下的宽度；其余定宽。
// 定宽按两种界面语言里最长的那一格量（格内左右各 16px）：状态是英文的
// 「Awaiting approval」，最新提交是「Version 12 · Yesterday 16:11」。格子不换行，
// 窄了字就压到下一列上。
// 「额度用量」那一格是右对齐的数字加一条迷你条；「额度得分」（只有按额度计分的题
// 才有）放着「86 / 20 暂定」这样一格。三条定宽按最长的量：`1,234,567` 配条、
// 「100 / 100 暂定」。下面按有没有额度那一行拼出真正的列宽。
const COL_BASE = [null, '104px', '140px', '208px', '104px']
const COL_CREDITS = '112px'
const COL_USAGE_SCORE = '104px'
const COL_TESTS = '96px'
const COL_OPS = '150px'

const STATUS: Record<Status, { label: string; tone: string }> = {
  CLAIM_PENDING: { label: 'tasks.roster.claimPending', tone: 'muted' },
  CLAIM_REJECTED: { label: 'tasks.roster.rejected', tone: 'muted' },
  IN_PROGRESS: { label: 'tasks.roster.inProgress', tone: 'muted' },
  REVIEW_PENDING: { label: 'tasks.roster.reviewPending', tone: 'warn' },
  PASSED: { label: 'tasks.roster.passed', tone: 'ok' },
  FAILED: { label: 'tasks.roster.failed', tone: 'danger' },
}

export type Latest = {
  submissionId: number
  version: number
  createdAt: number
  stage?: string | null
  review?: TaskSubmissionReview
}

type Row = {
  id: number
  m: TaskMembership
  name: string
  teamSize: number
  claimedAt: number
  deadline: number | null
  approved: TaskMembership['approved']
  status: Status
  latest: Latest | null
  hasDetails: boolean
  /** 这份领题用掉的额度；接口没给（比如老题）时是 `null`，那一格画「—」。 */
  credits: number | null
  /** 额度那一行算出来的分（`TaskUsage`）。题目不按额度计分时只有 `credits`。 */
  usage: TaskUsage | undefined
  /** 最新那一版最近一次评测的摘要；没挂测试点或没评测过是 undefined。 */
  judge: TaskJudgeSummary | undefined
}

const props = defineProps<{
  taskData: Task | null
  participants: TaskMembership[]
  /** participantId → 最新那一版提交。 */
  latestByParticipant: Map<number, Latest>
  /** submissionId → 那一版最近一次评测的摘要（挂了测试点的题才有）。 */
  judgeBySubmission?: Map<number, TaskJudgeSummary>
  loading: boolean
  /** 名单接口由服务端按 `task_roles.teaches` 把关；403 是「不给你看」，说的是这一句。 */
  denied: boolean
  /** 读失败，而且一行都没读到：画失败，不画「暂无领取者」。判断在 `Roster.vue`。 */
  failed: boolean
  /** 服务端给的那句原因，有就照原样显示。 */
  failureReason: string | null
  /** 正在批准的那一行。 */
  busyId: number | null
  /** 正在排「重新评测全部最新提交」。 */
  rejudging?: boolean
  /** 拒绝一份领取、设截止：返回 null 是成了，否则是没成的原因。对话框等它回来，
   *  成了才关，没成留着填的东西、把原因写在框里。 */
  reject: (id: number, reason: string) => Promise<string | null>
  deadline: (id: number, at: number) => Promise<string | null>
}>()

const emit = defineEmits<{
  approve: [id: number]
  /** 看谁的提交，以及这张表上还等着评审的那些人（照现在的筛选和排序）。 */
  review: [who: ReviewTarget & { waiting: ReviewTarget[] }]
  retry: []
  rejudge: []
}>()

const reviewTarget = (row: Row): ReviewTarget => ({ id: row.id, name: row.name, stage: row.latest?.stage })
function openReview(row: Row) {
  const waiting = sorted.value.filter((r) => r.status === 'REVIEW_PENDING').map(reviewTarget)
  emit('review', { ...reviewTarget(row), waiting })
}

const rejudgeOpen = ref(false)
/** 确认了就往上报、关掉确认框；排的时候表下那颗按钮转圈。 */
function confirmRejudge() {
  emit('rejudge')
  rejudgeOpen.value = false
}

const { t } = useI18n()
const rowMenu = useRowMenu<number>()

function displayName(m: TaskMembership): string {
  // 实名那一栏要的是老师点名的那个真名，不是查看者私下怎么叫这个人。
  if (props.taskData?.requireRealName && m.realNameInfo?.realName) return m.realNameInfo.realName
  // 其余照名册的规矩：设了个人备注就是备注，否则是他的公开名字。
  return (
    rosterName(m.member) ||
    (props.taskData?.submitterType === 'TEAM' ? t('tasks.roster.unknownTeam') : t('tasks.roster.unknownUser'))
  )
}

/** 实名那一行：姓名、学号、年级与班级，有几项写几项。 */
function realNameLine(info: TaskParticipantRealNameInfo): string {
  const cls = [info.grade && t('tasks.roster.detail.grade', { grade: info.grade }), info.className]
    .filter(Boolean)
    .join(' ')
  return [info.realName, info.studentId, cls].filter(Boolean).join(' · ')
}

function memberName(member: TaskTeamParticipantMemberSummary): string {
  if (props.taskData?.requireRealName && member.realNameInfo?.realName) {
    const id = member.realNameInfo.studentId
    return id
      ? t('tasks.roster.memberWithId', { name: member.realNameInfo.realName, id })
      : member.realNameInfo.realName
  }
  return member.name
}

function statusOf(m: TaskMembership, latest: Latest | undefined): Status {
  if (m.approved === 'NONE') return 'CLAIM_PENDING'
  if (m.approved === 'DISAPPROVED') return 'CLAIM_REJECTED'
  if (!latest) return 'IN_PROGRESS'
  // 还没判的那一版，接口回的是 `{ reviewed: false }` 而不是空：判没判只看 `reviewed`。
  if (!latest.review?.reviewed) return 'REVIEW_PENDING'
  return latest.review.detail.accepted ? 'PASSED' : 'FAILED'
}

/** 按领取时间倒序：最近领的在最上面。 */
const rows = computed<Row[]>(() =>
  [...props.participants]
    .sort((a, b) => b.createdAt - a.createdAt)
    .map((m) => {
      const latest = props.latestByParticipant.get(m.id)
      const usage = m.usage ?? undefined
      return {
        id: m.id,
        m,
        name: displayName(m),
        teamSize: m.teamMembers?.length ?? 0,
        claimedAt: m.createdAt,
        deadline: m.deadline,
        approved: m.approved,
        status: statusOf(m, latest),
        latest: latest ?? null,
        hasDetails: Boolean(
          m.realNameInfo?.realName ||
            m.teamMembers?.length ||
            m.phone ||
            m.email ||
            m.applyReason ||
            m.personalAdvantage
        ),
        credits: usage?.credits ?? null,
        usage,
        judge: latest ? props.judgeBySubmission?.get(latest.submissionId) : undefined,
      }
    })
)

/** 这道题的评分要点里有没有额度那一行。有就多画「额度得分」那一列。 */
const hasUsage = computed(() => (props.taskData?.rubric ?? []).some((line: TaskRubricLine) => line.kind === 'usage'))

/** 这道题挂没挂测试点。挂了就多画「测试点」那一列。 */
const hasTests = computed(() => (props.taskData?.testSuite?.length ?? 0) > 0)

// 列宽按有没有额度那一列拼出来；`min-width` 是各定宽列之和再加第一列的 136px
// （原来 `842px` 的算法 —— 见上面 `COL_BASE` 那段）。两处都由同一份列宽算，
// 表头和横滚下限不会飘开。
const cols = computed(() => [
  ...COL_BASE,
  COL_CREDITS,
  ...(hasUsage.value ? [COL_USAGE_SCORE] : []),
  ...(hasTests.value ? [COL_TESTS] : []),
  COL_OPS,
])
const minWidth = computed(() => {
  const fixed = cols.value.reduce((sum, width) => sum + (width ? Number.parseInt(width, 10) : 0), 0)
  return `${fixed + 136}px`
})

// ── 排序 ──────────────────────────────────────────────────────────────────────
// 只有「额度用量」和「额度得分」两列可点。用量按数字；得分没算出来（还没交、
// 或者提交时还没定）时是空值，`compareBy` 把空值一律放最后 —— 「没有」不是最小。

const sortKey = ref<string | null>(null)
const sortDir = ref<SortDir>('asc')

function pick(row: Row, key: string): unknown {
  if (key === 'credits') return row.credits
  if (key === 'usageScore') return row.usage?.score ?? null
  // 测试点按通过的比例排；没跑完、没评测的算空值，排最后。
  if (key === 'tests')
    return row.judge?.state === 'done' && row.judge.caseCount ? row.judge.passedCases / row.judge.caseCount : null
  return null
}

function onSort(key: string, dir: SortDir) {
  sortKey.value = key
  sortDir.value = dir
}

type FilterKey = 'all' | 'claim' | 'review' | 'passed' | 'rejected'
const filter = ref<FilterKey>('all')
const query = ref('')
const expanded = ref<number | null>(null)

const MATCH: Record<FilterKey, (r: Row) => boolean> = {
  // 「全部」是领取者：被拒绝的申请不算领了这道题，单独一格。
  all: (r) => r.status !== 'CLAIM_REJECTED',
  claim: (r) => r.status === 'CLAIM_PENDING',
  review: (r) => r.status === 'REVIEW_PENDING',
  passed: (r) => r.status === 'PASSED',
  rejected: (r) => r.status === 'CLAIM_REJECTED',
}

const filters = computed(() => {
  const count = (key: FilterKey) => rows.value.filter(MATCH[key]).length
  const list: { key: FilterKey; label: string; count: number }[] = [
    { key: 'all', label: t('tasks.roster.all'), count: count('all') },
    { key: 'claim', label: t('tasks.roster.claimPending'), count: count('claim') },
    { key: 'review', label: t('tasks.roster.reviewPending'), count: count('review') },
    { key: 'passed', label: t('tasks.roster.passed'), count: count('passed') },
  ]
  const rejected = count('rejected')
  if (rejected || filter.value === 'rejected')
    list.push({ key: 'rejected', label: t('tasks.roster.rejected'), count: rejected })
  return list
})

const visible = computed(() => {
  const q = query.value.trim().toLowerCase()
  return rows.value.filter(
    (r) =>
      MATCH[filter.value](r) &&
      (!q || r.name.toLowerCase().includes(q) || (r.m.member?.name ?? '').toLowerCase().includes(q))
  )
})

/** 筛完再排：未点表头时是原来的「最近领的在最上面」。 */
const sorted = computed(() => compareBy(visible.value, sortKey.value, sortDir.value, pick))

/** 迷你条：以这一栏里最多的那份用量为满格。全是 0（或只有一行）时不画条 —— 满格
 *  的一条会让人以为「大家都用满了」。 */
const maxCredits = computed(() => Math.max(0, ...visible.value.map((r) => r.credits ?? 0)))

function creditBar(credits: number): string {
  if (maxCredits.value <= 0 || credits <= 0) return '0%'
  return `${Math.round((credits / maxCredits.value) * 100)}%`
}

function day(ms: number): string {
  return dayjs(ms).format(t('tasks.page.dateFormat'))
}

/** 什么时候提交的：今天和昨天说日词，更早给日期。跨年要带上年份。 */
function when(ms: number): string {
  const days = calendarDaysAgo(ms)
  if (days <= 0) return t('tasks.roster.today', { time: clockTime(ms) })
  if (days === 1) return t('tasks.roster.yesterday', { time: clockTime(ms) })
  return dayTimeText(ms)
}

// ── 拒绝与截止那两张对话框 ─────────────────────────────────────────────────────

const selected = ref<Row | null>(null)
const rejectOpen = ref(false)
const rejectReason = ref('')

/** 拒绝或设截止的请求在路上；没成时的原因。两张框不会同时开着，共用这一份。 */
const saving = ref(false)
const saveError = ref('')

/** 等请求回来：成了返回 true（由调用的一方关框），没成把原因留在框里。 */
async function settle(send: () => Promise<string | null>): Promise<boolean> {
  saving.value = true
  saveError.value = ''
  try {
    const failed = await send()
    saveError.value = failed ?? ''
    return !failed
  } finally {
    saving.value = false
  }
}

function openReject(row: Row) {
  selected.value = row
  rejectReason.value = ''
  saveError.value = ''
  rejectOpen.value = true
}

async function confirmReject() {
  const row = selected.value
  if (!row || saving.value) return
  if (await settle(() => props.reject(row.id, rejectReason.value))) rejectOpen.value = false
}

const deadlineOpen = ref(false)
const deadlineValue = ref('')
const minDeadline = computed(() => dayjs().format('YYYY-MM-DDTHH:mm'))

function rowActions(row: Row): MenuAction[] {
  return [
    {
      key: 'deadline',
      label: t('tasks.roster.setDeadline'),
      icon: 'mdi-calendar-clock-outline',
      onSelect: () => openDeadline(row),
    },
  ]
}

function openDeadline(row: Row) {
  selected.value = row
  deadlineValue.value = dayjs(row.deadline ?? dayjs().add(1, 'day').hour(23).minute(59)).format('YYYY-MM-DDTHH:mm')
  saveError.value = ''
  deadlineOpen.value = true
}

async function saveDeadline() {
  const row = selected.value
  if (!row || !deadlineValue.value || saving.value) return
  const at = dayjs(deadlineValue.value).valueOf()
  if (await settle(() => props.deadline(row.id, at))) deadlineOpen.value = false
}
</script>

<style scoped>
.rs__bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 12px;
  align-items: center;
  margin-bottom: 12px;
}

.rs__seg {
  position: relative;
  display: inline-flex;
  flex-wrap: wrap;
  padding: 2px;
  background: var(--fill-2);
  border-radius: var(--radius-md);
}

.rs__seg-item {
  position: relative;
  z-index: 1;
  display: inline-flex;
  gap: 6px;
  align-items: center;
  padding: 3px 12px;
  border-radius: var(--radius-sm);
  color: var(--muted);
  font-size: 13px;
  transition: color var(--dur-quick) var(--ease-standard);
}

.rs__seg-item > .t-num {
  color: var(--faint);
  font-size: 12px;
}

.rs__mark {
  box-shadow: 0 0 0 1px var(--line);
}

.rs__seg-item--on {
  color: var(--ink);
  font-weight: 600;
}

.rs__search {
  display: flex;
  flex: 1;
  gap: 6px;
  align-items: center;
  min-width: 180px;
  max-width: 260px;
  height: 32px;
  padding: 0 10px;
  border: 1px solid var(--line-2);
  border-radius: var(--radius-md);
  color: var(--faint);
}

.rs__search:focus-within {
  border-color: var(--muted);
}

.rs__search input {
  flex: 1;
  min-width: 0;
  color: var(--ink);
  font-size: 13px;
  outline: none;
}

.rs__note {
  margin: 24px 0;
  color: var(--muted);
  font-size: 13px;
  line-height: var(--lh-13);
}

/* 表下那句「额度是什么」：紧挨着表，所以上边距小；其余跟 `rs__note` 一样。 */
.rs__usage-note {
  margin: 10px 0 0;
  color: var(--faint);
}

/* 表格壳是 BaseTable；这里只留名册自己的：不换行、正文色。 */
.rs__grid td {
  color: var(--text);
  font-size: 13px;
  white-space: nowrap;
}

.rs__who {
  display: inline-flex;
  gap: 8px;
  align-items: center;
  color: var(--ink);
  text-align: left;
}

.rs__who:disabled {
  cursor: default;
}

/* 头像交给 UserAvatar：人画圆、团队画圆角方块（kind='org'），底色也由它按名字算。
   这里只管它在这一行里别被挤扁。 */
.rs__avatar {
  flex: none;
  font-size: 11px;
}

.rs__small,
.rs__chev,
.rs__fail {
  color: var(--danger-ink);
}

.rs__meta {
  color: var(--faint);
}

/* 额度那两格：右对齐（表头也是），数字用等宽的数字形。 */
.rs__credits,
.rs__usage {
  color: var(--text);
  text-align: end;
}

/* 迷你条：一格宽的细轨，按本栏最大用量填。轨和填都是安静的灰，只有长度说话 ——
   这一列是「谁用得多」，不需要颜色再加一层判断。`.rs__bar` 是顶上那条筛选栏，
   别同名。 */
.rs__meter {
  display: inline-block;
  width: 32px;
  height: 4px;
  margin-left: 8px;
  overflow: hidden;
  vertical-align: middle;
  background: var(--fill-2);
  border-radius: 2px;
}

.rs__meter > span {
  display: block;
  height: 100%;
  background: var(--muted);
}

/* 「暂定」：排名的分要等题目截止才定稿，在那之前它就是个小的灰字标记。 */
.rs__tag {
  margin-left: 6px;
  padding: 0 6px;
  color: var(--muted);
  font-size: 12px;
  line-height: var(--lh-12);
  background: var(--fill-2);
  border-radius: var(--radius-sm);
}

.rs__status--muted {
  color: var(--muted);
}

.rs__status--warn {
  color: var(--warn-ink);
}

.rs__status--ok {
  color: var(--ok-ink);
}

.rs__status--danger {
  color: var(--danger-ink);
}

.rs__ops {
  display: flex;
  gap: 6px;
  align-items: center;
  justify-content: flex-end;
}

.rs__detail {
  padding: 4px 8px 12px 38px;
  background: var(--fill);
  white-space: normal;
}

.rs__detail dl {
  display: grid;
  gap: 4px;
  margin: 0;
}

.rs__detail dl > div {
  display: flex;
  gap: 12px;
}

.rs__detail dt {
  flex: none;
  width: 64px;
  color: var(--muted);
}

.rs__detail dd {
  margin: 0;
}

.rs__member + .rs__member::before {
  content: '、';
}

/* 顿号只在中文里是列表分隔符；英文界面用逗号。<html lang> 随界面语言切换。 */
:lang(en) .rs__member + .rs__member::before {
  content: ', ';
}

.rs__sr {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
}

.rs__dialog-lead {
  margin: 0 0 12px;
  color: var(--text);
}
.rs__dialog-error {
  margin: 12px 0 0;
}
.rs__rejudge {
  display: flex;
  justify-content: flex-end;
  margin-top: 8px;
}
</style>
