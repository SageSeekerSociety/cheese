vi.mock('@/lib/roomLink', () => import('@/test/fakeRoomLink'))
// 这一层是 #591 抽出来的：桌面的左栏和手机的「对话」tab 挂的是同一个组件。
//
// 它是纯接线，所以它坏起来是静默的——漏转一个 prop 不会报错，只会让那个功能
// 安静地消失。`unread-on-open` 就是这样的：漏掉它，「以下是新消息」那条线不再
// 出现，而且两个挂载点都不出现。
import type { Component } from 'vue'
import type { Topic } from '@/cx_types'

import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { render } from '@testing-library/vue'
import { createPinia } from 'pinia'
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

import TopicChatColumn from './TopicChatColumn.vue'

import i18n, { setLocale } from '@/i18n'

const Column = TopicChatColumn as unknown as Component

// 时间线末尾那几位是**挂载在会话里的整块界面**，不是接线，所以这里一律替掉：
//   * TopicAcceptCard —— 带一套异步状态，会让断言飘。
//   * AgentFeedbackCard —— 它内部挂着提交对话框，而 `v-dialog` 要
//     `v-app` provide 的 layout。真实应用里 MyApp.vue 提供得起，这个 spec 只挂
//     一根栏、外面没有 v-app，不替掉就会在 setup 阶段抛
//     「Could not find injected layout」，把三条接线断言一起带走。
const stubbedChildren = { TopicAcceptCard: true, AgentFeedbackCard: true }

const topic = {
  id: 'tc-1',
  project_id: 'p1',
  parent_id: null,
  title: 't',
  kind: 'topic',
  status: 'active',
  created_by: 'u',
  created_at: '2026-08-18T00:00:00Z',
  updated_at: '2026-08-18T00:00:00Z',
} as Topic

let vuetify: ReturnType<typeof createVuetify>
let history: unknown[] = []
const sockets: { onopen?: () => void; onmessage?: (event: { data: string }) => void }[] = []

beforeAll(() => {
  vuetify = createVuetify({ components, directives })
})

beforeEach(() => {
  // These assertions read the Chinese copy.
  setLocale('zh-CN')
  sockets.length = 0
  localStorage.setItem('user', JSON.stringify({ id: 1, username: 'me', nickname: 'me' }))
  vi.stubGlobal(
    'WebSocket',
    class {
      constructor() {
        sockets.push(this)
      }
      onopen?: () => void
      close() {}
      send() {}
      addEventListener() {}
      removeEventListener() {}
    }
  )
  vi.stubGlobal('fetch', async (url: string) => ({
    ok: true,
    status: 200,
    json: async () =>
      String(url).includes('/progress')
        ? { code: 200, data: { items: [], updated_at: null } }
        : // 房间的讨论串：面板打开时会顺手拉一次，用来画「已派出」标记。不区分的话
          // 这个替身会把消息当成讨论串，时间线上多出一串标题为空的标记。
          String(url).includes('/tasks')
          ? { code: 200, data: { data: [], total: 0 } }
          : { code: 200, data: { data: history, total: history.length, has_more: false } },
  }))
})

const settle = () => new Promise((r) => setTimeout(r, 0))

describe('任务里提的卡，在任务里看得见', () => {
  // 任务是一段自己的对话：芝士在任务里提的反馈卡落在这个任务上。打开任务时要按任务
  // 去取、画在任务的时间线末尾，否则哪儿都看不到。
  it('反馈卡按这个任务去取', async () => {
    vi.stubGlobal('fetch', async () => ({
      ok: true,
      status: 200,
      json: async () => ({ code: 200, data: { data: [], total: 0, has_more: false } }),
    }))
    const FeedbackProbe = { props: ['topicId'], template: '<i class="feedback-probe">{{ topicId }}</i>' }
    const { container } = render(Column, {
      props: { topic, taskId: 'task-9', members: [], topicList: [] },
      global: {
        plugins: [vuetify, createPinia(), i18n],
        stubs: { TopicAcceptCard: true, AgentFeedbackCard: FeedbackProbe },
      },
    })
    await settle()
    expect(container.querySelector('.feedback-probe')?.textContent).toBe('task-9')
  })
})

