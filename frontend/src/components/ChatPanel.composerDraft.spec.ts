// 输入框里的东西属于它被打出来的那个话题。
//
// 切话题时输入框的状态整个留在原地，其中 replyTarget 指向的是**上一个话题**的
// 块——屏幕上看不出异常（本话题找不到父块就不画引用条），落库的 reply_to 却已经
// 跨话题了，而会话树是记忆和摘要重建的依据之一。
import type { Component } from 'vue'
import type { Block, Topic } from '@/cx_types'

import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { fireEvent, render, waitFor } from '@testing-library/vue'
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

import ChatPanel from './ChatPanel.vue'

import i18n, { setLocale } from '@/i18n'
import { clearComposerDrafts, loadComposerDraft, saveComposerDraft, saveUnsent } from '@/lib/composerDrafts'
import { composerText, fillComposer } from '@/test/composerInput'
import { loadMarkdownReader } from '@/test/markdownReader'

const Panel = ChatPanel as unknown as Component

function topicOf(id: string): Topic {
  return {
    id,
    project_id: 'p1',
    parent_id: null,
    title: id,
    kind: 'topic',
    status: 'active',
    created_by: 'u',
    created_at: '2026-08-01T00:00:00Z',
    updated_at: '2026-08-01T00:00:00Z',
  } as Topic
}

function msg(id: string, author: string, at: Date, content = id): Block {
  return {
    id,
    project_id: 'p1',
    conversation_id: 't1',
    kind: 'message',
    author_type: 'participant',
    author,
    content,
    reply_to: null,
    refs: [],
    created_at: at.toISOString(),
  } as unknown as Block
}

const daysAgo = (n: number, h = 9) => {
  const d = new Date()
  d.setDate(d.getDate() - n)
  d.setHours(h, 30, 0, 0)
  return d
}

let vuetify: ReturnType<typeof createVuetify>
let history: Block[] = []
/** 发出去的每一条：发到哪段对话、说了什么、带的哪个 id。 */
const posts: { place: string; content: string; requestId: string }[] = []
/** 后端怎么答一条消息；平时连不上：发出去的消息到不了，留在发件箱里。 */
let answerPost: (post: (typeof posts)[number]) => Promise<unknown>

beforeAll(() => {
  vuetify = createVuetify({ components, directives })
})

beforeEach(() => {
  // These assertions read the Chinese copy.
  setLocale('zh-CN')
  history = []
  posts.length = 0
  answerPost = async () => {
    throw new TypeError('Failed to fetch')
  }
  vi.stubGlobal(
    'WebSocket',
    class {
      close() {}
      send() {}
      addEventListener() {}
      removeEventListener() {}
    }
  )
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    const place = /\/topics\/([^/]+)\/messages$/.exec(String(url))?.[1]
    if (init?.method === 'POST' && place) {
      const body = JSON.parse(String(init.body)) as { content: string; request_id: string }
      const post = { place, content: body.content, requestId: body.request_id }
      posts.push(post)
      return answerPost(post)
    }
    return answered(url)
  })
})

function answered(url: string) {
  return {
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
  }
}

/** 落库了：后端回的那一条。 */
function stored(post: (typeof posts)[number]) {
  const block = {
    ...msg(`b-${post.requestId}`, 'u', daysAgo(0), post.content),
    conversation_id: post.place,
    meta: { client_id: post.requestId },
  }
  return { ok: true, status: 200, json: async () => ({ code: 200, data: block }) }
}

const settle = () => new Promise((r) => setTimeout(r, 0))

// 落盘等的是打字停顿（800ms 的防抖），再加上那台机器自己的快慢：等的是「已经写下了」
// 这件事本身，不是一个固定的时长——机器一忙，900ms 就不够了。上限只是把卡死变成失败。
const STORED = { timeout: 10_000 }

beforeAll(loadMarkdownReader)

