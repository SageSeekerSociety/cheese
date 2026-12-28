// 不能说话的地方（任务里不是负责人、任务已关闭）：输入框的位置换成一句为什么，没有
// 任何能打字或发送的东西；能说话时输入框照旧。
import type { Component } from 'vue'
import type { Block, Topic } from '@/cx_types'

import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { fireEvent, render } from '@testing-library/vue'
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../me', () => ({ myHandle: () => 'alice', myId: () => '' }))

import ChatPanel from './ChatPanel.vue'

import i18n, { setLocale } from '@/i18n'
import { loadMarkdownReader } from '@/test/markdownReader'

const Panel = ChatPanel as unknown as Component

const room = {
  id: 'r1',
  project_id: 'p1',
  parent_id: null,
  title: '前端',
  kind: 'topic',
  status: 'active',
  created_by: 'u',
  created_at: '2026-10-05T00:00:00Z',
  updated_at: '2026-10-05T00:00:00Z',
} as Topic

const requested: string[] = []
let history: Block[] = []

function said(id: string, author: string, content: string): Block {
  return {
    id,
    conversation_id: 't1',
    kind: 'message',
    author_type: 'participant',
    author,
    content,
    created_at: '2026-10-05T00:01:00Z',
  } as Block
}

beforeEach(() => {
  setLocale('zh-CN')
  requested.length = 0
  history = []
  vi.stubGlobal(
    'WebSocket',
    class {
      close() {}
      send() {}
      addEventListener() {}
      removeEventListener() {}
    }
  )
  vi.stubGlobal('fetch', async (url: string) => {
    requested.push(String(url))
    return {
      ok: true,
      status: 200,
      json: async () =>
        String(url).includes('/progress')
          ? { code: 200, data: { items: [], updated_at: null } }
          : String(url).includes('/blocks')
            ? { code: 200, data: { data: history, total: history.length, has_more: false } }
            : { code: 200, data: { data: [], total: 0 } },
    }
  })
})

function mountPanel(props: Record<string, unknown>) {
  return render(Panel, {
    props: { topic: room, showComposer: true, ...props },
    slots: { 'composer-closed': '<button class="back">回到房间</button>' },
    global: { plugins: [createVuetify({ components, directives }), i18n] },
  })
}

function mount(props: Record<string, unknown>) {
  return mountPanel(props).container
}

beforeAll(loadMarkdownReader)

describe('不能说话的地方', () => {
  it('输入框的位置写着为什么，没有能打字的地方', () => {
    const c = mount({ conversationId: 't1', composerClosed: '只有负责人可以在这里和芝士对话' })
    expect(c.textContent).toContain('只有负责人可以在这里和芝士对话')
    expect(c.querySelector<HTMLElement>('.ProseMirror')).toBeNull()
    expect(c.querySelector('.composer-send')).toBeNull()
    expect(c.querySelector('.back')).not.toBeNull()
  })

  it('消息上也不给「引用回复」和「编辑」：没有输入框可去，改了也存不下', async () => {
    history = [said('m1', 'alice', '周五交初稿')]
    const offered = async (closed?: string) => {
      const view = mountPanel({ conversationId: 't1', composerClosed: closed })
      const row = await vi.waitFor(() => {
        const found = view.container.querySelector('[data-mid="m1"]')
        expect(found).not.toBeNull()
        return found!
      })
      await fireEvent.mouseOver(row)
      await vi.waitFor(() => expect(view.queryByRole('button', { name: '复制' })).not.toBeNull())
      const names = ['引用回复', '编辑'].filter((name) => view.queryByRole('button', { name }))
      view.unmount()
      return names
    }
    expect(await offered()).toEqual(['引用回复', '编辑'])
    expect(await offered('任务已关闭')).toEqual([])
  })

  it('能说话时输入框照旧', () => {
    const c = mount({ conversationId: 't1' })
    expect(c.querySelector<HTMLElement>('.ProseMirror')).not.toBeNull()
  })

  it('读的是任务自己的对话，不是房间的', async () => {
    mount({ conversationId: 't1' })
    await vi.waitFor(() => expect(requested.some((u) => u.includes('/topics/t1/blocks'))).toBe(true))
    expect(requested.some((u) => u.includes('/topics/r1/blocks'))).toBe(false)
  })
})