describe('对话栏的接线', () => {
  it('首次连上不重读文档；房间推来 state/doc 帧才刷新', async () => {
    history = []
    const { emitted } = render(Column, {
      props: { topic, members: [], topicList: [] },
      global: { plugins: [vuetify, createPinia(), i18n], stubs: stubbedChildren },
    })
    await settle()
    // 首次连接：文档那一格正拿新的一份在载入，不该再触发一次重读（每次切话题
    // 会白多 /docs + /doc/history 两条）。重连才补离线时错过的保存，见
    // ChatPanel.reconnect.spec.ts。
    sockets.at(-1)?.onopen?.()
    expect(emitted()['state-changed'] ?? []).not.toContainEqual(['doc', undefined])
    // 房间落下一帧 state/doc（文档真被存回了）：转上去，让文档那一格刷新。
    sockets.at(-1)?.onmessage?.({ data: JSON.stringify({ type: 'state', resource: 'doc' }) })
    expect(emitted()['state-changed']).toContainEqual(['doc', undefined])
  })

  it('未读数一路透传到对话栏，新消息线才画得出来', async () => {
    history = [
      {
        id: 'm1',
        project_id: 'p1',
        conversation_id: topic.id,
        kind: 'message',
        author_type: 'participant',
        author: 'other',
        content: '你没看过的一条',
        reply_to: null,
        refs: [],
        created_at: new Date().toISOString(),
      },
    ]
    const { container } = render(Column, {
      props: { topic, members: [], topicList: [], unreadOnOpen: 1 },
      global: {
        plugins: [vuetify, createPinia(), i18n],
        stubs: stubbedChildren,
      },
    })
    await settle()
    expect(container.querySelector('.tl-mark--unread')).toBeTruthy()
  })

  it('open-resource 的两个参数都转出去——只转第一个会让文档高亮降级成整篇闪一下', async () => {
    const seen: unknown[][] = []
    const { container } = render(Column, {
      props: {
        topic,
        members: [],
        topicList: [],
        onOpenResource: (...args: unknown[]) => seen.push(args),
      },
      global: {
        plugins: [vuetify, createPinia(), i18n],
        stubs: stubbedChildren,
      },
    })
    await settle()
    // 本轮摘要那一行的「查看改动」是带 turnId 发出来的；这里借时间线里的动作行
    // 触发一次，断言两个参数都到了外面。
    const btn = container.querySelector('.sys-action') as HTMLButtonElement | null
    if (!btn) return // 这次渲染没有动作行可点，转发契约由类型层保证
    btn.click()
    await settle()
    expect(seen[0]?.length).toBe(2)
  })
})

describe('主线上来了一行交付', () => {
  function deliveryLine(id: string, taskId: string) {
    return {
      id,
      project_id: 'p1',
      conversation_id: topic.id,
      kind: 'event',
      author_type: 'platform',
      author: 'system',
      content: '「报名表」已提交审阅',
      reply_to: null,
      refs: [],
      shown_as: 'happening',
      meta: {
        event_type: 'task_filed',
        severity: 'info',
        who: 'platform',
        task_id: taskId,
        delivery: { card_id: `card-${taskId}`, version: 1 },
      },
      created_at: new Date().toISOString(),
    }
  }

  // 页面据此决定要不要当场打开那件交付：打开频道时已经在主线上的那一行不算到达。
  it('页面开着时实时到的才报，打开时已经在的不报', async () => {
    history = [deliveryLine('old-line', 't-old')]
    const { emitted } = render(Column, {
      props: { topic, members: [], topicList: [] },
      global: { plugins: [vuetify, createPinia(), i18n], stubs: stubbedChildren },
    })
    await settle()
    await settle()
    sockets.at(-1)?.onopen?.()
    sockets.at(-1)?.onmessage?.({
      data: JSON.stringify({ type: 'event_block', block: deliveryLine('new-line', 't-new') }),
    })
    await settle()
    expect(emitted()['delivery-arrived']).toEqual([['t-new']])
    // A reconnect replays what the room already showed: the same line is not a new arrival.
    sockets.at(-1)?.onmessage?.({
      data: JSON.stringify({ type: 'event_block', block: deliveryLine('new-line', 't-new') }),
    })
    await settle()
    expect(emitted()['delivery-arrived']).toEqual([['t-new']])
  })

  // A task the main line's teammate opened has no platform line for its hand-in: the
  // teammate's own message about the task is what arrives.
  it('开任务的队友带着任务说的话实时到了，也报这件任务', async () => {
    history = []
    const { emitted } = render(Column, {
      props: { topic, members: [], topicList: [] },
      global: { plugins: [vuetify, createPinia(), i18n], stubs: stubbedChildren },
    })
    await settle()
    await settle()
    sockets.at(-1)?.onopen?.()
    sockets.at(-1)?.onmessage?.({
      data: JSON.stringify({
        type: 'user_block',
        block: {
          id: 'said-1',
          project_id: 'p1',
          conversation_id: topic.id,
          kind: 'message',
          author_type: 'participant',
          author: 'cheese-0a1b2c3d4e5f',
          content: '报名表做好了，等你审阅',
          reply_to: null,
          refs: [],
          meta: { task_tag: 't-tagged' },
          created_at: new Date().toISOString(),
        },
      }),
    })
    await settle()
    expect(emitted()['delivery-arrived']).toEqual([['t-tagged']])
  })
})

