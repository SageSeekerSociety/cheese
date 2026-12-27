// The platform's lines in a room, rendered in the reader's language.
//
// The backend stores which sentence it said and with what (`meta.i18n.<field>`
// = `{ key, params }`, see `backend/app/core/sentences.py`) beside the
// finished Chinese text. The sentence is looked up here, at display time, so a
// language switch re-renders the lines already on screen. A line without a key
// (written before lines had one) or with a key this build does not know shows
// the stored text.
//
// An error the backend refuses with is said the same way: `error.i18n` in the
// error body is `{ key, params }` from the `apiError` catalog (see
// `app/core/errors.py`), and the API clients render it here into the error's
// `message`, falling back to the server's own sentence.

import type { Block } from '../cx_types'

import i18n, { platformSentencesLanded } from '@/i18n'

/** A stored sentence: its `roomNotice` or `apiError` key and its parameters. */
export interface NoticeMessage {
  key: string
  params?: Record<string, unknown>
}

/** The fields of an event block that can hold a platform sentence. */
export type NoticeField = 'content' | 'detail' | 'detail_label' | 'title'

function isMessage(value: unknown): value is NoticeMessage {
  if (!value || typeof value !== 'object') return false
  const key = (value as { key?: unknown }).key
  return typeof key === 'string' && /^\w+$/.test(key)
}

/** Several items said as one parameter (`listing()` in `app/core/sentences.py`). */
interface NoticeListing {
  list: unknown[]
  quoted?: boolean
}

function isListing(value: unknown): value is NoticeListing {
  return !!value && typeof value === 'object' && Array.isArray((value as { list?: unknown }).list)
}

// Joined the way the reader's language joins a list. Chinese takes the narrow
// style: the long one ends in 「和」, which the stored sentence never had.
export function joined(items: string[]): string {
  const locale = String(i18n.global.locale.value)
  return new Intl.ListFormat(locale, {
    type: 'conjunction',
    style: locale.startsWith('zh') ? 'narrow' : 'long',
  }).format(items)
}

// A parameter can itself be a sentence (a word the line chooses), a listing
// said inside the sentence, or a list of sentences, one per line — the rows of
// a detail.
function param(value: unknown): unknown {
  if (Array.isArray(value)) return value.map((item) => String(param(item))).join('\n')
  if (isListing(value)) {
    const items = value.list.map((item) => String(param(item)))
    return joined(value.quoted ? items.map((item) => i18n.global.t('global.listItemQuoted', { item })) : items)
  }
  return isMessage(value) ? renderNoticeMessage(value, '') : value
}

// The catalog entry a key names. The backend's two catalogs share one key space
// (`app/core/sentences.py` refuses a key in both), so at most one of these matches.
// `zh-CN` is the complete catalog; asking it keeps a key that only lacks
// English on the fallback path of vue-i18n rather than on `fallback`. It is
// also the part that arrives after the first page (`loadPlatformSentences`), so
// the reader's own catalog is asked too: an English reader in that gap reads the
// English sentence, not the server's Chinese one.
function entryOf(key: string): string | null {
  const { te } = i18n.global
  if (te(`roomNotice.${key}`, 'zh-CN') || te(`roomNotice.${key}`)) return `roomNotice.${key}`
  if (te(`apiError.${key}`, 'zh-CN') || te(`apiError.${key}`)) return `apiError.${key}`
  return null
}

/** `message` in the reader's language, or `fallback` when it is not a sentence the catalog has. */
export function renderNoticeMessage(message: unknown, fallback: string): string {
  if (!isMessage(message)) return fallback
  // Read so a computed or render that ran before the backend's sentences landed runs again then.
  void platformSentencesLanded.value
  const entry = entryOf(message.key)
  if (!entry) return fallback
  const params: Record<string, unknown> = {}
  for (const [name, value] of Object.entries(message.params ?? {})) params[name] = param(value)
  const count = params.count
  return typeof count === 'number' ? i18n.global.t(entry, params, count) : i18n.global.t(entry, params)
}

/** The sentence of an API error body: its catalog key (`error.i18n`) in the
 *  reader's language, else `serverWords`, the server's own sentence. */
export function refusalText(body: unknown, serverWords: string): string {
  return renderNoticeMessage((body as { error?: { i18n?: unknown } } | null)?.error?.i18n, serverWords)
}

/** What a refusal body says, in the reader's language: for the callers that
 *  read a response themselves instead of through the two API clients. */
export function refusalWords(body: unknown): string {
  const said = body as { message?: string; error?: { message?: string } } | null
  return refusalText(body, said?.message || said?.error?.message || '')
}

/** One field of an event block, in the reader's language. */
export function noticeText(block: Block, field: NoticeField = 'content'): string {
  const meta = (block.meta as Record<string, unknown> | null) ?? null
  const stored = field === 'content' ? block.content : meta?.[field]
  const fallback = typeof stored === 'string' ? stored : ''
  const keys = meta?.i18n as Record<string, unknown> | undefined
  return renderNoticeMessage(keys?.[field], fallback)
}

/** One text field of an API response, in the reader's language. A field the
 *  backend said with `say()` has its key beside it, as `i18n.<field>`. */
export function responseText(owner: object, field: string): string {
  const record = owner as Record<string, unknown>
  const fallback = typeof record[field] === 'string' ? (record[field] as string) : ''
  const keys = record.i18n as Record<string, unknown> | undefined
  return renderNoticeMessage(keys?.[field], fallback)
}

// The notices whose sentence names someone the same event also woke: the AI
// teammate a person handed the unread messages to (`pendingHandedTo`, a turn
// starts for it) and the one reopened to fix checks that failed after a merge
// (`mainChecksFailedReopened`, it is handed the work), and the one asked to
// wake the app in the preview (`previewWakeRequested`, a turn starts for it).
// Each maps to the parameter that names it. Every other name in a notice told
// nobody.
const WOKEN: Record<string, string> = {
  pendingHandedTo: 'seat',
  mainChecksFailedReopened: 'agent',
  previewWakeRequested: 'seat',
}

/** Which `<@handle>` in `block`'s sentence was notified by the event it records. */
export function noticeNotified(block: Block): (handle: string) => boolean {
  const meta = (block.meta as Record<string, unknown> | null) ?? null
  const said = (meta?.i18n as Record<string, unknown> | undefined)?.content
  if (!isMessage(said)) return () => false
  const field = WOKEN[said.key]
  const token = field ? said.params?.[field] : undefined
  const handle = typeof token === 'string' ? /^<@([\w-]+)>$/.exec(token)?.[1] : undefined
  return (h) => h === handle
}