describe('输入框的内容属于它被打出来的那个话题', () => {
  it('切走再回来，草稿还在；切到别的话题，输入框是空的', async () => {
    const { container, rerender } = render(Panel, {
      props: { topic: topicOf('draft-a'), showComposer: true },
      global: { plugins: [vuetify, i18n] },
    })
    await settle()

    const box = container.querySelector<HTMLElement>('.ProseMirror') as HTMLElement
    await fillComposer(box, '这句话是说给 t1 的')

    await rerender({ topic: topicOf('draft-b'), showComposer: true })
    await settle()
    expect(composerText(container.querySelector<HTMLElement>('.ProseMirror')!)).toBe('')

    await rerender({ topic: topicOf('draft-a'), showComposer: true })
    await settle()
    expect(composerText(container.querySelector<HTMLElement>('.ProseMirror')!)).toBe('这句话是说给 t1 的')
  })

  it('回复目标不跟着你换话题——它指的是上一个话题里的块', async () => {
    history = [msg('m1', 'other', daysAgo(0), '这条被回复')]
    const { container, rerender } = render(Panel, {
      props: { topic: topicOf('t1'), showComposer: true },
      global: { plugins: [vuetify, i18n] },
    })
    await settle()

    // 悬停条跟着指针走：先把指针放到那条消息上。
    await fireEvent.mouseOver(container.querySelector('[data-mid="m1"] .im-text')!)
    const replyBtn = Array.from(container.querySelectorAll('.hover-bar button')).find(
      (b) => b.getAttribute('title') === '引用回复'
    ) as HTMLButtonElement
    await fireEvent.click(replyBtn)
    expect(container.querySelector('.reply-chip')).toBeTruthy()

    await rerender({ topic: topicOf('t2'), showComposer: true })
    await settle()
    // 留着的话，下一条发到 t2 的消息会带上 t1 的 reply_to。
    expect(container.querySelector('.reply-chip')).toBeNull()
  })
})

// 刷新（尤其是 service worker 更新引发的那一次自动刷新）不会走「离开这个话题」，
// 所以草稿不能只存在内存里——那是 lib/composerDrafts.ts 存在的理由，这里钉的是
// ChatPanel 那一头的接线：写下去、接回来、以及故意不写下去的那一样。
describe('刷新之后草稿还在', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  it('内存里那份没了（刚刷新过）就从落盘的那份接回来', async () => {
    // 直接往 localStorage 里放，等价于「上一次页面退出时存下的」。
    saveComposerDraft('from-disk', { draft: '上次没发出去的话', reply: null, atts: [] })

    const { container } = render(Panel, {
      props: { topic: topicOf('from-disk'), showComposer: true },
      global: { plugins: [vuetify, i18n] },
    })
    await settle()

    expect(composerText(container.querySelector<HTMLElement>('.ProseMirror')!)).toBe('上次没发出去的话')
  })

  it('边打边存：不必等切话题/卸载，输入本身就落盘', async () => {
    const { container } = render(Panel, {
      props: { topic: topicOf('live-save'), showComposer: true },
      global: { plugins: [vuetify, i18n] },
    })
    await settle()

    await fillComposer(container.querySelector<HTMLElement>('.ProseMirror') as HTMLElement, '打了一半')

    await waitFor(() => expect(loadComposerDraft('live-save')?.draft).toBe('打了一半'), STORED)
  }, 30_000)

  // 上一页打出去、没送到的那几句（saveUnsent 记下的）等价于「发完断网，然后刷新」。
  it('没送到的那句回到输入框，不自己发出去', async () => {
    saveUnsent('out-persist', { clientId: 'c1', content: '这条还没送到', state: 'queued' })
    posts.length = 0

    const { container } = render(Panel, {
      props: { topic: topicOf('out-persist'), showComposer: true },
      global: { plugins: [vuetify, i18n] },
    })
    await settle()
    await new Promise((r) => setTimeout(r, 50))

    expect(composerText(container.querySelector<HTMLElement>('.ProseMirror')!)).toBe('这条还没送到')
    expect(container.querySelector('.im-row--pending')).toBeNull()
    expect(posts).toEqual([])
  })

  it('刷新那一下其实已经送到了：历史里有这一条，输入框里就不再留着它', async () => {
    saveUnsent('out-landed', { clientId: 'c1', content: '其实送到了', state: 'sending' })
    history = [{ ...msg('m1', 'u', daysAgo(0), '其实送到了'), meta: { client_id: 'c1' } } as Block]

    const { container } = render(Panel, {
      props: { topic: topicOf('out-landed'), showComposer: true },
      global: { plugins: [vuetify, i18n] },
    })

    await waitFor(() => expect(container.querySelector('[data-mid="m1"]')).toBeTruthy())
    await waitFor(() => expect(composerText(container.querySelector<HTMLElement>('.ProseMirror')!)).toBe(''))
  })

  it('发出去了就把落盘的那份也删掉', async () => {
    const { container } = render(Panel, {
      props: { topic: topicOf('sent-away'), showComposer: true },
      global: { plugins: [vuetify, i18n] },
    })
    await settle()

    const box = container.querySelector<HTMLElement>('.ProseMirror') as HTMLElement
    await fillComposer(box, '先打一句')
    await waitFor(() => expect(loadComposerDraft('sent-away')?.draft).toBe('先打一句'), STORED)

    box.focus()
    await fireEvent.keyDown(box, { key: 'Enter' })

    await waitFor(() => expect(loadComposerDraft('sent-away')).toBeNull(), STORED)
  }, 30_000)
})

