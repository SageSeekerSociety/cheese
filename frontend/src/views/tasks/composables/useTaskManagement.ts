import type { useTaskData } from './useTaskData'

import { useRoute, useRouter } from 'vue-router'

import { axiosErrorMessage } from '@/api/axiosHttp'
import { TaskBoardApi } from '@/api/taskBoard'
import { t } from '@/i18n'
import { toast } from '@/lib/toast'
import { useDialog } from '@/plugins/dialog'
import { listQueryOf } from '@/views/spaces/detail/taskListFilters'

export function useTaskManagement(taskDataModule: ReturnType<typeof useTaskData>) {
  const { taskData } = taskDataModule
  const route = useRoute()
  const router = useRouter()
  const dialogs = useDialog()

  const confirmDeleteTask = async () => {
    const task = taskData.value
    if (!task) return

    const confirmed = await dialogs
      .confirm(t('tasks.manage.deleteConfirm'), {
        title: t('tasks.manage.deleteConfirmTitle', { name: task.name }),
        confirmLabel: t('tasks.page.delete'),
        danger: true,
      })
      .wait()

    if (confirmed) {
      try {
        await TaskBoardApi.del(task.id)
        toast.success(t('tasks.manage.deleted'))
        router.replace({
          name: 'SpacesDetailTasksList',
          params: { spaceId: task.space?.id ?? route.params.spaceId },
          query: listQueryOf(route.query),
        })
      } catch (error) {
        toast.error(axiosErrorMessage(error, t('tasks.manage.deleteFailed')))
      }
    }
  }

  return {
    confirmDeleteTask,
  }
}
