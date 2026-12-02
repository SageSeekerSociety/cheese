// 和芝士的对话里，上面摆着的之前的话题：它们的卡和眼下这段的卡一样能撤销，撤销之后照服务端说的划掉。
import { afterEach, expect, it, vi } from 'vitest'

import { createAssistant } from './agentThread'

function envelope(data: unknown): Response {
  return new Response(JSON.stringify({ code: 200, message: 'ok', data }), {
    status: 200,
    headers: { 'content-type': 'application/json' },
  })
}

afterEach(() => vi.unstubAllGlobals())

it('undoing a card in a topic shown above the current one strikes it there', async () => {
  const card = { id: 9, kind: 'memory', title: '记忆', changed: { memory: { label: '周报三段' } }, undone: [] }
  const TOPIC = { id: 'c2', title: '记住周报写法', lastActiveAt: '2026-10-20T08:00:00Z', questions: 1 }
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    const method = (init?.method ?? 'GET').toUpperCase()
    if (url.endsWith('/assistant/conversations') && method === 'GET') return envelope({ conversations: [TOPIC] })
    if (url.endsWith('/assistant/conversations/c2'))
      return envelope({
        ...TOPIC,
        answering: null,
        messages: [
          { role: 'user', text: '记住周报写法', at: '2026-10-20T08:00:00Z' },
          { role: 'assistant', text: '记住了。', at: '2026-10-20T08:00:05Z', parts: { edits: [card] } },
        ],
      })
    if (url.endsWith('/assistant/changes/9/undo')) return envelope({ changes: [{ ...card, undone: ['memory'] }] })
    return new Response('not found', { status: 404 })
  })
  const a = createAssistant()
  await a.load()
  a.startNew()

  await a.undo(9)

  expect(a.earlier.value[0].messages[1].edits?.[0].undone).toEqual(['memory'])
})
