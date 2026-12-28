// 草稿落盘的边界：什么算空、多久算过期、存不下时怎么办、以及换人登录要抹干净。
//
// 这一层是 localStorage 的读写，出错的方式全是「读回来一份不是当时写进去的东西」，
// 所以每条用例都盯着**读回来的那一份**，而不是「写没写成功」。
import type { Block, ChatAttachment } from '@/cx_types'
import type { Outgoing } from './composerDrafts'
import type { QuotedContext } from './quotedContext'

import { beforeEach, describe, expect, it } from 'vitest'

import {
  clearComposerDrafts,
  forgetComposerDraft,
  forgetUnsent,
  loadComposerDraft,
  loadComposerMemory,
  reclaimUnsent,
  saveComposerDraft,
  saveComposerMemory,
  saveUnsent,
  withoutReturned,
} from './composerDrafts'

const HOUR = 60 * 60 * 1000
const DAY = 24 * HOUR

const att = (path: string): ChatAttachment => ({ path, mime: 'image/png' })

const blockOf = (id: string) => ({ id, content: '被回复的那条' }) as unknown as Block

/** localStorage 里现有的键（要确认我们没在别人的地盘上乱写）。 */
function storedKeys(): string[] {
  const keys: string[] = []
  for (let i = 0; i < localStorage.length; i++) {
    const key = localStorage.key(i)
    if (key !== null) keys.push(key)
  }
  return keys.sort()
}

beforeEach(() => {
  localStorage.clear()
  clearComposerDrafts()
})

describe('写进去读得回来', () => {
  it('正文、回复目标、附件都原样回来', () => {
    saveComposerDraft('t1', { draft: '打了一半的话', reply: blockOf('m1'), atts: [att('a.png')] })
    const saved = loadComposerDraft('t1')

    expect(saved?.draft).toBe('打了一半的话')
    expect(saved?.reply?.id).toBe('m1')
    expect(saved?.atts).toEqual([att('a.png')])
  })

  it('没有草稿的话题读回来是 null', () => {
    expect(loadComposerDraft('never-saved')).toBeNull()
  })

  it('清空输入框（存一份空的）等于没有草稿——空记录不会把上次的顶掉', () => {
    saveComposerDraft('t1', { draft: '先打一句', reply: null, atts: [] })
    saveComposerDraft('t1', { draft: '   ', reply: null, atts: [] })

    expect(loadComposerDraft('t1')).toBeNull()
    expect(storedKeys()).toEqual([])
  })

  it('只发出去的消息也算「有东西」：发出后草稿该消失', () => {
    saveComposerDraft('t1', { draft: '发出去了', reply: null, atts: [att('a.png')] })
    // 发送之后正文清空、附件也被清掉，剩下一次空写入——记录应当被删掉，而不是
    // 留下一份带附件、下次打开时又冒出来的草稿。
    saveComposerDraft('t1', { draft: '', reply: null, atts: [] })
    expect(loadComposerDraft('t1')).toBeNull()
  })
})

describe('过期与淘汰', () => {
  it('放了一周以上就不该再弹回来', () => {
    const t0 = 1_700_000_000_000
    saveComposerDraft('t1', { draft: '上周打的字', reply: null, atts: [] }, t0)

    expect(loadComposerDraft('t1', t0 + 6 * DAY)?.draft).toBe('上周打的字')
    expect(loadComposerDraft('t1', t0 + 8 * DAY)).toBeNull()
    // 读的时候顺手删掉，不留一条永远读不出来的记录占地方。
    expect(storedKeys()).toEqual([])
  })

  it('话题太多时丢掉最旧的那几条，最多留 20 个', () => {
    const t0 = 1_700_000_000_000
    for (let i = 0; i < 25; i++) {
      saveComposerDraft(`t${i}`, { draft: `第 ${i} 条`, reply: null, atts: [] }, t0 + i * 1000)
    }

    const kept = storedKeys()
    expect(kept.length).toBe(20)
    expect(loadComposerDraft('t0', t0 + 60_000)).toBeNull()
    expect(loadComposerDraft('t24', t0 + 60_000)?.draft).toBe('第 24 条')
  })
})

describe('坏数据不该让输入框出问题', () => {
  it('读不懂的内容当作没有草稿，并且把那条删掉', () => {
    localStorage.setItem('cheese.composer.v1:t1', '{这不是 JSON')
    expect(loadComposerDraft('t1')).toBeNull()
    expect(storedKeys()).toEqual([])
  })

  it('字段类型不对（正文不是字符串）也当作没有', () => {
    localStorage.setItem('cheese.composer.v1:t1', JSON.stringify({ savedAt: Date.now(), draft: 42 }))
    expect(loadComposerDraft('t1')).toBeNull()
  })

  it('附件数组里混进了别的形状，只丢那一条', () => {
    localStorage.setItem(
      'cheese.composer.v1:t1',
      JSON.stringify({
        savedAt: Date.now(),
        draft: 'x',
        reply: null,
        atts: [att('good.png'), { path: 'no-mime' }, null, 'nope'],
      })
    )
    expect(loadComposerDraft('t1')?.atts).toEqual([att('good.png')])
  })

  it('草稿太大就干脆不存（localStorage 只有几 MB，写满了会抛）', () => {
    saveComposerDraft('t1', { draft: 'x'.repeat(300_000), reply: null, atts: [] })
    expect(loadComposerDraft('t1')).toBeNull()
  })
})

