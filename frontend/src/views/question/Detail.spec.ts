// 问题页的关注和表态：没成就说一声，页面上的状态不动；上一下还没回来，再点不重复发。
import type { Component } from 'vue'

import { defineComponent } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { cleanup, render } from '@testing-library/vue'
import dayjs from 'dayjs'
import relativeTime from 'dayjs/plugin/relativeTime'
import { createPinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  detail: vi.fn(),
  followQuestion: vi.fn(),
  unfollowQuestion: vi.fn(),
  attitudeQuestion: vi.fn(),
}))
const toastError = vi.hoisted(() => vi.fn())
vi.mock('@/api/questions', () => ({ QuestionApi: api }))
vi.mock('@/composables/useChosenAvatar', () => ({ ensureDefaultAvatarId: () => {}, isChosenAvatar: () => false }))
vi.mock('vuetify-sonner', () => ({ toast: { success: vi.fn(), error: toastError } }))

import Detail from './Detail.vue'

import { ApiError } from '@/api/http'
import i18n, { setLocale } from '@/i18n'

// main.ts 装的那个插件：页面上的「多久以前」靠它。
dayjs.extend(relativeTime)

const flush = () => new Promise((resolve) => setTimeout(resolve, 0))
let shown: { questionData: { is_follow: boolean; follow_count: number } }
let send: (event: string, ...args: unknown[]) => void
const Probe = defineComponent({
  props: ['questionData'],
  setup(props, { emit }) {
    shown = props as never
    send = emit
    return () => null
  },
})

async function mount() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/questions/:questionId', component: Detail as Component }],
  })
  await router.push('/questions/9')
  render(
    { template: '<router-view />' },
    { global: { plugins: [router, createPinia(), i18n], stubs: { DetailView: Probe } } }
  )
  await flush()
}

beforeEach(() => {
  setLocale('zh-CN')
  vi.resetAllMocks()
  api.detail.mockResolvedValue({
    question: {
      id: 9,
      title: '怎么读段错误',
      content: '{"blocks":[]}',
      created_at: 1,
      updated_at: 1,
      author: { id: 1, avatarId: 1 },
      is_follow: false,
      follow_count: 2,
      attitudes: {},
    },
  })
})
afterEach(cleanup)

describe('关注这个问题', () => {
  it('没成：说服务端那句原因，仍是没关注', async () => {
    api.followQuestion.mockRejectedValue(new ApiError(503, '服务暂时不可用'))
    await mount()
    send('toggleFollowQuestion')
    await flush()

    expect(toastError).toHaveBeenCalledWith('服务暂时不可用')
    expect(shown.questionData).toMatchObject({ is_follow: false, follow_count: 2 })
  })

  it('连点两下只关注一次，不会接着取消', async () => {
    let answer!: (value: { follow_count: number }) => void
    api.followQuestion.mockReturnValue(new Promise((resolve) => (answer = resolve)))
    api.unfollowQuestion.mockResolvedValue({ follow_count: 2 })
    await mount()
    send('toggleFollowQuestion')
    send('toggleFollowQuestion')
    answer({ follow_count: 3 })
    await flush()

    expect(shown.questionData).toMatchObject({ is_follow: true, follow_count: 3 })
  })
})
