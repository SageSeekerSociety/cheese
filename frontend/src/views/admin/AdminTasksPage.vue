<template>
  <AdminTasksPageView
    :tasks="queue.tasks.value"
    :failed="queue.failed.value"
    :error-reason="queue.errorReason.value"
    :forbidden="queue.forbidden.value"
    :loading-more="queue.loadingMore.value"
    :has-more="queue.hasMore.value"
    :refreshing="queue.refreshing.value"
    :total="queue.total.value"
    :reviewing="queue.reviewing.value"
    @retry="queue.refresh"
    @load-more="queue.loadMore"
    @approve="queue.approve"
    @reject="queue.askReject"
  />
  <RejectTaskDialog
    :task="queue.rejecting.value"
    :saving="!!queue.rejecting.value && queue.reviewing.value.includes(queue.rejecting.value.id)"
    :error="queue.rejectError.value"
    @close="queue.askReject(null)"
    @submit="queue.reject"
  />
</template>

<script setup lang="ts">
// 管理后台的「题目审核」（`/admin/tasks`）：平台管理员审所有空间里等审核的题，不必是
// 那个空间的管理员。翻页、通过、驳回和空间里的 `AuditTask.vue` 是同一套
// （`useTaskReviewQueue`）；画面在 `AdminTasksPageView.vue`。
import { onMounted } from 'vue'

import { useTaskReviewQueue } from '@/composables/useTaskReviewQueue'

import AdminTasksPageView from './AdminTasksPageView.vue'

import { TaskBoardApi } from '@/api/taskBoard'
import RejectTaskDialog from '@/views/spaces/detail/RejectTaskDialog.vue'

defineOptions({ name: 'AdminTasksPage' })

const queue = useTaskReviewQueue(
  async (pageStart) => {
    const data = await TaskBoardApi.unreviewedEverywhere(pageStart)
    return { data: data.tasks, page: data.page }
  },
  (taskId, body) => TaskBoardApi.reviewAsPlatformAdmin(taskId, body)
)

onMounted(queue.refresh)
</script>
