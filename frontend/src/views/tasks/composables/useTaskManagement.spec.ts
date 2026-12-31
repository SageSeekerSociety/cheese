// 删掉一道题之后人回到这个空间的题目列表，列表的筛选还在；没删成就留在原处。
import { defineComponent, ref } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { cleanup, render } from '@testing-library/vue'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

const del = vi.fn()
vi.mock('@/api/taskBoard', () => ({ TaskBoardApi: { del: (...a: unknown[]) => del(...a) } }))
vi.mock('@/plugins/dialog', () => ({ useDialog: () => ({ confirm: () => ({ wait: async () => true }) }) }))
vi.mock('vuetify-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

import { useTaskManagement } from './useTaskManagement'

const Blank = { template: '<div />' }

async function remove() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'HomeDefault', component: Blank },
      { path: '/spaces/:spaceId/tasks', name: 'SpacesDetailTasksList', component: Blank },
      { path: '/spaces/:spaceId/tasks/:taskId', name: 'TasksDetail', component: Blank },
    ],
  })
  await router.push('/spaces/11/tasks/7?category=3')
  let confirmDeleteTask!: () => Promise<void>
  render(
    defineComponent({
      setup() {
        const taskData = ref({ id: 7, name: '题', space: { id: 11 } })
        ;({ confirmDeleteTask } = useTaskManagement({ taskData } as never))
        return () => null
      },
    }),
    { global: { plugins: [router] } }
  )
  await confirmDeleteTask()
  await new Promise((resolve) => setTimeout(resolve, 0))
  return router.currentRoute.value
}

beforeEach(() => {
  del.mockReset().mockResolvedValue(undefined)
})
afterEach(cleanup)

it('goes back to the same list the task was opened from', async () => {
  expect((await remove()).fullPath).toBe('/spaces/11/tasks?category=3')
})

it('stays on the task when it could not be deleted', async () => {
  del.mockRejectedValue(new Error('down'))
  expect((await remove()).name).toBe('TasksDetail')
})
