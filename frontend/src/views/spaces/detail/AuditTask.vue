<template>
  <AuditTaskView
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
// 待审核题目这一页的容器：按空间翻页读、通过、驳回（`useTaskReviewQueue`）。画面在
// `AuditTaskView.vue`（场景规则见 docs/manual/dev/scenes.md）。
import type { Task } from '@/types'

import { watch } from 'vue'
import { storeToRefs } from 'pinia'

import { createEmptyResult } from '@/utils/paging'

import { useSpaceData } from '@/composables/useSpaceData'
import { useTaskReviewQueue } from '@/composables/useTaskReviewQueue'

import AuditTaskView from './AuditTaskView.vue'
import RejectTaskDialog from './RejectTaskDialog.vue'

import { TaskBoardApi } from '@/api/taskBoard'
import { useSpaceStore } from '@/stores/space'

const spaceStore = useSpaceStore()
const spaceData = useSpaceData()
const { currentSpaceId } = storeToRefs(spaceStore)

const queue = useTaskReviewQueue(
  async (pageStart) => {
    if (!currentSpaceId.value) {
      return createEmptyResult<Task, string>()
    }
    const data = await TaskBoardApi.list({
      space: currentSpaceId.value,
      pageStart: pageStart,
      sort_by: 'createdAt',
      sort_order: 'asc',
      approved: 'NONE',
      queryTopics: true,
      querySpace: true,
      // 这一屏要显示「提交要求」，而列表默认不带那张表单 —— 不点名要，
      // 底下那块永远走「无提交要求」那一支。
      querySubmissionSchema: true,
    })
    return { data: data.tasks as Task[], page: data.page }
  },
  async (taskId, body) => {
    await TaskBoardApi.update(taskId, body)
    void spaceData.fetchPendingAuditCount()
  }
)

// The space is known only once the space layout has loaded it; opened cold
// (the address typed in, a reload) this page mounts first. Load when it is
// known, and again if it changes.
watch(
  currentSpaceId,
  (id) => {
    if (id) queue.refresh()
  },
  { immediate: true }
)
</script>
