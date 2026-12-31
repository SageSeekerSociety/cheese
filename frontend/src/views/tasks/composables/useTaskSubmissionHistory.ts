import type { TaskUsage } from '@/types'
import type { PostTaskSubmissionReviewRequestData } from '@/types/taskBoard'

import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { usePaging } from '@/utils/paging'

import { axiosErrorMessage } from '@/api/axiosHttp'
import { TaskBoardApi } from '@/api/taskBoard'
import { toast } from '@/lib/toast'

/**
 * 一版提交历史的取数与评审写入。
 *
 * 这些原来是 `TaskSubmissionHistory.vue` 自己做的：组件不许够到 API 层
 * （见 `.claude/rules/architecture.md`），所以取数和写评审搬到这里，组件只收 props、
 * 只发 `changed`。谁渲染它、判完之后谁要重读，由外面决定。
 *
 * `ids` 传 getter 而不是数字：切题/切领取者时（`props.taskId` 变了）取数要跟着换，
 * `usePaging` 的取数函数每次调用现取一次。`stage` 给了就只取这个阶段的提交：分了阶段的题
 * 每个阶段单独批改，「最新那一版」是这个阶段的。
 *
 * 额度（`usage`）是这份领题在这个阶段用掉的总量 + 那一行的分，和提交列表一起回来
 * （`usage_score.usage_of_claims`）—— 它不随翻页变，所以第一页记下就行。
 */
export function useTaskSubmissionHistory(
  ids: { taskId: () => number; participantId: () => number; stage?: () => string | null },
  onChanged: () => void = () => undefined
) {
  const { t } = useI18n()

  const usage = ref<TaskUsage | null>(null)

  const {
    data: submissions,
    refresh,
    loadMore,
    hasMore,
    refreshing,
    loadingMore,
    total,
  } = usePaging(async (pageStart) => {
    const res = await TaskBoardApi.listSubmissions(ids.taskId(), ids.participantId(), {
      allVersions: true,
      sort_by: 'createdAt',
      sort_order: 'desc',
      pageStart: pageStart,
      pageSize: 10,
      queryReview: true,
      stage: ids.stage?.() ?? undefined,
    })
    // 翻下一页时后端照旧把同一个 `usage` 放在顶层；以最后一页回的那份为准，
    // 免得先记了旧值再被翻页覆盖成空。
    usage.value = res.usage ?? usage.value
    return { data: res.submissions, page: res.page }
  })

  const latestSubmission = computed(() => submissions.value[0])

  /** 写下或改掉最新那一版的评审：判过的是改（PATCH），没判过的是写（POST）。判完/写坏了都重读一遍。
   *  交回「待评审的这一版判完了」：改已有的评审、没写成，都是 false。 */
  async function submitReview(values: PostTaskSubmissionReviewRequestData): Promise<boolean> {
    const latest = latestSubmission.value
    if (!latest) return false
    const patching = Boolean(latest.review && latest.review.reviewed)
    try {
      if (patching) {
        await TaskBoardApi.patchSubmissionReview(ids.taskId(), ids.participantId(), latest.id, values)
        toast.success(t('tasks.submissionHistory.reviewUpdated'))
      } else {
        await TaskBoardApi.postSubmissionReview(ids.taskId(), ids.participantId(), latest.id, values)
        toast.success(t('tasks.submissionHistory.reviewed'))
      }
      onChanged()
      return !patching
    } catch (error) {
      const failed = t(patching ? 'tasks.submissionHistory.reviewUpdateFailed' : 'tasks.submissionHistory.reviewFailed')
      toast.error(axiosErrorMessage(error, failed))
      console.error(error)
      return false
    } finally {
      refresh()
    }
  }

  /** 撤掉最新那一版的评审。 */
  async function cancelReview() {
    const latest = latestSubmission.value
    if (!latest || !latest.review) return
    try {
      await TaskBoardApi.deleteSubmissionReview(ids.taskId(), ids.participantId(), latest.id)
      toast.success(t('tasks.submissionHistory.reviewCanceled'))
      onChanged()
    } catch (error) {
      toast.error(axiosErrorMessage(error, t('tasks.submissionHistory.reviewCancelFailed')))
      console.error(error)
    } finally {
      refresh()
    }
  }

  return {
    submissions,
    latestSubmission,
    usage,
    refresh,
    loadMore,
    hasMore,
    refreshing,
    loadingMore,
    total,
    submitReview,
    cancelReview,
  }
}
