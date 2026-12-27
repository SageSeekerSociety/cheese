<script setup lang="ts">
// 挂在一个频道下面的那一整块任务：点频道名前的箭头整块收起、展开；多一条、少一条时那一行
// 自己长出来、收掉，下面的频道跟着排版让位。不用 m-list 的脱出排版再滑：它外面的频道列表
// 已经在做同一件事，两层各滑一遍，位移会叠成两倍。只画，行上的事件原样交给父级。
import type { MenuCommand } from '@/commands'
import type { RowLight } from '@/lib/roomLight'
import type { TaskState } from '@/lib/taskState'
import type { RailTask } from './moreTasks'

import { vGuideAnchor } from '@/composables/useGuideAnchors'

import TopicRailTaskRow from './TopicRailTaskRow.vue'

import FoldTransition from '@/components/motion/FoldTransition.vue'

withDefaults(
  defineProps<{
    tasks: RailTask[]
    open: boolean
    /** 任务清单第一次到齐：直接就位，不演。 */
    still?: boolean
    depth?: number
    selectedTaskId?: string | null
    renamingTaskId?: string | null
    page?: boolean
    /** 新手引导要指第一条任务（只有「综合」那一块说）。 */
    guide?: boolean
    lightOf: (task: RailTask) => RowLight | null
    stateOf: (task: RailTask) => TaskState | null
    unreadOf: (id: string) => number
    actions: (task: RailTask) => MenuCommand[]
  }>(),
  { still: false, depth: 0, selectedTaskId: null, renamingTaskId: null, page: false, guide: false }
)

const emit = defineEmits<{
  select: [task: { roomId: string; taskId: string }]
  press: [task: { roomId: string; taskId: string }]
  commitRename: [task: RailTask, draft: string]
  cancelRename: []
}>()
</script>

<template>
  <FoldTransition :open="open">
    <TransitionGroup name="m-fold" :css="!still">
      <div v-for="(task, i) in tasks" :key="task.id" class="m-fold">
        <div class="m-fold__inner">
          <TopicRailTaskRow
            v-guide-anchor="guide && i === 0 ? 'task-row' : ''"
            :task="task"
            :depth="depth"
            :selected="task.id === selectedTaskId"
            :light="lightOf(task)"
            :state="stateOf(task)"
            :unread="unreadOf(task.id)"
            :actions="actions"
            :page="page"
            :renaming="renamingTaskId === task.id"
            @select="emit('select', $event)"
            @press="emit('press', $event)"
            @commit-rename="(draft: string) => emit('commitRename', task, draft)"
            @cancel-rename="emit('cancelRename')"
          />
        </div>
      </div>
    </TransitionGroup>
  </FoldTransition>
</template>
