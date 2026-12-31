/** 频道主线上的任务卡。
 *
 * 一件任务在主线上只有一张卡：从一条消息（或它的讨论串）出来的，挂在那条消息下面；单独
 * 新建的，是新建它的人在那一刻发出的一条。卡在原处变化，主线底部不再追加任何一行。
 *
 * 2026-08-11 09:04 一件活被拆到子话题，父话题这边**什么都没变**，于是房间照着自己那
 * 份清单又做了一遍同一件事（issue #314）：主线上看得见「这件事已经有任务了」是这里要
 * 钉住的。卡跟着它所在的那一块来（`/blocks` 每块带着 `tasks`），对话栏不读整个频道的
 * 任务清单。挂真实的 ChatPanel、喂真实的消息、从 DOM 上读结果。
 */
import type { RoomTask, Topic } from '../../cx_types'
import type { ChannelTask } from '../../lib/channelTasks'

import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { fireEvent, render } from '@testing-library/vue'
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

const listBlocks = vi.fn()
const listRoomTasks = vi.fn()

vi.mock('../../lib/libraryApi', async () => ({
  ...(await vi.importActual<typeof import('../../lib/libraryApi')>('../../lib/libraryApi')),
  listProjectLibrary: vi.fn().mockResolvedValue({ data: [], next: null }),
}))
vi.mock('../../api', async () => {
  const actual = await vi.importActual<typeof import('../../api')>('../../api')
  return {
    ...actual,
    getAgentControl: vi.fn().mockResolvedValue({ id: null, connected: false }),
    listTopicMembers: vi.fn().mockResolvedValue({ data: [], total: 0 }),
    listBlocks: (...a: unknown[]) => listBlocks(...a),
    // 只在补读时问：按块（`blocks`）或按 id（`ids`）。
    listRoomTasks: (...a: unknown[]) => listRoomTasks(...a),
    // 面板打开时顺手要的东西 —— 安静地给空答案。
    attachmentRawUrl: () => '',
    toggleReaction: vi.fn(),
  }
})

import ChatPanel from '../ChatPanel.vue'

import i18n, { setLocale } from '@/i18n'
import { loadMarkdownReader } from '@/test/markdownReader'

let seq = 0
/** 每个用例一个新房间 id —— 时间线窗口有个模块级缓存，共用 id 会串味。 */
function freshRoom(): string {
  seq += 1
  return `room-${seq}`
}

function room(id: string): Topic {
  return {
    id,
    project_id: 'p1',
    parent_id: null,
    title: 'issue 187',
    kind: 'topic',
    status: 'active',
    created_at: '2026-08-10T00:00:00Z',
  }
}

function message(roomId: string, id: string, createdAt: string, content: string) {
  return {
    id,
    conversation_id: roomId,
    kind: 'message',
    author_type: 'participant' as const,
    author: '张衡',
    content,
    created_at: createdAt,
  }
}

function work(
  roomId: string,
  id: string,
  title: string,
  createdAt: string,
  extra: Partial<ChannelTask> = {}
): ChannelTask {
  return {
    id,
    project_id: 'p1',
    room_id: roomId,
    title,
    status: 'open',
    created_at: createdAt,
    updated_at: createdAt,
    // 落哪一列、写哪句话，全由后端给。这一份用例不关心是哪一列，但字段必须在。
    presentation: { column: 'building', phrase: 'running' },
    ...extra,
  }
}

/** 「某某创建了任务」那一行：说这件任务在这里开始，带着它。 */
function created(roomId: string, id: string, createdAt: string, task: ChannelTask | null) {
  return {
    ...message(roomId, id, createdAt, `张衡 创建了任务「${task?.title ?? ''}」`),
    kind: 'event',
    author: 'system',
    author_type: 'platform' as const,
    meta: { platform: true, action: 'task_created', task_id: task?.id ?? 'gone' },
    tasks: task ? [task] : [],
  }
}

async function flush() {
  for (let i = 0; i < 8; i += 1) await new Promise((r) => setTimeout(r, 0))
}

/** 后端那份任务（补读时按 id、按块回答）：这几件。 */
function mountPanel(topic: Topic, tasks: RoomTask[] = []) {
  listRoomTasks.mockImplementation(async (_room: string, opts: { ids?: string[]; blocks?: string[] } = {}) => {
    const rows = tasks.filter(
      (task) =>
        (opts.ids ?? []).includes(task.id) ||
        (opts.blocks ?? []).includes(task.upgraded_from_block_id ?? '') ||
        (opts.blocks ?? []).length > 0
    )
    return { data: rows, total: rows.length }
  })
  const vuetify = createVuetify({ components, directives })
  return render(ChatPanel, {
    props: { topic, topicList: [topic] },
    global: { plugins: [vuetify, i18n] },
  })
}

/** 时间线上从上到下的行：消息记 block id，任务卡记 t:<任务id>。 */
function timelineOrder(container: Element): string[] {
  const rows = container.querySelectorAll('[data-mid],[data-testid="task-card"]')
  return Array.from(rows).map((el) => el.getAttribute('data-mid') ?? `t:${el.getAttribute('data-task-id')}`)
}

