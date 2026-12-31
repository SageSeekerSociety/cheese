/**
 * 发件箱：**已经打出去、但库里还没有**的那几条消息。
 *
 * 「人发的消息立即显示，绝不排在 AI turn 后面。别的都可以错，现场不能错」——
 * 所以消息先进这里、立刻出现在时间线末尾，再一条一条 POST 给后端
 * （`/topics/{id}/messages`，人和 AI 队友走的是同一扇门）。POST 的回答就是落库的那
 * 一条：拿到它，本地这条就换成真的。房间 socket 上的回声和重连后读回的历史也能对上
 * 账（后端把 `request_id` 原样戳在块的 `meta.client_id` 上），谁先到用谁。
 *
 * 一次只发一条，按打出去的顺序：前一条没落库，后一条不走，房间里的先后就是你打字
 * 的先后。连不上（断网、后端在发版、请求超时）不算失败——这一条回到队列，过一会儿
 * 带**同一个** `request_id` 再发，后端认得它，不会落两遍。后端明确拒了的那条才算
 * 失败：它变成一条能重试、能拿回去改的行——安静地丢掉一句话，比显示一条「未送达」
 * 糟得多。
 *
 * 每段对话各有一份，**不跟着屏幕走**：人切到别的频道、去了别的页面，排着的那几条照样往
 * 原来那段对话里发，发完为止。看着这段对话的那一栏（可能没有，也可能不止一栏）来登记自己
 * （`useOutbox`），落库、被拒都告诉它；没人看着时被拒的那条留成「发送失败」，回来就看得见，
 * 当场也说一声。刷新之后的去处见 `lib/composerDrafts`。
 *
 * 这里不认识轮次。「发出去之后房间该有什么反应」（等回复的指示、滚到底、清掉回复目标）
 * 是房间壳的事。
 */

import type { Block } from '../../../cx_types'
import type { Outgoing } from '../../../lib/composerDrafts'

import { computed, onScopeDispose, ref, shallowReactive } from 'vue'

import { forgetUnsent, forgetWithDrafts, saveUnsent } from '../../../lib/composerDrafts'

/**
 * 一次发送等多久算没送到。宁可长一点：误报比晚一点显示更伤——房间里已经有过一次
 * 这种误报（#539）。等满了也不判失败，只是带同一个 id 再发一次。
 */
const SEND_TIMEOUT_MS = 30_000

/** 发送在路上超过这么久才显示「发送中…」与半透明，正常几百毫秒内回来的发送不闪灰字。 */
export const SLOW_SEND_MS = 500

/** 连不上时，下一次再试之前等多久（逐次加长，封顶）。 */
const RETRY_DELAYS_MS = [1000, 2000, 4000, 8000, 15_000]

/**
 * 后端说了「不」（`send` 抛它）：原样再发也还是「不」，要人来决定。别的失败都当成这一刻
 * 的链路问题，带同一个 id 再发一次就可能成。
 */
export class SendRefused extends Error {
  constructor(
    message: string,
    /** 拒的是哪一种（后端的错误名）和它带的数据：看着这段对话的那一栏据此接手。 */
    readonly code?: string,
    readonly data?: unknown
  ) {
    super(message)
  }
}

/** 一条怎么送到。切走之后还在用，所以只认传进来的 `place`，不读屏幕上此刻是哪段对话。 */
export interface Delivery {
  /** POST 这一条；兑现为落库的那一块。后端拒了就抛 `SendRefused`。 */
  send: (place: string, message: Outgoing, signal: AbortSignal) => Promise<Block>
  /** 被拒了，而没有哪一栏正看着这段对话。 */
  refusedUnseen: (reason: string) => void
}

/** 看着一段对话的一栏。 */
interface Viewer {
  place: () => string | null | undefined
  /** 落库的那一块回来了：画到时间线上（socket 上可能也会再来一遍，由时间线去重）。 */
  onDelivered: (block: Block, dimmed?: boolean) => void
  /** 被拒了。返回 true：这一栏接手了，不留成「发送失败」。 */
  onRefused: (message: Outgoing, refusal: SendRefused) => boolean
}

const viewers = new Set<Viewer>()
const viewersOf = (place: string) => [...viewers].filter((v) => v.place() === place)

type Queue = ReturnType<typeof createQueue>
const queues = shallowReactive(new Map<string, Queue>())
forgetWithDrafts(() => {
  for (const queue of queues.values()) queue.abandon()
  queues.clear()
})

