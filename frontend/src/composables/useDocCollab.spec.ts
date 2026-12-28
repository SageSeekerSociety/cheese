// A page whose document schema the collaboration service does not speak must
// never bind an editor to the document: it would drop what it cannot parse and
// write the drop back for everyone. Refused for that reason, the page holds no
// document and says it needs a refresh; refused for any other reason, it is
// just offline.
import type { Doc } from 'yjs'

import { defineComponent, nextTick } from 'vue'
import { render } from '@testing-library/vue'
import { describe, expect, it, vi } from 'vitest'

import { DOC_SCHEMA_MISMATCH } from '../lib/docSchema/version'
import { identityChanges } from '../lib/identity'

import { useDocCollab } from './useDocCollab'

const { providers, FakeProvider, signedIn } = vi.hoisted(() => {
  type Handler = (payload: never) => void
  const providers: InstanceType<typeof FakeProvider>[] = []
  class FakeProvider {
    handlers = new Map<string, Handler[]>()
    awareness = { getStates: () => new Map(), on: () => {}, off: () => {}, setLocalState: () => {} }
    destroyed = false
    constructor(readonly configuration: { document: Doc }) {
      providers.push(this)
    }
    on(event: string, handler: Handler) {
      this.handlers.set(event, [...(this.handlers.get(event) ?? []), handler])
    }
    emit(event: string, payload: unknown) {
      for (const handler of this.handlers.get(event) ?? []) handler(payload as never)
    }
    attach() {}
    setAwarenessField() {}
    destroy() {
      this.destroyed = true
    }
  }
  return { providers, FakeProvider, signedIn: { handle: 'alice' } }
})

vi.mock('@hocuspocus/provider', () => ({
  HocuspocusProvider: FakeProvider,
  HocuspocusProviderWebsocket: class {
    destroy() {}
  },
}))
vi.mock('../api/docCollab', () => ({
  collabWsUrl: () => 'ws://collab.test/',
  getDocTicket: async () => ({ document: 'doc:r1', ticket: 'ticket', read_only: false }),
}))
vi.mock('../me', () => ({ myAccount: () => null, myHandle: () => signedIn.handle }))
// 会话里那个人挑没挑过头像，`useChosenAvatar` 要问一次全局默认头像的 id。这条用例
// 不关心头像，但不接住就是一条真请求（happy-dom 下打到默认地址 127.0.0.1:3000）。
vi.mock('@/api/avatars', () => ({
  getDefaultAvatarId: vi.fn().mockResolvedValue({ avatarId: 1 }),
}))

async function opened() {
  let collab!: ReturnType<typeof useDocCollab>
  const before = providers.length
  const page = render(
    defineComponent({
      setup() {
        collab = useDocCollab(() => 'r1')
        return () => null
      },
    })
  )
  await vi.waitFor(() => expect(providers.length).toBeGreaterThan(before))
  return { collab, provider: providers[providers.length - 1], stop: () => page.unmount() }
}

describe('opening a room’s document', () => {
  it('hands the document to the editor once the service has let the page in', async () => {
    const { collab, provider, stop } = await opened()
    expect(collab.session.value).toBeNull()
    provider.emit('authenticated', { scope: 'read-write' })
    await nextTick()
    expect(collab.session.value).not.toBeNull()
    expect(collab.outdated.value).toBe(false)
    stop()
  })

  it('refused for speaking another document schema, holds no document and asks for a refresh', async () => {
    const { collab, provider, stop } = await opened()
    provider.emit('authenticationFailed', { reason: DOC_SCHEMA_MISMATCH })
    await nextTick()
    expect(collab.outdated.value).toBe(true)
    expect(collab.session.value).toBeNull()
    expect(provider.destroyed).toBe(true)
    stop()
  })

  it('refused after it had the document, lets go of it', async () => {
    const { collab, provider, stop } = await opened()
    provider.emit('authenticated', { scope: 'read-write' })
    // The service is replaced by a build of another schema and the page reconnects.
    provider.emit('authenticationFailed', { reason: DOC_SCHEMA_MISMATCH })
    await nextTick()
    expect(collab.session.value).toBeNull()
    expect(collab.outdated.value).toBe(true)
    stop()
  })

  it('refused for any other reason, is offline and not asked to refresh', async () => {
    const { collab, provider, stop } = await opened()
    provider.emit('authenticationFailed', { reason: 'permission-denied' })
    await nextTick()
    expect(collab.outdated.value).toBe(false)
    expect(collab.connection.value).toBe('offline')
    stop()
  })
})

