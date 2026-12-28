/**
 * 「这个话题里你写了什么」——两层存储，一个家。
 *
 * 两层各自答一个问题，谁也替不了谁：
 *
 * - **内存层**（下面的 `composerMemory`）跨「切话题」。这一页里它是权威。
 * - **磁盘层**（localStorage）跨「刷新」。
 *
 * 待发的附件（`lib/attachments`）和发件箱（`useOutbox`）也按话题记，而且人切走之后还在
 * 继续传、继续发，所以各自住在自己那里；换人时跟着这里一起清（`forgetWithDrafts`）。
 *
 * 这两层一度分居：磁盘这半在本文件，内存那半是 `ChatPanel.vue` 里一个模块级 Map。
 * 于是同一个概念有两套规则——这半有 20 个话题上限、7 天过期、单条长度上限、
 * 换人登录清空，那半一条都没有。**而 `restoreComposer` 先读内存**，也就是说规则严的
 * 那份是备胎、没规则的那份是权威：`clearComposerDrafts()` 在换账号时清掉了磁盘，
 * 内存里上一个人的半句话、回复目标、已上传附件和没发出去的消息原样留着，
 * 下一个人打开同一个房间就看得见（SPA 换账号不刷新页面）。
 * 所以两层现在住在一起，清理入口只有一个，不会再只清一半。
 *
 * 为什么磁盘这层非有不可：**每次发版，开着的页面都会整页加载一次新版本**
 * （下一次应用内跳转时，见 pwa.ts），还有人手动刷新。整页加载没有「离开这个话题」
 * 这一步，`onBeforeUnmount` / 切话题那个 watcher 一个都不会跑，没落盘的半句话就
 * 没了。草稿落盘是让「更新自动发生、不用问人」成立的前提。
 *
 * 存在这里的是**属于某个话题的输入状态**，不是偏好设置：正文、回复目标、还有
 * 已经传上去、等着跟下一条消息一起发出去的附件。附件存的是服务端引用
 * (`{path, mime}`)，不含令牌——它的 URL 是发送/渲染时现拼的。
 *
 * **发件箱（还没落库的消息）刷新之后回到输入框，不回到发件箱**：发件箱里的东西会
 * 自己发出去，而隔一天开机把昨天那句没送出去的话发出去，是比丢草稿更糟的意外。所以
 * 每条没送到的另记一份（`saveUnsent`），刷新后第一次打开那个话题时并进草稿
 * （`reclaimUnsent`），发不发由人决定。
 *
 * 刷新那一下请求可能已经到了后端：并回来的每一条都记着它的 `client_id`（`returned`），
 * 历史或房间里出现了同一条，就把那段字从输入框里拿掉，不让人再发一遍。
 *
 * 键里只有话题 id，没有用户——话题 id 是全站共享的。换人登录时由
 * `clearComposerDrafts()` 抹掉（account.ts 的两处：换人登录、退出登录），
 * 和 service worker 的 API 读缓存、页面缓存同一个规矩。
 */

import type { Block, ChatAttachment } from '@/cx_types'
import type { QuotedContext } from './quotedContext'

import { storageGetJson, storageKeys, storageRemove, storageSetJson } from './browserStorage'
import { frozenQuote, isQuotedContext } from './quotedContext'

const KEY_PREFIX = 'cheese.composer.v1:'

/** 攒了太久没发出去的草稿不值得再弹回来：一周。 */
const MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000

/** 最多替几个话题记着，按最后写入时间淘汰。 */
const MAX_TOPICS = 20

/**
 * 单条记录的上限（字符数，按序列化后的长度算）。草稿里可能粘进来一整个文件，
 * localStorage 只有几 MB 且写满会抛异常——超了就不存，界面上一个字都不会少。
 */
const MAX_CHARS = 200_000

/** 刷新前没送到、并回输入框的一条。 */
export interface ReturnedSend {
  clientId: string
  content: string
  atts: ChatAttachment[]
}

