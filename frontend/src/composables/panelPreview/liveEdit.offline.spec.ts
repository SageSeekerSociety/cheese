// 在预览里和大家一起改一份文件：断网时打了字、收起了编辑，联网后这些字仍然进的是那一份文件。
import type { Doc } from 'yjs'
import type { PreviewState } from './previewState'
import type { PanelPreviewProps } from './types'

import { defineComponent, nextTick, reactive, ref } from 'vue'
import { render } from '@testing-library/vue'
import { expect, it, vi } from 'vitest'

import { usePanelPreviewLiveEdit } from './liveEdit'

type Handler = (payload: never) => void
interface Connection {
  configuration: { document: Doc; name: string; token: () => Promise<string> }
  emit: (event: string, payload: unknown) => void
}
const { connections } = vi.hoisted(() => ({ connections: [] as Connection[] }))

vi.mock('@hocuspocus/provider', () => ({
  HocuspocusProvider: class {
    handlers = new Map<string, Handler[]>()
    awareness = { getStates: () => new Map(), on: () => {}, off: () => {}, setLocalState: () => {} }
    constructor(readonly configuration: Connection['configuration']) {
      connections.push(this)
    }
    on(event: string, handler: Handler) {
      this.handlers.set(event, [...(this.handlers.get(event) ?? []), handler])
    }
    emit(event: string, payload: unknown) {
      for (const handler of this.handlers.get(event) ?? []) handler(payload as never)
    }
    attach() {}
    setAwarenessField() {}
    destroy() {}
  },
  HocuspocusProviderWebsocket: class {
    destroy() {}
  },
}))
vi.mock('@/api/roomFileCollab', () => ({
  openRoomFileLive: async (room: string, path: string) => ({
    enabled: true,
    document: `roomfile:${room}/${path}`,
    ticket: `ticket for ${room}/${path}`,
    read_only: false,
  }),
}))
vi.mock('@/api/avatars', () => ({ getDefaultAvatarId: vi.fn().mockResolvedValue({ avatarId: 1 }) }))

const fileAt = (path: string) => ({ path, content: 'x', version: 'v1' })

it('what was typed offline goes into the file it was typed in, whichever one is being edited by then', async () => {
  const previewFile = ref(fileAt('a.md'))
  const state = { previewFile, documentType: ref({ view: 'markdown' }) } as unknown as PreviewState
  const props = reactive({ topicId: 'room' }) as unknown as PanelPreviewProps
  let edit!: ReturnType<typeof usePanelPreviewLiveEdit>
  render(
    defineComponent({
      setup() {
        edit = usePanelPreviewLiveEdit({ props, state, refreshDocument: () => {} })
        return () => null
      },
    })
  )
  edit.begin()
  await vi.waitFor(() => expect(connections).toHaveLength(1))
  const [first] = connections
  // The first ticket opens the connection; every reconnect asks for another.
  await first.configuration.token()
  first.emit('unsyncedChanges', { number: 0 })
  first.emit('status', { status: 'disconnected' })
  first.configuration.document.getText('t').insert(0, 'offline words')

  edit.end()
  await nextTick()
  expect(await first.configuration.token()).toBe('ticket for room/a.md')

  previewFile.value = fileAt('b.md')
  await nextTick()
  edit.begin()
  await vi.waitFor(() => expect(connections).toHaveLength(2))
  expect(await first.configuration.token()).toBe('ticket for room/a.md')
})
