import { afterEach, expect } from 'vitest'

import { installNetworkTrap, takeUnexpectedRequests } from './networkTrap'

import { queryClient } from '@/query/client'

// 服务器数据的缓存（query/client.ts）是模块级的：每个用例结束清空，上一个用例读到
// 的东西不会被下一个当成缓存先画出来。
afterEach(async () => {
  queryClient.clear()
  const { forgetRoomSnapshots } = await import('@/query/snapshot')
  forgetRoomSnapshots()
})

// 测试里任何一次真请求都当场失败，并指出是哪个用例（四条出口的细则见 networkTrap.ts）。
installNetworkTrap()

// Every room asks which authors off its roster closed their accounts
// (useClosedAuthors). A test that is not about that is told: none of them.
const trappedFetch = globalThis.fetch
globalThis.fetch = async (input, init) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  if (new URL(url, 'http://test').pathname.endsWith('/closed-accounts')) {
    return new Response(JSON.stringify({ code: 200, message: 'ok', data: { handles: [] } }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    })
  }
  // Every composer asks who its draft is for (useAddressing). A test that is not
  // about that is told: nobody in particular, in a channel.
  if (new URL(url, 'http://test').pathname.endsWith('/messages/addressing')) {
    const data = { agent: null, reason: null, people: [], place: 'channel', task_status: null }
    return new Response(JSON.stringify({ code: 200, message: 'ok', data }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    })
  }
  // The error reporter (errorReporter.ts) posts every failure the page did not
  // handle, ten seconds after the first one — including on pages outside every
  // project, where 新建空间 and 创建团队 live. A test that drives a failure is
  // not about reporting it, and being told the batch was kept keeps the report
  // from becoming the test's own failure.
  if (new URL(url, 'http://test').pathname.endsWith('/frontend-errors')) {
    const data = { accepted: 0, dropped: 0 }
    return new Response(JSON.stringify({ code: 200, message: 'ok', data }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    })
  }
  return trappedFetch(input, init)
}

afterEach(() => {
  // 组件可能把请求的异常吞掉（一个 catch 就没了），那样当场抛出的那次不会让用例变红。
  // 所以陷阱还把每一次尝试记在这里，用例结束时再核对一次。
  const requests = takeUnexpectedRequests()
  expect(requests, 'Mock every network request used by this test').toEqual([])
})

// 房间连接（lib/roomLink.ts）也是模块级的：上一个用例开的那条（连着它那个替身
// WebSocket）不能让下一个用例的房间接着在上面订阅。
afterEach(async () => {
  const { resetRoomLink } = await import('@/lib/roomLink')
  resetRoomLink()
  // 草稿、待发附件和发件箱（lib/composerDrafts.ts）也是：上一个用例没送到的消息会在后台
  // 接着重试，发到下一个用例的替身上去。
  const { clearComposerDrafts } = await import('@/lib/composerDrafts')
  clearComposerDrafts()
  // 学情分析那两页的推送（lib/learningLive.ts）也是模块级的：一条一条关掉，
  // 不然下一个用例会被上一个用例留着的连接连出去。
  const { resetLearningLive } = await import('@/lib/learningLive')
  resetLearningLive()
})