function card(container: Element, taskId: string): HTMLElement {
  return container.querySelector<HTMLElement>(`[data-testid="task-card"][data-task-id="${taskId}"]`)!
}

function status(container: Element, taskId: string): HTMLElement {
  return card(container, taskId).querySelector<HTMLElement>('[data-testid="task-card-status"]')!
}

beforeAll(() => {
  // Vuetify 的 layout/overlay 摸这个 API，happy-dom 没有。
  if (!('ResizeObserver' in globalThis)) {
    ;(globalThis as unknown as { ResizeObserver: unknown }).ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  }
  // 面板打开会连 WebSocket；这里只看渲染，给个不做事的替身。
  ;(globalThis as unknown as { WebSocket: unknown }).WebSocket = class {
    static OPEN = 1
    readyState = 0
    close() {}
    send() {}
  }
})

beforeEach(() => {
  // 标记上的字走文案目录，而 happy-dom 起步是英文。
  setLocale('zh-CN')
  vi.clearAllMocks()
})

beforeAll(loadMarkdownReader)

describe('频道主线上的任务卡', () => {
  it('单独新建的任务，卡在说它开始的那一行，夹在前后两条消息之间', async () => {
    const id = freshRoom()
    const task = work(id, 'sub-1', '进度层与记忆落地', '2026-08-11T09:04:31Z')
    listBlocks.mockResolvedValue({
      data: [
        message(id, 'b1', '2026-08-11T09:00:00Z', '这轮要做三项'),
        created(id, 'e1', '2026-08-11T09:04:31Z', task),
        message(id, 'b2', '2026-08-11T09:30:00Z', '第 2 项我来'),
      ],
      has_more: false,
    })

    const { container } = mountPanel(room(id))
    await flush()

    expect(timelineOrder(container)).toEqual(['b1', 't:sub-1', 'b2'])
    expect(card(container, 'sub-1').textContent).toContain('进度层与记忆落地')
    // 卡跟着那一行来：没有去读整个频道的任务清单。
    expect(listRoomTasks).not.toHaveBeenCalled()
  })

  // 一件任务不是地点：它没有 /topics/<id> 那一页，点它是在这个频道里打开那件任务。
  it('点卡 = 在这个频道里打开那件任务', async () => {
    const id = freshRoom()
    const task = work(id, 'sub-1', '进度层与记忆落地', '2026-08-11T09:04:31Z')
    listBlocks.mockResolvedValue({
      data: [message(id, 'b1', '2026-08-11T09:00:00Z', '开工'), created(id, 'e1', '2026-08-11T09:04:31Z', task)],
      has_more: false,
    })

    const { container, emitted } = mountPanel(room(id))
    await flush()

    await fireEvent.click(card(container, 'sub-1'))

    expect(emitted()['open-card']).toEqual([['sub-1']])
    expect(emitted()['open-topic']).toBeUndefined()
  })

  it('任务做完了，卡在原处改口', async () => {
    const id = freshRoom()
    const done = work(id, 'sub-1', '进度层与记忆落地', '2026-08-11T09:04:31Z', {
      status: 'closed',
      presentation: { column: 'done', phrase: 'completed' },
    })
    listBlocks.mockResolvedValue({
      data: [message(id, 'b1', '2026-08-11T09:00:00Z', '开工'), created(id, 'e1', '2026-08-11T09:04:31Z', done)],
      has_more: false,
    })

    const { container } = mountPanel(room(id))
    await flush()

    expect(status(container, 'sub-1').dataset.kind).toBe('closed')
    expect(timelineOrder(container)).toEqual(['b1', 't:sub-1'])
  })

  it('任务在等人审阅时，卡上说在等谁', async () => {
    const id = freshRoom()
    const waiting = work(id, 'sub-1', '进度层与记忆落地', '2026-08-11T09:04:31Z', {
      presentation: { column: 'needs_you', phrase: 'awaiting_review' },
      waiting_on: 'linxiao',
    })
    listBlocks.mockResolvedValue({
      data: [message(id, 'b1', '2026-08-11T09:00:00Z', '开工'), created(id, 'e1', '2026-08-11T09:04:31Z', waiting)],
      has_more: false,
    })

    const { container } = mountPanel(room(id))
    await flush()

    expect(status(container, 'sub-1').dataset.kind).toBe('review')
    expect(card(container, 'sub-1').textContent).toContain('待 linxiao 处理')
  })

  it('已经转成任务的消息不再给「转为任务」：再按什么也不会发生；别的消息照给', async () => {
    const id = freshRoom()
    const task = work(id, 'sub-1', '登录验证码', '2026-08-11T09:04:31Z', {
      upgraded_from_block_id: 'b1',
      from_thread: true,
    })
    listBlocks.mockResolvedValue({
      data: [
        { ...message(id, 'b1', '2026-08-11T09:00:00Z', '验证码收不到'), tasks: [task] },
        message(id, 'b2', '2026-08-11T09:30:00Z', '第 2 项我来'),
      ],
      has_more: false,
    })

    const { container, queryByRole } = mountPanel(room(id))
    await flush()
    const offered = async (mid: string) => {
      await fireEvent.mouseOver(container.querySelector(`[data-mid="${mid}"]`)!)
      await flush()
      return !!queryByRole('button', { name: '转为任务' })
    }

    expect(await offered('b1')).toBe(false)
    expect(await offered('b2')).toBe(true)
  })

  it('频道里没有任务时，时间线一如既往', async () => {
    const id = freshRoom()
    listBlocks.mockResolvedValue({
      data: [message(id, 'b1', '2026-08-11T09:00:00Z', '开工')],
      has_more: false,
    })

    const { container } = mountPanel(room(id))
    await flush()

    expect(container.querySelectorAll('[data-testid="task-card"]')).toHaveLength(0)
    expect(timelineOrder(container)).toEqual(['b1'])
  })

  // 一条消息可以出好几件任务：都挂在那条消息下面，主线上不在别处再记一笔。
  it('从一条消息出来的任务都挂在它下面，不在主线别处再出现', async () => {
    const id = freshRoom()
    const made = [
      work(id, 'sub-1', '表单字段精简', '2026-08-11T09:04:31Z', { upgraded_from_block_id: 'b1' }),
      work(id, 'sub-2', '学号格式校验', '2026-08-11T09:20:00Z', { upgraded_from_block_id: 'b1' }),
    ]
    listBlocks.mockResolvedValue({
      data: [
        { ...message(id, 'b1', '2026-08-11T09:00:00Z', '报名表单太长了'), tasks: made },
        message(id, 'b2', '2026-08-11T10:00:00Z', '好'),
      ],
      has_more: false,
    })

    const { container, emitted } = mountPanel(room(id))
    await flush()

    expect(timelineOrder(container)).toEqual(['b1', 't:sub-1', 't:sub-2', 'b2'])
    expect(container.querySelectorAll('[data-testid="task-created-post"]')).toHaveLength(0)
    await fireEvent.click(card(container, 'sub-2'))
    expect(emitted()['open-card']).toEqual([['sub-2']])
  })

  it('正文里 <#活的id> 写出活的标题，点下去打开那张卡；<#话题id> 仍然打开话题', async () => {
    const id = freshRoom()
    listBlocks.mockResolvedValue({
      data: [
        message(id, 'b1', '2026-08-11T09:10:00Z', '见 <#00000000-0000-4000-8000-000000000001>，另见 <#' + id + '>'),
      ],
      has_more: false,
    })

    // 那件活不在窗口里：按 id 问一次才知道它叫什么。
    const task = work(id, '00000000-0000-4000-8000-000000000001', '进度层与记忆落地', '2026-08-11T09:04:31Z')
    const { container, emitted } = mountPanel(room(id), [task])
    await flush()

    const chips = Array.from(container.querySelectorAll<HTMLElement>('.topic-ref'))
    const taskChip = chips.find((c) => c.dataset.topic === task.id)!
    expect(taskChip.textContent).toBe('#进度层与记忆落地')
    await fireEvent.click(taskChip)
    await fireEvent.click(chips.find((c) => c.dataset.topic === id)!)

    expect(emitted()['open-card']).toEqual([[task.id]])
    expect(emitted()['open-topic']).toEqual([[id]])
  })

  it('「派出一条活」那一行带一颗按钮，打开它派出去的那张卡', async () => {
    const id = freshRoom()
    listBlocks.mockResolvedValue({
      data: [
        {
          ...message(id, 'e1', '2026-08-11T09:04:32Z', '派出一条活：进度层与记忆落地'),
          kind: 'event',
          author: 'system',
          meta: { platform: true, action: 'split', task_id: 'sub-1' },
        },
      ],
      has_more: false,
    })

    const { getByText, emitted } = mountPanel(room(id))
    await flush()

    await fireEvent.click(getByText('查看任务'))

    expect(emitted()['open-card']).toEqual([['sub-1']])
  })
})

describe('讨论串里的任务卡', () => {
  // 规划讨论串里拆出去的几件：读讨论串的人在拆出它的那句话下面看得见拆出了什么。
  it('从一条回复拆出去的任务，挂在那条回复下面', async () => {
    const id = freshRoom()
    const thread = `${id}-thread`
    const reply = { ...message(thread, 'r1', '2026-08-11T09:10:00Z', '短信接口单独做一件'), conversation_id: thread }
    const split = work(id, 'sub-sms', '短信接口', '2026-08-11T09:11:00Z', {
      upgraded_from_block_id: 'root',
      source_block_id: 'r1',
    })
    listBlocks.mockResolvedValue({
      data: [reply, { ...message(thread, 'r2', '2026-08-11T09:20:00Z', '好'), conversation_id: thread }].map((b) =>
        b.id === 'r1' ? { ...b, tasks: [split] } : b
      ),
      has_more: false,
    })
    const vuetify = createVuetify({ components, directives })
    const { container } = render(ChatPanel, {
      props: { topic: room(id), topicList: [room(id)], conversationId: thread },
      global: { plugins: [vuetify, i18n] },
    })
    await flush()

    expect(timelineOrder(container)).toEqual(['r1', 't:sub-sms', 'r2'])
  })
})