/** 输入框里除附件以外的东西。 */
export interface ComposerMemory {
  draft: string
  quotedContext?: QuotedContext
  reply: Block | null
  returned?: ReturnedSend[]
}

export interface StoredComposerDraft extends ComposerMemory {
  /** 写入时刻，用来判过期和淘汰。 */
  savedAt: number
  atts: ChatAttachment[]
}

/** 发件箱里一条还没落库的消息。 */
export interface Outgoing {
  clientId: string
  content: string
  replyTo?: string
  /** `replyTo` 那一条本身：这条没送到、回到输入框时，回复目标跟着回来。 */
  reply?: Block | null
  atts?: ChatAttachment[]
  quotedContext?: QuotedContext
  /** 发的人看到的是「交给」某位 AI 队友（发送键旁睁着眼的头像）。送到时已经不交给了，后端不发，
   *  原样退回来让人再选一次（`expects_agent`）。 */
  expectsAgent?: boolean
  /** queued = 还没送出去（排在前一条后面，或连不上在等重试）; sending = 请求在路上; failed = 后端拒了 */
  state: 'queued' | 'sending' | 'failed'
  /** 发送在路上已超过阈值（或曾中断重试）：此时才露出「发送中…」与半透明态。 */
  slow?: boolean
  /** 服务端拒了这一条时它说的话。 */
  error?: string
}

/**
 * 内存层。模块作用域而不是组件内的 ref：对话栏会因为切话题、切桌面/手机布局、
 * 去别的页面再回来而卸载重建，组件内的状态装不住「你在那个房间里写了什么」。
 *
 * 没有条数上限和过期——它跟着这一次页面会话一起没，而一次会话里开过的房间数
 * 本来就是有限的。真正需要上限的是磁盘那层（localStorage 只有几 MB）。
 */
const composerMemory = new Map<string, ComposerMemory>()

/** 记下这个话题的输入状态；什么都没写就删掉这条记录。 */
export function saveComposerMemory(topicId: string, value: ComposerMemory): void {
  const id = topicId.trim()
  if (!id) return
  if (!value.draft.trim() && !value.quotedContext && !value.reply) composerMemory.delete(id)
  else composerMemory.set(id, value)
}

/** 取回这个话题的输入状态；没写过就是 undefined。 */
export function loadComposerMemory(topicId: string): ComposerMemory | undefined {
  const id = topicId.trim()
  return id ? composerMemory.get(id) : undefined
}

function storageKey(topicId: string): string | null {
  const id = topicId.trim()
  return id ? `${KEY_PREFIX}${encodeURIComponent(id)}` : null
}

function validAttachment(value: unknown): value is ChatAttachment {
  if (typeof value !== 'object' || value === null) return false
  const att = value as { path?: unknown; mime?: unknown }
  return typeof att.path === 'string' && typeof att.mime === 'string'
}

function validReturned(value: unknown): value is ReturnedSend {
  if (typeof value !== 'object' || value === null) return false
  const back = value as Partial<ReturnedSend>
  return typeof back.clientId === 'string' && typeof back.content === 'string' && Array.isArray(back.atts)
}

/** 只信我们自己写下去的、且还认得出来的那些字段。 */
function parse(value: unknown, now: number): StoredComposerDraft | null {
  const parsed = value as Partial<StoredComposerDraft> | null
  if (typeof parsed?.savedAt !== 'number' || now - parsed.savedAt > MAX_AGE_MS) return null
  if (typeof parsed.draft !== 'string') return null
  const reply = parsed.reply ?? null
  if (reply !== null && typeof reply !== 'object') return null
  const atts = Array.isArray(parsed.atts) ? parsed.atts.filter(validAttachment) : []
  if (parsed.quotedContext !== undefined && !isQuotedContext(parsed.quotedContext)) return null
  const returned = Array.isArray(parsed.returned) ? parsed.returned.filter(validReturned) : []
  return {
    savedAt: parsed.savedAt,
    draft: parsed.draft,
    reply: reply as Block | null,
    atts,
    ...(parsed.quotedContext ? { quotedContext: frozenQuote(parsed.quotedContext) } : {}),
    ...(returned.length ? { returned } : {}),
  }
}

