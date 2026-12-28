// One document, live: the Yjs document an editor binds to, the connection that
// keeps it in step with everyone else's, and who else is in it.
//
// The document is edited in the collaboration service (frontend/collab). This
// opens it with a ticket from the backend — asked again on every reconnect,
// because a ticket only opens a connection for a couple of minutes — and closes
// it when the document changes or the page goes away. Changes typed while the
// connection is down stay in the local document and merge in when it comes back;
// a document left before they did keeps its connection until they are in
// (`leaving`), and closing the page before that asks first.
//
// The same connection carries what the backend says about the document that is
// not its text (stateless messages from the service): a stored version moved on
// (`stores` counts them), a store of mine @-mentioned someone who cannot open it
// (`mentionedOutside`), its comments changed, an agent is answering a thread
// (both passed on through lib/docCommentSignals), one of its canvases changed
// (lib/docCanvasSignals).
//
// Nothing here saves anything: the service stores the document a few seconds
// after the typing stops.
//
// The editor gets the document only once the service has let this page in. A
// page built with another document schema is refused (lib/docSchema/version.ts):
// bound to the document, it would drop what it cannot parse and the drop would
// reach everyone. Refused that way, the connection is closed and the page says
// it needs a refresh.

import type { DocTicket } from '../api/docCollab'
import type { MentionedOutside } from '../api/messages'

import { onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { HocuspocusProvider, HocuspocusProviderWebsocket } from '@hocuspocus/provider'
import * as Y from 'yjs'

import { avatarColor } from '@/utils/avatar'
import { getAvatarUrl } from '@/utils/materials'

import { collabWsUrl, getDocTicket } from '../api/docCollab'
import { ApiError } from '../api/http'
import { announceCanvas } from '../lib/docCanvasSignals'
import { announceComments } from '../lib/docCommentSignals'
import { DOC_SCHEMA_MISMATCH } from '../lib/docSchema/version'
import { identityChanges } from '../lib/identity'
import { myAccount, myHandle } from '../me'

import { ensureDefaultAvatarId, isChosenAvatar } from './useChosenAvatar'

/** Somebody with the document open, as the service vouches for them. */
export interface DocPeer {
  clientId: number
  /** From the ticket; the service overwrites whatever a client claims. */
  handle: string
  agent: boolean
  /** What their own client calls them. */
  name: string
  avatar: string
  color: string
}

export interface DocSession {
  document: string
  doc: Y.Doc
  provider: HocuspocusProvider
  /** The local person, as their caret is labelled for everyone else. */
  user: { name: string; color: string; avatar: string }
}

/** `offline` is a connection that dropped or could not be made: what is typed meanwhile
 *  stays in the local document and merges in once it is back. `unopened` is a document
 *  that never opened — its ticket did not come — so there is nothing to type into and
 *  nothing that will sync; `reopen` asks again. */
export type DocConnection = 'connecting' | 'connected' | 'offline' | 'unopened'

/** One live connection to a document, and whether it still holds something of mine. */
interface Opened {
  document: string
  doc: Y.Doc
  provider: HocuspocusProvider
  /** Who was signed in when it was opened. */
  typist: string
  /** Something typed here has not reached the service yet. */
  unsent: () => boolean
  destroy: () => void
}

/** Every connection that is up, for the question asked before the page closes. */
const opened = new Set<Opened>()
/** Connections nobody looks at any more, kept until what was typed in them is in. */
const leaving = new Set<Opened>()

window.addEventListener('beforeunload', (event) => {
  if ([...opened].some((one) => one.unsent())) event.preventDefault()
})
// What one person typed is not sent with the next one's ticket. (Restoring the same person's
// sign-in counts as an identity change too, so whose it is decides, not that one came.)
watch(identityChanges, () => {
  for (const one of [...leaving]) if (one.typist !== myHandle()) one.destroy()
})

/** Done looking at `one`: closed at once, or as soon as what was typed in it has arrived. */
function leave(one: Opened) {
  if (!one.unsent() || one.typist !== myHandle()) return one.destroy()
  leaving.add(one)
  // Nobody is here to have a caret.
  one.provider.awareness?.setLocalState(null)
  one.provider.on('unsyncedChanges', () => {
    if (!one.unsent()) one.destroy()
  })
  one.provider.on('stateless', ({ payload }: { payload: string }) => {
    heard(one.document, payload, { deleted: one.destroy })
  })
  // Refused by the service, it will never take them. A ticket that did not come is not
  // that: the network may only be down (`connectToService` tells the two apart).
  one.provider.on('authenticationFailed', ({ reason }: { reason: string }) => {
    if (!reason.startsWith(NO_TICKET)) one.destroy()
  })
}

/** Thrown by `DocLiveSource.open`: this document will not be opened, however often it is asked. */
export class DocRefused extends Error {}

/** How the provider words an `authenticationFailed` whose ticket could not be fetched. */
const NO_TICKET = 'Failed to get token'

function connectToService(ticket: () => Promise<DocTicket>, first: DocTicket): Opened {
  const doc = new Y.Doc()
  const socket = new HocuspocusProviderWebsocket({ url: collabWsUrl() })
  let fresh: DocTicket | null = first
  const provider = new HocuspocusProvider({
    websocketProvider: socket,
    name: first.document,
    document: doc,
    // The first ticket was just fetched; every later connection asks again.
    token: async () => {
      try {
        const use = fresh ?? (await ticket())
        fresh = null
        return use.ticket
      } catch (cause) {
        // Not let in any more: what is left behind has nowhere to go.
        const refused = cause instanceof DocRefused || (cause instanceof ApiError && [403, 404].includes(cause.status))
        if (refused && leaving.has(one)) one.destroy()
        throw cause
      }
    },
  })
  // The provider counts its own handshake as unsynced too, so typing is told apart here.
  let typed = false
  doc.on('update', (_update: Uint8Array, origin: unknown) => {
    if (origin !== provider) typed = true
  })
  provider.on('unsyncedChanges', ({ number }: { number: number }) => {
    if (number === 0) typed = false
  })
  const one: Opened = {
    document: first.document,
    doc,
    provider,
    typist: myHandle(),
    unsent: () => typed && !first.read_only,
    destroy: () => {
      opened.delete(one)
      leaving.delete(one)
      provider.destroy()
      socket.destroy()
      doc.destroy()
    },
  }
  opened.add(one)
  // Back in a document left with something unsent: it is all here again, and goes in from here.
  for (const before of [...leaving]) {
    if (before.document !== one.document) continue
    Y.applyUpdate(doc, Y.encodeStateAsUpdate(before.doc))
    before.destroy()
  }
  provider.attach()
  return one
}

/** What the backend tells a document's open editors, as the service relays it. */
interface Heard {
  stored?: () => void
  /** 改了名字（项目资料库里的文档才改得了名）。 */
  renamed?: () => void
  /** 被删了：之后打的字不会存下来。 */
  deleted: () => void
  /** 我存回的这一版 @ 了打不开这份文档的人（后端 `api.doc_mentions`，只对我说）。 */
  mentionedOutside?: (outside: MentionedOutside) => void
}

function heard(document: string, payload: string, on: Heard) {
  let frame: Record<string, unknown>
  try {
    frame = JSON.parse(payload)
  } catch {
    return
  }
  if (frame.type === 'state' && frame.resource === 'doc') on.stored?.()
  else if (frame.type === 'state' && frame.resource === 'title') on.renamed?.()
  else if (frame.type === 'state' && frame.resource === 'deleted') on.deleted()
  else if (frame.type === 'state' && frame.resource === 'comments') announceComments(document, { kind: 'changed' })
  else if (frame.type === 'state' && frame.resource === 'canvas' && typeof frame.canvas === 'string')
    announceCanvas(frame.canvas)
  else if (frame.type === 'mention_outside' && frame.to === myHandle() && Array.isArray(frame.handles))
    on.mentionedOutside?.({
      room_id: String(frame.room_id),
      handles: frame.handles.map(String),
      may_add: !!frame.may_add,
      members_only: !!frame.members_only,
    })
  else if (frame.type === 'comment_activity' && typeof frame.thread === 'string') {
    const state = frame.state === 'working' ? 'working' : 'queued'
    const tool = typeof frame.tool === 'string' ? frame.tool : undefined
    announceComments(document, { kind: 'activity', thread: frame.thread, state, tool })
  }
}

/** How a caller opens its own kind of live document.
 *
 *  A living document asks the backend for a ticket by id (`getDocTicket`). A room
 *  file is opened by `(room, path)` instead, and the name it connects under is the
 *  one that call returns (`roomfile:<id>`) — not the id the caller watches. Both
 *  end up as the same `DocTicket`, so the socket half below is identical. */
export interface DocLiveSource {
  /** Which live document to be on, or null to be on none. Changing it reopens. */
  watch: () => string | null
  /** The ticket and the name to connect under, asked again on every reconnect. */
  open: (key: string) => Promise<DocTicket>
}

export function useDocCollab(document: () => string | null, source?: DocLiveSource) {
  const session = shallowRef<DocSession | null>(null)
  const connection = ref<DocConnection>('connecting')
  /** True once the document has arrived from the service at least once. */
  const synced = ref(false)
  /** The ticket said this person may only read. */
  const readOnly = ref(false)
  /** 只能提修改建议（导师）：打的字一律记成修订，服务端也只收这些。 */
  const suggestOnly = ref(false)
  const peers = shallowRef<DocPeer[]>([])
  const error = ref<string | null>(null)
  /** The service speaks another document schema: this page has to be reloaded. */
  const outdated = ref(false)
  /** How many times a version of this document was stored while it was open. */
  const stores = ref(0)
  /** How many times it was renamed while it was open. */
  const renames = ref(0)
  /** Somebody deleted it while it was open: nothing typed here is kept any more. */
  const deleted = ref(false)
  /** The last store of mine that @-mentioned people who cannot open the document. */
  const mentionedOutside = shallowRef<MentionedOutside | null>(null)
  let close: ((keep: boolean) => void) | null = null
  let generation = 0
  /** The id being opened, for `reopen`. */
  let current: string | null = null

  /** `keep`: what was typed may still go in; false where the document takes nothing any more. */
  function teardown(keep = true) {
    close?.(keep)
    close = null
    session.value = null
    peers.value = []
    synced.value = false
    connection.value = 'connecting'
  }

  async function open(id: string) {
    const mine = ++generation
    current = id
    teardown()
    error.value = null
    outdated.value = false
    deleted.value = false
    let first: DocTicket
    try {
      first = await (source ? source.open(id) : getDocTicket(id))
    } catch (cause) {
      if (mine === generation) {
        error.value = cause instanceof Error ? cause.message : String(cause)
        connection.value = 'unopened'
      }
      return
    }
    if (mine !== generation) return
    readOnly.value = first.read_only
    suggestOnly.value = first.suggest_only
    const live = connectToService(() => (source ? source.open(id) : getDocTicket(id)), first)
    const { doc, provider } = live
    // 「这个人挑过头像吗」要先知道全局默认头像的 id（见 useChosenAvatar）：注册时
    // profile 一律被填上默认头像，直接 getAvatarUrl 会给没挑过的人配同一张脸。幂等，
    // 问一次全进程共用。问在「真的开了文档」这一刻，不在这里构造的时候：构造这一包
    // 却不打开任何文档的地方（预览格里没在编辑的那一份）不该因此发请求。
    ensureDefaultAvatarId()
    const account = myAccount()
    const user = {
      name: account?.nickname || account?.username || '',
      color: avatarColor(account?.username ?? ''),
      avatar: account && isChosenAvatar(account.avatarId) ? getAvatarUrl(account.avatarId) : '',
    }
    provider.setAwarenessField('user', user)
    provider.on('status', ({ status }: { status: string }) => {
      // Left behind (`leave`), it speaks for a document this is no longer on.
      if (mine !== generation) return
      connection.value = status === 'connected' ? 'connected' : status === 'connecting' ? 'connecting' : 'offline'
    })
    provider.on('synced', ({ state }: { state: boolean }) => {
      if (state && mine === generation) synced.value = true
    })
    provider.on('authenticated', () => {
      if (mine === generation && !session.value) session.value = { document: first.document, doc, provider, user }
    })
    provider.on('stateless', ({ payload }: { payload: string }) => {
      if (mine !== generation) return
      // Keyed by the id the caller watches, which is what the panels that listen
      // for comment/mention signals subscribe under (a living document's own id),
      // not the service's name for the document (`doc:<id>`, `roomfile:<id>`).
      heard(id, payload, {
        stored: () => stores.value++,
        mentionedOutside: (outside) => (mentionedOutside.value = outside),
        renamed: () => renames.value++,
        deleted: () => {
          generation++
          teardown(false)
          deleted.value = true
          connection.value = 'offline'
        },
      })
    })
    provider.on('authenticationFailed', ({ reason }: { reason: string }) => {
      if (mine !== generation) return
      if (reason === DOC_SCHEMA_MISMATCH) {
        teardown(false)
        outdated.value = true
      }
      connection.value = 'offline'
    })
    const readPeers = () => {
      const states = provider.awareness?.getStates() ?? new Map()
      const out: DocPeer[] = []
      states.forEach((state, clientId) => {
        if (clientId === doc.clientID) return
        const u = (state as { user?: Record<string, unknown> }).user
        if (!u?.handle) return
        out.push({
          clientId,
          handle: String(u.handle),
          agent: !!u.agent,
          name: String(u.name || u.handle),
          avatar: String(u.avatar || ''),
          color: String(u.color || avatarColor(String(u.handle))),
        })
      })
      peers.value = out
    }
    provider.awareness?.on('change', readPeers)
    close = (keep) => {
      provider.awareness?.off('change', readPeers)
      if (keep) leave(live)
      else live.destroy()
    }
  }

  watch(
    source?.watch ?? document,
    (id) => {
      if (id) void open(id)
      else {
        generation++
        current = null
        teardown()
      }
    },
    { immediate: true }
  )

  onBeforeUnmount(() => {
    generation++
    teardown()
  })

  /** The document never opened (`unopened`): ask for its ticket again. */
  function reopen() {
    if (current) void open(current)
  }

  return {
    reopen,
    session,
    connection,
    synced,
    readOnly,
    suggestOnly,
    peers,
    error,
    outdated,
    stores,
    renames,
    deleted,
    mentionedOutside,
  }
}