describe('发出去的消息立刻显示，没送到能重试', () => {
  it('连不上也能打字、也能发——消息进队列，屏幕上立刻有', async () => {
    const { container } = render(Panel, {
      props: { topic: topicOf('t1'), showComposer: true },
      global: { plugins: [vuetify, i18n] },
    })
    await settle()

    const box = container.querySelector<HTMLElement>('.ProseMirror') as HTMLElement
    // 断线时输入框曾经是 disabled 的：一天二十几次部署，等于每天有相当多的
    // 时间这个框是死的。
    expect(box.getAttribute('contenteditable')).toBe('true')

    box.focus()
    await fillComposer(box, '断线时说的话')
    await fireEvent.keyDown(box, { key: 'Enter' })
    await settle()

    const pending = container.querySelector('.im-row--pending')
    expect(pending).toBeTruthy()
    expect(pending!.textContent).toContain('断线时说的话')
    // 输入框清空了：这条已经交给发件箱了，不该还留在草稿里。
    expect(composerText(container.querySelector<HTMLElement>('.ProseMirror')!)).toBe('')
  })

  it('待发的消息属于它被打出来的那个话题，不跟着你换房间', async () => {
    const { container, rerender } = render(Panel, {
      props: { topic: topicOf('out-a'), showComposer: true },
      global: { plugins: [vuetify, i18n] },
    })
    await settle()
    const box = container.querySelector<HTMLElement>('.ProseMirror') as HTMLElement
    box.focus()
    await fillComposer(box, '这条是发给 t1 的')
    await fireEvent.keyDown(box, { key: 'Enter' })
    await settle()
    expect(container.querySelector('.im-row--pending')).toBeTruthy()

    await rerender({ topic: topicOf('out-b'), showComposer: true })
    await settle()
    expect(container.querySelector('.im-row--pending')).toBeNull()

    await rerender({ topic: topicOf('out-a'), showComposer: true })
    await settle()
    expect(container.querySelector('.im-row--pending')?.textContent).toContain('这条是发给 t1 的')
  })

  async function say(container: Element, text: string) {
    const box = container.querySelector<HTMLElement>('.ProseMirror') as HTMLElement
    box.focus()
    await fillComposer(box, text)
    await fireEvent.keyDown(box, { key: 'Enter' })
  }

  it('发完就切走：排着的那几条接着往原来的房间里发，按打出去的顺序，一条都不发到眼前这间', async () => {
    let release = () => {}
    const first = new Promise<void>((r) => (release = r))
    answerPost = async (post) => {
      if (post.content === '第一句') await first
      return stored(post)
    }
    const { container, rerender } = render(Panel, {
      props: { topic: topicOf('away-a'), showComposer: true },
      global: { plugins: [vuetify, i18n] },
    })
    await settle()
    await say(container, '第一句')
    await say(container, '第二句')

    await rerender({ topic: topicOf('away-b'), showComposer: true })
    await settle()
    release()

    await waitFor(() => expect(posts).toHaveLength(2))
    expect(posts.map((p) => [p.place, p.content])).toEqual([
      ['away-a', '第一句'],
      ['away-a', '第二句'],
    ])
    await settle()
    expect(container.textContent).not.toContain('第二句')

    // 已经送到的不再重发，也不再是「没送到」的那几行。
    await rerender({ topic: topicOf('away-a'), showComposer: true })
    await settle()
    expect(container.querySelector('.im-row--pending')).toBeNull()
    expect(posts).toHaveLength(2)
  })

  it('离开整个页面也接着发；连不上时带同一个 id 再试', async () => {
    let attempts = 0
    answerPost = async (post) => {
      attempts += 1
      if (attempts === 1) throw new TypeError('Failed to fetch')
      return stored(post)
    }
    const { container, unmount } = render(Panel, {
      props: { topic: topicOf('away-page'), showComposer: true },
      global: { plugins: [vuetify, i18n] },
    })
    await settle()
    await say(container, '说完就走')
    unmount()

    await waitFor(() => expect(posts).toHaveLength(2), { timeout: 5000 })
    expect(posts[1]).toEqual(posts[0])
  })

  it('换人登录之后，上一个人没送到的话不再替他发', async () => {
    const { container, unmount } = render(Panel, {
      props: { topic: topicOf('signed-out'), showComposer: true },
      global: { plugins: [vuetify, i18n] },
    })
    await settle()
    await say(container, '还没送到')
    await waitFor(() => expect(posts).toHaveLength(1))
    unmount()
    clearComposerDrafts()

    await new Promise((r) => setTimeout(r, 1500))
    expect(posts).toHaveLength(1)
  })
})
