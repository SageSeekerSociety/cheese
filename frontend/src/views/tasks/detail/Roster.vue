<template>
  <RosterView
    :task-data="taskData"
    :participants="participants"
    :latest-by-participant="latestByParticipant"
    :judge-by-submission="judgeBySubmission"
    :loading="loading"
    :denied="denied"
    :failed="failed"
    :failure-reason="failureReason"
    :busy-id="busyId"
    :rejudging="rejudging"
    :reject="reject"
    :deadline="setDeadline"
    @approve="approve"
    @retry="load"
    @rejudge="rejudge"
    @review="events.emit('review-participant', $event)"
  />
</template>

<script setup lang="ts">
// 「领取者」页签：取名单与提交、批领取申请、设截止；画面在 `RosterView.vue`。
// 逐版评审那张对话框挂在题目详情那一层（它自己取数），这里只在总线上说要看谁的。
// 这里批了、拒了、改了截止，或者那张对话框里判了一版，都在总线上发 `participation-changed`：
// 这里听见了重读名单，题目页听见了重读我自己那一份（出题人也可能领了自己的题）。
import type { Task, TaskJudgeSummary, TaskMembership } from '@/types'
import type { Latest } from './RosterView.vue'

import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'

import RosterView from './RosterView.vue'

import { axiosErrorMessage } from '@/api/axiosHttp'
import { SpacesApi } from '@/api/spaces'
import { TaskBoardApi } from '@/api/taskBoard'
import { isForbidden, loadFailureReason } from '@/lib/loadFailure'
import { toast } from '@/lib/toast'
import { readJudgeSummaries, rejudgeLatest } from '@/views/tasks/composables/useTaskJudge'
import { useEvents } from '@/views/tasks/events'

const props = defineProps<{
  taskData: Task | null
}>()

const { t } = useI18n()
const route = useRoute()
const events = useEvents()

const participants = ref<TaskMembership[]>([])
const latestByParticipant = ref(new Map<number, Latest>())
/** 挂了测试点的题：每人最新那一版的评测摘要（「测试点」那一列）。 */
const judgeBySubmission = ref(new Map<number, TaskJudgeSummary>())
const loading = ref(true)
/** 名单没读出来时的那个错。403 是「不给你看」，其余是「这次没读到」——在下面分开。 */
const loadError = ref<unknown>(null)
const busyId = ref<number | null>(null)

// 是「不给你看」还是「这次没读到」，在这里判：画面只拿布尔值和那句话，不认状态码。
const denied = computed(() => isForbidden(loadError.value))
const failed = computed(() => loadError.value !== null && participants.value.length === 0)
const failureReason = computed(() => loadFailureReason(loadError.value))

async function load() {
  const task = props.taskData
  if (!task) return
  // 上一次的失败不许留到这一次：重新问一次，屏幕上先干净。
  loadError.value = null
  try {
    const [rosterRes, subsRes] = await Promise.all([
      TaskBoardApi.getParticipants(task.id, { queryRealNameInfo: true, queryTeamInfo: true }),
      SpacesApi.getSubmissionQueue(Number(route.params.spaceId), { taskId: task.id, pageSize: 200 }),
    ])
    participants.value = rosterRes.participants ?? []
    // 同一人可能有多版：按 `version` 取最大的那一版 —— 要回答的永远是「现在这一版判没判」。
    const latest = new Map<number, Latest>()
    for (const s of subsRes.submissions ?? []) {
      const prev = latest.get(s.participantId)
      if (!prev || s.version > prev.version) {
        latest.set(s.participantId, {
          submissionId: s.id,
          version: s.version,
          createdAt: s.createdAt,
          stage: s.stage,
          review: s.review ?? undefined,
        })
      }
    }
    latestByParticipant.value = latest
    if (task.testSuite?.length) {
      judgeBySubmission.value = await readJudgeSummaries(
        task.id,
        [...latest.values()].map((entry) => entry.submissionId)
      )
    }
  } catch (error) {
    // 原来这里不看错是什么，一律画「只有出题人和管理员能看领取者」：接口 500 的时候，
    // 出题人会去查自己的权限 —— 方向就是错的。是「不给你看」还是「这次没读到」，
    // 上面那三个从这个错算出来的值分得开。
    loadError.value = error
  } finally {
    loading.value = false
  }
}

function nameOf(id: number): string {
  const m = participants.value.find((p) => p.id === id)
  return m?.member?.name ?? ''
}

/** 批准：这个人的截止时间由服务端在通过的那一刻定（申请制从这天起 N 天，直接开始的题
 *  是题目的截止日期），项目也在这时建出来。 */
async function approve(id: number) {
  const task = props.taskData
  if (!task) return
  busyId.value = id
  try {
    await TaskBoardApi.updateParticipant(task.id, id, { approved: 'APPROVED' })
    toast.success(t('tasks.roster.approved', { name: nameOf(id) }))
    events.emit('participation-changed')
  } catch (e) {
    // 服务端拒绝时说的那一句（比如名额已满）照原样给出题人看。
    toast.error(axiosErrorMessage(e, t('tasks.roster.approveFailed')))
  } finally {
    busyId.value = null
  }
}

/** 拒绝与设截止：成了返回 null，没成返回原因（服务端说了就是它那一句），写在对话框里。 */
async function reject(id: number, reason: string): Promise<string | null> {
  const task = props.taskData
  if (!task) return t('tasks.roster.rejectFailed')
  try {
    await TaskBoardApi.updateParticipant(task.id, id, { approved: 'DISAPPROVED', rejectReason: reason || undefined })
  } catch (e) {
    return axiosErrorMessage(e, t('tasks.roster.rejectFailed'))
  }
  toast.success(t('tasks.roster.rejectDone', { name: nameOf(id) }))
  events.emit('participation-changed')
  return null
}

async function setDeadline(id: number, at: number): Promise<string | null> {
  const task = props.taskData
  if (!task) return t('tasks.roster.deadlineFailed')
  try {
    await TaskBoardApi.updateParticipant(task.id, id, { deadline: at })
  } catch (e) {
    return axiosErrorMessage(e, t('tasks.roster.deadlineFailed'))
  }
  toast.success(t('tasks.roster.deadlineSaved'))
  events.emit('participation-changed')
  return null
}

const rejudging = ref(false)
/** 重新评测全部最新提交：排上几版、复用几版说一声，再重读「测试点」那一列。 */
async function rejudge() {
  const task = props.taskData
  if (!task || rejudging.value) return
  rejudging.value = true
  try {
    const counts = await rejudgeLatest(task.id)
    if (counts.queued + counts.reused === 0) toast.info(t('tasks.judge.rejudge.nothing'))
    else toast.success(t('tasks.judge.rejudge.done', { queued: counts.queued, reused: counts.reused }))
    await load()
  } catch (e) {
    toast.error(axiosErrorMessage(e, t('tasks.judge.rejudge.failed')))
  } finally {
    rejudging.value = false
  }
}

onMounted(() => events.on('participation-changed', load))
watch(() => props.taskData?.id, load, { immediate: true })
</script>