describe('清理', () => {
  it('忘掉一个话题只删它自己', () => {
    saveComposerDraft('t1', { draft: 'a', reply: null, atts: [] })
    saveComposerDraft('t2', { draft: 'b', reply: null, atts: [] })

    forgetComposerDraft('t1')
    expect(loadComposerDraft('t1')).toBeNull()
    expect(loadComposerDraft('t2')?.draft).toBe('b')
  })

  it('换人登录时全部抹掉，且不碰 localStorage 里别人的键', () => {
    localStorage.setItem('accessToken', 'someone-elses-token')
    localStorage.setItem('user', '{"id":1}')
    saveComposerDraft('t1', { draft: '上一个人的半句话', reply: null, atts: [] })
    saveComposerDraft('t2', { draft: '另一句', reply: null, atts: [] })

    clearComposerDrafts()

    expect(loadComposerDraft('t1')).toBeNull()
    expect(loadComposerDraft('t2')).toBeNull()
    expect(storedKeys()).toEqual(['accessToken', 'user'])
  })

  // 换账号不刷新页面（SPA），所以只清磁盘等于没清：内存那层排在磁盘前面被读，
  // 上一个人的半句话、回复目标、已传好的附件和没送出去的消息会原样出现在下一个
  // 人的输入框里。这条盯的就是「两层都清干净了」。
  it('换人登录时内存里那层也要抹掉', () => {
    saveComposerMemory('t1', { draft: '上一个人的半句话', reply: blockOf('m1') })

    clearComposerDrafts()

    expect(loadComposerMemory('t1')).toBeUndefined()
  })
})

// 打出去、还没送到就刷新了：那几句回到输入框，发不发由人决定。
describe('上一页没送到的消息', () => {
  const out = (clientId: string, content: string, rest: Partial<Outgoing> = {}): Outgoing => ({
    clientId,
    content,
    state: 'queued',
    ...rest,
  })

  it('按打出去的先后并到草稿前面，回复目标和附件跟着回来', () => {
    const t0 = Date.now()
    saveComposerDraft('t1', { draft: '还在打的半句', reply: null, atts: [att('b.png')] })
    saveUnsent('t1', out('c2', '第二句'), t0 + 1)
    saveUnsent('t1', out('c1', '第一句', { replyTo: 'm1', reply: blockOf('m1'), atts: [att('a.png')] }), t0)

    reclaimUnsent('t1', new Set())

    const back = loadComposerDraft('t1')
    expect(back?.draft).toBe('第一句\n第二句\n还在打的半句')
    expect(back?.reply?.id).toBe('m1')
    expect(back?.atts).toEqual([att('a.png'), att('b.png')])
  })

  it('只回到它自己的话题，而且只回来一次', () => {
    saveUnsent('t1', out('c1', '说给 t1 的'))

    reclaimUnsent('t2', new Set())
    expect(loadComposerDraft('t2')).toBeNull()

    reclaimUnsent('t1', new Set())
    reclaimUnsent('t1', new Set())
    expect(loadComposerDraft('t1')?.draft).toBe('说给 t1 的')
  })

  it('送到了的不回来；这一页还在发的那条也不动', () => {
    saveUnsent('t1', out('sent', '已经送到了'))
    forgetUnsent('sent')
    saveUnsent('t1', out('sending', '正在发'))

    reclaimUnsent('t1', new Set(['sending']))

    expect(loadComposerDraft('t1')).toBeNull()
  })

  it('换人登录时一起抹掉', () => {
    saveUnsent('t1', out('c1', '上一个人没送到的话'))
    clearComposerDrafts()
    reclaimUnsent('t1', new Set())
    expect(loadComposerDraft('t1')).toBeNull()
  })

  it('其中一条其实送到了：只拿掉它那几行，别的字不动', () => {
    expect(withoutReturned('第一句', '第一句')).toBe('')
    expect(withoutReturned('第一句\n第二句\n半句', '第一句')).toBe('第二句\n半句')
    expect(withoutReturned('第一句\n第二句\n半句', '第二句')).toBe('第一句\n半句')
    expect(withoutReturned('第一句改过了', '第一句')).toBe('第一句改过了')
  })
})

const quote: QuotedContext = {
  kind: 'slide-page',
  path: ' deck/@评审 <@other>.pptx ',
  source: 'committed',
  version: 'v1',
  task_id: null,
  page: 2,
  text: '  @评审 <@other> 原页\n',
}
it('引用草稿跨刷新保留原始资料，正文与引用分别恢复', () => {
  saveComposerDraft('quoted', { draft: '解释这一页', reply: null, atts: [], quotedContext: quote })
  expect(loadComposerDraft('quoted')).toMatchObject({ draft: '解释这一页', quotedContext: quote })
  saveComposerDraft('quote-only', { draft: '', reply: null, atts: [], quotedContext: quote })
  expect(loadComposerDraft('quote-only')?.quotedContext).toEqual(quote)
})
it('读不懂的引用不会在恢复后悄悄变成无引用的消息', () => {
  localStorage.setItem(
    'cheese.composer.v1:quoted',
    JSON.stringify({
      savedAt: Date.now(),
      draft: '解释',
      reply: null,
      atts: [],
      quotedContext: { ...quote, page: '2' },
    })
  )
  expect(loadComposerDraft('quoted')).toBeNull()
})