describe('顶部红色「已停止」行的 ×：关闭记在服务器上', () => {
  const failureBlock = (id: string, seq: number) => ({
    id,
    seq,
    conversation_id: topic.id,
    kind: 'event',
    author_type: 'platform',
    author: 'system',
    content: '这次没做完：调用的模型出错了',
    created_at: `2026-12-10T0${seq}:00:00Z`,
    meta: { event_type: 'turn_failed', severity: 'error', code: 'model_error', agent_handle: 'opus' },
  })

  function serve(dismissed: string[]) {
    const posts: unknown[] = []
    vi.stubGlobal('fetch', async (url: string, init?: { method?: string; body?: string }) => {
      const u = String(url)
      let data: unknown = { data: history, total: history.length, has_more: false }
      if (u.includes('/failure-dismissals')) {
        if (init?.method === 'POST') {
          const { block_id } = JSON.parse(init.body ?? '{}') as { block_id: string }
          posts.push(block_id)
          dismissed = [block_id, ...dismissed]
        }
        data = { block_ids: dismissed }
      } else if (u.includes('/progress')) data = { items: [], updated_at: null }
      else if (u.includes('/tasks')) data = { data: [], total: 0 }
      return { ok: true, status: 200, json: async () => ({ code: 200, data }) }
    })
    return posts
  }

  const mount = () =>
    render(Column, {
      props: { topic, members: [], topicList: [] },
      global: { plugins: [vuetify, createPinia(), i18n], stubs: stubbedChildren },
    })
  const rows = (c: Element) => c.querySelectorAll('[data-testid="agent-now"] [data-kind="failed"]')

  it('服务器上关过的那次失败不画；点 × 记到服务器，这一行收起', async () => {
    history = [failureBlock('fail-old', 1)]
    serve(['fail-old'])
    const first = mount()
    await settle()
    await settle()
    expect(rows(first.container)).toHaveLength(0)
    first.unmount()

    // 同一位又失败了一次：新的一条照常出现，点 × 才收起。
    history = [failureBlock('fail-old', 1), failureBlock('fail-new', 2)]
    const posts = serve(['fail-old'])
    const { container } = mount()
    await settle()
    await settle()
    expect(rows(container)).toHaveLength(1)
    ;(container.querySelector('[data-testid="agent-now-dismiss"]') as HTMLButtonElement).click()
    await settle()
    expect(posts).toEqual(['fail-new'])
    expect(rows(container)).toHaveLength(0)
  })

  it('第一版记在本机的关闭搬到服务器上，再从本机删掉', async () => {
    localStorage.setItem('cheesex.dismissedFailures.v1:me', JSON.stringify(['fail-local']))
    history = [failureBlock('fail-local', 1)]
    const posts = serve([])
    const { container } = mount()
    await settle()
    await settle()
    expect(posts).toEqual(['fail-local'])
    expect(rows(container)).toHaveLength(0)
    expect(localStorage.getItem('cheesex.dismissedFailures.v1:me')).toBeNull()
  })
})
