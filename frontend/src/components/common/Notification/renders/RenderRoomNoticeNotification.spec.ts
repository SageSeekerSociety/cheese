import type { Notification } from '@/types/apiNotifications'
import type { RenderedNotificationContent } from './NotificationRenderUtils'

import { defineComponent, h, ref } from 'vue'
import { render } from '@testing-library/vue'
import { beforeAll, expect, it } from 'vitest'

import RenderRoomNoticeNotification from './RenderRoomNoticeNotification.vue'

import i18n, { setLocale } from '@/i18n'

beforeAll(() => setLocale('zh-CN'))

// 平台在房间里说的、要人动手的那一句：标题是房间那一行（键 + 参数，按读者的语言
// 渲染），副标题说在哪个房间。卡一有决定，服务端把结局并进 `outcome`。
function notice(outcome?: string): Notification {
  return {
    id: 1,
    type: 'ROOM_NOTICE',
    read: true,
    createdAt: 0,
    entities: {},
    contextMetadata: {
      projectId: 'p1',
      topicId: 't1',
      topicTitle: '云端',
      message: { key: 'acceptReady', params: { pr: 7, reviewer: 'lz123y' } },
      ...(outcome ? { outcome } : {}),
    },
  }
}

function open(notification: Notification) {
  return render(RenderRoomNoticeNotification, {
    props: { notification },
    global: { plugins: [i18n] },
  })
}

it('an open notice says the room line and where it is', () => {
  const view = open(notice())

  expect(view.getByText('PR #7 可以合并了，等 lz123y 采纳')).toBeTruthy()
  expect(view.getByText('在「云端」')).toBeTruthy()
})

it('a settled notice says the outcome instead of still waiting', () => {
  const view = open(notice('accepted'))

  expect(view.getByText('在「云端」，已采纳')).toBeTruthy()
})

it('an outcome this build does not know still reads as settled', () => {
  const view = open(notice('superseded'))

  expect(view.getByText('在「云端」，已办结')).toBeTruthy()
})

it('a notice about a task opens the task, not the channel it sits in', () => {
  const about = notice()
  about.contextMetadata.taskId = 'k1'
  const shown = ref<{ content: RenderedNotificationContent } | null>(null)
  render(defineComponent({ render: () => h(RenderRoomNoticeNotification, { ref: shown, notification: about }) }), {
    global: { plugins: [i18n] },
  })

  expect(shown.value?.content.routerLink).toMatchObject({ name: 'workspace-task', params: { taskId: 'k1' } })
})
