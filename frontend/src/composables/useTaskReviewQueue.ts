// 等审核的题目排成的一列：翻页读，通过或驳回哪一道就只动那一道。空间里的「待审核题目」
// （views/spaces/detail/AuditTask）和管理后台的「题目审核」（views/admin/AdminTasksPage）
// 都用它，两处只差从哪个接口读、往哪个接口写。
import type { Page, Task } from '@/types'

import { computed, ref } from 'vue'

import { usePaging } from '@/utils/paging'

import { axiosErrorMessage } from '@/api/axiosHttp'
import { ApiError } from '@/api/http'
import { t } from '@/i18n'
import { isForbidden, loadFailureReason } from '@/lib/loadFailure'
import { toast } from '@/lib/toast'

type ReviewBody = { approved: 'APPROVED' } | { approved: 'DISAPPROVED'; rejectReason: string }
type Fetch = (pageStart?: string) => Promise<{ data: Task[]; page: Page<string> }>

export function useTaskReviewQueue(fetch: Fetch, send: (taskId: number, body: ReviewBody) => Promise<unknown>) {
  // 服务端按「跳过几条」翻页，而审掉的已经不在队列里了：手上的总是队列最前面那几道，所以下一
  // 页从手上有几道接着要，照服务端上次给的数会漏掉几道。
  const held = (): number => tasks.value.length
  const {
    data: tasks,
    error,
    refresh,
    loadMore,
    hasMore,
    refreshing,
    loadingMore,
    total,
  } = usePaging<Task, void, string>((pageStart) => fetch(pageStart && String(held())))

  // 读失败时 `tasks` 是空的，光看「一条都没有」分不出读失败；只有没东西可显示时才换成错误，
  // 翻页失败时上面那些条目还在。
  const failed = computed(() => error.value !== null && tasks.value.length === 0)
  const errorReason = computed(() => loadFailureReason(error.value))
  const forbidden = computed(() => isForbidden(error.value))

  /** 正在交的那几道：几道可以同时在路上，各转各的。 */
  const reviewing = ref<number[]>([])

  /** 审完的那一道离开列表，其余的留在原处。手上这几道审完了、后面还有，才再取。 */
  function drop(taskId: number) {
    const left = tasks.value.filter((task) => task.id !== taskId)
    if (left.length < tasks.value.length) total.value = Math.max(0, total.value - 1)
    tasks.value = left
    if (left.length) return
    error.value = null
    if (hasMore.value) void refresh()
  }

  async function review(taskId: number, body: ReviewBody): Promise<void> {
    if (reviewing.value.includes(taskId)) return
    reviewing.value = [...reviewing.value, taskId]
    try {
      await send(taskId, body)
      drop(taskId)
    } catch (e) {
      // 这道题已经被删了：再点也审不了，不留在队列里。
      if (e instanceof ApiError && e.status === 404) drop(taskId)
      throw e
    } finally {
      reviewing.value = reviewing.value.filter((id) => id !== taskId)
    }
  }

  async function approve(task: Task) {
    try {
      await review(task.id, { approved: 'APPROVED' })
      toast.success(t('spaces.detail.auditTasks.approved', { name: task.name }))
    } catch (e) {
      // 服务端说了为什么不行（如「先审核更早的题」）就照说。
      toast.error(axiosErrorMessage(e, t('spaces.detail.auditTasks.reviewFailed')))
    }
  }

  /** 正在写驳回理由的那一道；非空即驳回框开着。没交上去时框和写好的理由都留着。 */
  const rejecting = ref<Task | null>(null)
  const rejectError = ref('')
  function askReject(task: Task | null) {
    rejectError.value = ''
    rejecting.value = task
  }
  async function reject(rejectReason: string) {
    const task = rejecting.value
    if (!task) return
    rejectError.value = ''
    try {
      await review(task.id, { approved: 'DISAPPROVED', rejectReason })
      rejecting.value = null
      toast.success(t('spaces.detail.auditTasks.rejected', { name: task.name }))
    } catch (e) {
      rejectError.value = axiosErrorMessage(e, t('spaces.detail.auditTasks.reviewFailed'))
    }
  }

  return {
    tasks,
    failed,
    errorReason,
    forbidden,
    refresh,
    loadMore,
    hasMore,
    refreshing,
    loadingMore,
    total,
    reviewing,
    approve,
    rejecting,
    rejectError,
    askReject,
    reject,
  }
}