/** 记着的话题太多时，把最旧的几条丢掉（连带过期的）。 */
function prune(now: number): void {
  const entries: { key: string; savedAt: number }[] = []
  for (const key of storageKeys(KEY_PREFIX)) {
    const parsed = storageGetJson<{ savedAt?: unknown }>(key)
    const savedAt = typeof parsed?.savedAt === 'number' ? parsed.savedAt : 0
    // 读不出来的当最旧，顺手清掉。
    if (now - savedAt > MAX_AGE_MS) storageRemove(key)
    else entries.push({ key, savedAt })
  }
  entries.sort((a, b) => a.savedAt - b.savedAt)
  for (const entry of entries.slice(0, Math.max(0, entries.length - MAX_TOPICS))) storageRemove(entry.key)
}

/**
 * 存一份草稿。空草稿（没有正文、没有回复目标、没有附件）等于「这里没有东西」，
 * 直接删掉这条记录——不能让一条空记录把上次的草稿顶掉。
 */
export function saveComposerDraft(
  topicId: string,
  draft: Omit<StoredComposerDraft, 'savedAt'>,
  now: number = Date.now()
): boolean {
  const key = storageKey(topicId)
  if (!key) return false
  const empty = !draft.draft.trim() && !draft.quotedContext && !draft.reply && !draft.atts.length
  if (empty) {
    forgetComposerDraft(topicId)
    return true
  }
  const record: StoredComposerDraft = {
    savedAt: now,
    draft: draft.draft,
    reply: draft.reply,
    atts: draft.atts,
    ...(draft.quotedContext ? { quotedContext: draft.quotedContext } : {}),
    ...(draft.returned?.length ? { returned: draft.returned } : {}),
  }
  // 写满了、被禁用了、或者草稿本身序列化不了，都是「这一次没记住」—— 不该让输入框出问题。
  if (!storageSetJson(key, record, 'local', MAX_CHARS)) return false
  prune(now)
  return true
}

/** 取回话题的草稿；没有、过期、或者读不懂时返回 null。 */
export function loadComposerDraft(topicId: string, now: number = Date.now()): StoredComposerDraft | null {
  const key = storageKey(topicId)
  if (!key) return null
  const parsed = parse(storageGetJson(key), now)
  if (!parsed) storageRemove(key)
  return parsed
}

/** 这个话题待发的附件变了：磁盘上那份跟着换，正文那几样不动。 */
export function saveComposerAttachments(topicId: string, atts: ChatAttachment[]): void {
  saveComposerDraft(topicId, { ...(loadComposerDraft(topicId) ?? { draft: '', reply: null }), atts })
}

const UNSENT_PREFIX = 'cheese.unsent.v1:'

interface UnsentRecord {
  savedAt: number
  topicId: string
  clientId: string
  content: string
  reply?: Block | null
  atts?: ChatAttachment[]
  quotedContext?: QuotedContext
}

/** 这一条打出去了、还没落库：先记在磁盘上，落库、被拿回输入框时由 `forgetUnsent` 抹掉。
 *  一条一个键：两个标签页各有各的发件箱，写在一起会互相盖掉。 */
export function saveUnsent(topicId: string, item: Outgoing, now: number = Date.now()): void {
  const record: UnsentRecord = {
    savedAt: now,
    topicId,
    clientId: item.clientId,
    content: item.content,
    reply: item.reply,
    atts: item.atts,
    // 自动带上的「在看」不是他手动引用的，不跟着草稿走。
    quotedContext: item.quotedContext?.kind === 'viewing' ? undefined : item.quotedContext,
  }
  storageSetJson(UNSENT_PREFIX + item.clientId, record, 'local', MAX_CHARS)
}

export function forgetUnsent(clientId: string): void {
  storageRemove(UNSENT_PREFIX + clientId)
}