function createQueue(place: string, delivery: Delivery) {
  const items = ref<Outgoing[]>([])
  let running = false
  let inFlight: AbortController | null = null
  let retryTimer: ReturnType<typeof setTimeout> | null = null
  let retryAttempt = 0

  const find = (clientId: string) => items.value.find((o) => o.clientId === clientId)

  function drop(clientId: string) {
    items.value = items.value.filter((o) => o.clientId !== clientId)
    forgetUnsent(clientId)
  }

  function cancelRetry() {
    if (retryTimer) clearTimeout(retryTimer)
    retryTimer = null
  }

  function scheduleRetry() {
    if (retryTimer) return
    const delay = RETRY_DELAYS_MS[Math.min(retryAttempt, RETRY_DELAYS_MS.length - 1)]
    retryAttempt += 1
    retryTimer = setTimeout(() => {
      retryTimer = null
      void flush()
    }, delay)
  }

  function refused(item: Outgoing, refusal: SendRefused) {
    const watching = viewersOf(place)
    if (watching.some((v) => v.onRefused(item, refusal))) return
    item.state = 'failed'
    item.error = refusal.message
    if (!watching.length) delivery.refusedUnseen(refusal.message)
  }

  async function sendOne(item: Outgoing): Promise<'next' | 'stop'> {
    item.state = 'sending'
    item.error = undefined
    const controller = new AbortController()
    inFlight = controller
    const timer = setTimeout(() => controller.abort(), SEND_TIMEOUT_MS)
    const slowTimer = setTimeout(() => {
      const live = find(item.clientId)
      if (live && live.state === 'sending') live.slow = true
    }, SLOW_SEND_MS)
    try {
      const block = await delivery.send(place, item, controller.signal)
      // 换人登录时这一份已经整份扔掉了，回来的这条不归现在这个人看。
      if (controller.signal.aborted && !find(item.clientId)) return 'next'
      retryAttempt = 0
      const dimmed = !!find(item.clientId)?.slow
      drop(item.clientId)
      for (const viewer of viewersOf(place)) viewer.onDelivered(block, dimmed)
      return 'next'
    } catch (error) {
      if (!find(item.clientId)) return 'next'
      if (error instanceof SendRefused) {
        refused(item, error)
        return 'next'
      }
      // 链路问题（含超时）：回到队列，同一个 id 过一会儿再发。
      item.state = 'queued'
      item.slow = true
      return 'stop'
    } finally {
      clearTimeout(timer)
      clearTimeout(slowTimer)
      if (inFlight === controller) inFlight = null
    }
  }

  /** 把排着的那几条按顺序发出去。已经在发就不另起一路——顺序靠的就是只有一路。 */
  async function flush() {
    if (running) return
    running = true
    cancelRetry()
    try {
      for (;;) {
        const item = items.value.find((o) => o.state === 'queued')
        if (!item) return
        if ((await sendOne(item)) === 'stop') {
          if (inFlight === null && items.value.includes(item)) scheduleRetry()
          return
        }
      }
    } finally {
      running = false
    }
  }

  function add(message: Outgoing) {
    items.value.push(message)
    saveUnsent(place, message)
    void flush()
  }

  function settle(clientId: string): 'dimmed' | 'fast' | false {
    const item = find(clientId)
    if (!item) return false
    drop(clientId)
    return item.slow ? 'dimmed' : 'fast'
  }

  function retry(clientId: string) {
    const item = find(clientId)
    if (!item) return
    item.state = 'queued'
    item.error = undefined
    retryAttempt = 0
    void flush()
  }

  /** 换人登录：排着的一条都不再发，路上的那条叫停——下一个人的令牌不能替他说话。 */
  function abandon() {
    cancelRetry()
    items.value = []
    inFlight?.abort()
  }

  return { items, add, flush, settle, retry, drop, abandon }
}

const NOTHING: Outgoing[] = []

/** 这段对话的发件箱里还拿着哪几条。 */
export function sendingIn(place: string): ReadonlySet<string> {
  return new Set(queues.get(place)?.items.value.map((o) => o.clientId))
}

export function useOutbox(delivery: Delivery, viewer: Viewer) {
  viewers.add(viewer)
  onScopeDispose(() => viewers.delete(viewer))

  const here = () => queues.get(viewer.place() ?? '')
  const outbox = computed<Outgoing[]>(() => here()?.items.value ?? NOTHING)

  /** 排一条，立刻交出去。返回它的 `client_id`（也是这次发送的 `request_id`）；没有开着哪段
   *  对话时是 null。 */
  function enqueue(message: Omit<Outgoing, 'clientId' | 'state' | 'slow' | 'error'>): string | null {
    const place = viewer.place()
    if (!place) return null
    let queue = queues.get(place)
    if (!queue) queues.set(place, (queue = createQueue(place, delivery)))
    const clientId = crypto.randomUUID()
    queue.add({ clientId, ...message, state: 'queued' })
    return clientId
  }

  /** 落库的那一块到了（socket 上的回声，或重连后读回的历史）：本地这条有真身了。 */
  function settle(block: Block): 'dimmed' | 'fast' | false {
    const clientId = (block.meta as Record<string, unknown> | null)?.client_id
    return typeof clientId === 'string' ? here()?.settle(clientId) ?? false : false
  }

  return {
    outbox,
    enqueue,
    flush: () => void here()?.flush(),
    settle,
    retry: (clientId: string) => here()?.retry(clientId),
    drop: (clientId: string) => here()?.drop(clientId),
  }
}
