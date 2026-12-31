// 退出频道：公开频道当场退出，提示上的「撤销」把人加回去；私密频道退出之后自己回不来，
// 先问一句，答「取消」就什么也没发生；退出正开着的私密频道，人回到项目首页。
import type { Router } from 'vue-router'

import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

/** 我在不在这个频道里，服务器上的那一份。 */
const inside = new Set<string>()
vi.mock('@/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api')>()),
  joinChannel: async (id: string) => void inside.add(id),
  leaveChannel: async (id: string) => void inside.delete(id),
}))

type Notice = { action?: { label: string; onClick: () => void } }
const notices: Notice[] = []
vi.mock('@/lib/toast', () => {
  const toast = (_text: string, options: Notice = {}) => void notices.push(options)
  return { toast: Object.assign(toast, { error: () => {} }) }
})

import { leaveChannel } from './topicActions'

import { closeDialog, dialogs } from '@/plugins/dialog'

const OPEN = { id: 'c1', project_id: 'p1', title: '前端' }
const PRIVATE = { id: 'c2', project_id: 'p1', title: '机密', members_only: true }

function routerAt(topicId: string) {
  const went: unknown[] = []
  const router = {
    currentRoute: { value: { name: 'workspace-topic', params: { projectId: 'p1', topicId } } },
    replace: async (to: unknown) => void went.push(to),
  } as unknown as Router
  return { router, went }
}

beforeEach(() => {
  setActivePinia(createPinia())
  inside.clear()
  inside.add('c1').add('c2')
  notices.length = 0
  dialogs.splice(0)
})

describe('退出频道', () => {
  it('公开频道不问，当场退出；点「撤销」又在里面了', async () => {
    await leaveChannel(OPEN, routerAt('c1').router)
    expect(dialogs).toHaveLength(0)
    expect(inside.has('c1')).toBe(false)

    notices.at(-1)!.action!.onClick()
    await vi.waitFor(() => expect(inside.has('c1')).toBe(true))
  })

  it('已归档的频道加不回来，不给撤销', async () => {
    await leaveChannel({ ...OPEN, archived: true }, routerAt('c1').router)
    expect(inside.has('c1')).toBe(false)
    expect(notices.at(-1)!.action).toBeUndefined()
  })

  it('私密频道先问：答「取消」人还在里面', async () => {
    const { router, went } = routerAt('c2')
    const leaving = leaveChannel(PRIVATE, router)
    expect(dialogs).toHaveLength(1)
    closeDialog(dialogs[0].id, false)
    await leaving
    expect(inside.has('c2')).toBe(true)
    expect(went).toEqual([])
  })

  it('私密频道答应了才退出，正开着它时回到项目首页', async () => {
    const { router, went } = routerAt('c2')
    const leaving = leaveChannel(PRIVATE, router)
    closeDialog(dialogs[0].id, true)
    await leaving
    expect(inside.has('c2')).toBe(false)
    expect(went).toHaveLength(1)
  })
})