describe('something typed that has not reached the service', () => {
  /** Whether closing the page now would ask first. */
  const asksBeforeClosing = () => {
    const event = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(event)
    return event.defaultPrevented
  }
  async function typedOffline(text: string) {
    const page = await opened()
    page.provider.emit('authenticated', { scope: 'read-write' })
    await nextTick()
    page.provider.emit('unsyncedChanges', { number: 0 })
    page.provider.emit('status', { status: 'disconnected' })
    page.collab.session.value!.doc.getText('t').insert(0, text)
    return page
  }

  it('asks before the page closes, and keeps the connection of a document left until it is in', async () => {
    const { provider, stop } = await typedOffline('offline words')
    expect(asksBeforeClosing()).toBe(true)
    stop()
    expect(provider.destroyed).toBe(false)
    expect(asksBeforeClosing()).toBe(true)

    provider.emit('unsyncedChanges', { number: 0 })
    expect(provider.destroyed).toBe(true)
    expect(asksBeforeClosing()).toBe(false)
  })

  it('is there when the document is opened again before it was in', async () => {
    const first = await typedOffline('offline words')
    first.stop()
    const again = await opened()
    again.provider.emit('authenticated', { scope: 'read-write' })
    await nextTick()
    expect(again.collab.session.value!.doc.getText('t').toString()).toBe('offline words')
    expect(first.provider.destroyed).toBe(true)
    // Still not in: the new connection is the one that owes it now.
    expect(asksBeforeClosing()).toBe(true)
    again.provider.emit('unsyncedChanges', { number: 0 })
    again.stop()
    expect(again.provider.destroyed).toBe(true)
  })

  it('does not go in under the next person’s name', async () => {
    const { provider, stop } = await typedOffline('offline words')
    stop()
    // The same person's sign-in was restored: nothing changes.
    identityChanges.value += 1
    await nextTick()
    expect(provider.destroyed).toBe(false)

    signedIn.handle = 'bob'
    identityChanges.value += 1
    await nextTick()
    signedIn.handle = 'alice'
    expect(provider.destroyed).toBe(true)
    expect(asksBeforeClosing()).toBe(false)
  })

  it('does not hold a document nothing was typed in', async () => {
    const { provider, stop } = await opened()
    provider.emit('authenticated', { scope: 'read-write' })
    await nextTick()
    expect(asksBeforeClosing()).toBe(false)
    stop()
    expect(provider.destroyed).toBe(true)
  })
})

describe('a document deleted while it is open', () => {
  it('lets go of it and says so: nothing typed afterwards would be kept', async () => {
    const { collab, provider, stop } = await opened()
    provider.emit('authenticated', { scope: 'read-write' })
    await nextTick()
    provider.emit('stateless', { payload: JSON.stringify({ type: 'state', resource: 'deleted' }) })
    await nextTick()
    expect(collab.deleted.value).toBe(true)
    expect(collab.session.value).toBeNull()
    expect(provider.destroyed).toBe(true)
    stop()
  })
})

describe('a store of mine that mentions people who cannot open the document', () => {
  const frame = (to: string) =>
    JSON.stringify({ type: 'mention_outside', to, room_id: 'r', handles: ['carol'], may_add: true, members_only: true })

  it('is told to me, and only to me', async () => {
    const { collab, provider, stop } = await opened()
    provider.emit('authenticated', { scope: 'read-write' })
    await nextTick()
    provider.emit('stateless', { payload: frame('bob') })
    await nextTick()
    expect(collab.mentionedOutside.value).toBeNull()
    provider.emit('stateless', { payload: frame('alice') })
    await nextTick()
    expect(collab.mentionedOutside.value).toEqual({
      room_id: 'r',
      handles: ['carol'],
      may_add: true,
      members_only: true,
    })
    stop()
  })
})