function readUnsent(key: string, now: number): UnsentRecord | null {
  const found = storageGetJson<Partial<UnsentRecord>>(key)
  if (
    typeof found?.savedAt === 'number' &&
    now - found.savedAt <= MAX_AGE_MS &&
    typeof found.topicId === 'string' &&
    typeof found.clientId === 'string' &&
    typeof found.content === 'string'
  )
    return found as UnsentRecord
  storageRemove(key)
  return null
}

/**
 * 上一次页面里打出去、没送到这个话题的那几条，按打出去的先后并进它的草稿，排在草稿
 * 前面。`sending`：这一页自己的发件箱里还拿着的那几条，不动。
 */
export function reclaimUnsent(topicId: string, sending: ReadonlySet<string>, now: number = Date.now()): void {
  const id = topicId.trim()
  const back = storageKeys(UNSENT_PREFIX)
    .map((key) => readUnsent(key, now))
    .filter((r): r is UnsentRecord => !!r && r.topicId === id && !sending.has(r.clientId))
    .sort((a, b) => a.savedAt - b.savedAt)
  if (!back.length) return
  const kept = loadComposerDraft(id, now)
  const attsOf = (r: UnsentRecord) => (Array.isArray(r.atts) ? r.atts.filter(validAttachment) : [])
  const quote = back.find((r) => isQuotedContext(r.quotedContext))?.quotedContext
  const saved = saveComposerDraft(
    id,
    {
      draft: [...back.map((r) => r.content), kept?.draft ?? ''].filter((text) => text.trim()).join('\n'),
      reply: kept?.reply ?? back.find((r) => r.reply)?.reply ?? null,
      atts: [...back.flatMap(attsOf), ...(kept?.atts ?? [])],
      quotedContext: kept?.quotedContext ?? quote,
      returned: [
        ...back.map((r) => ({ clientId: r.clientId, content: r.content, atts: attsOf(r) })),
        ...(kept?.returned ?? []),
      ],
    },
    now
  )
  // 并进去的那份没写成（太大、存储满了）：原来那几条留着，不能两头都没有。
  if (saved) for (const r of back) forgetUnsent(r.clientId)
}

/** 并回输入框的那段字，从正文里拿掉。人已经改过它就找不到了，那是他现在写的，不动。 */
export function withoutReturned(draft: string, content: string): string {
  if (!content.trim()) return draft
  const at = `\n${draft}\n`.indexOf(`\n${content}\n`)
  if (at < 0) return draft
  return draft.slice(0, Math.max(0, at - 1)) + draft.slice(at + content.length + (at === 0 ? 1 : 0))
}

/**
 * 忘掉磁盘上那份（发出去了、或者被清空了）。
 *
 * **只管磁盘这一层。** 要一次清干净的只有 `clearComposerDrafts`（换人的时候）。
 */
export function forgetComposerDraft(topicId: string): void {
  const key = storageKey(topicId)
  if (key) storageRemove(key)
}

/** 按话题记在别处的那几样（待发附件、发件箱）怎么清：换人时跟着草稿一起。 */
const alsoForget: (() => void)[] = []
export function forgetWithDrafts(forget: () => void): void {
  alsoForget.push(forget)
}

/**
 * 抹掉全部草稿。换人登录 / 退出登录时调用（account.ts）。
 *
 * **两层都要清。** 只清磁盘那层等于没清：SPA 换账号不刷新页面，内存层活着，
 * 而 `loadComposerMemory` 排在 `loadComposerDraft` 前面——下一个人打开同一个房间，
 * 看到的是上一个人的半句话。
 */
export function clearComposerDrafts(): void {
  composerMemory.clear()
  for (const forget of alsoForget) forget()
  for (const key of [...storageKeys(KEY_PREFIX), ...storageKeys(UNSENT_PREFIX)]) storageRemove(key)
}

/** 改一条已发的消息、改到一半的字，在 `keptDrafts` 里按这条消息记。 */
export const editDraftKey = (messageId: string) => `edit-message:${messageId}`
