// 手机上传文件/照片这件事。
//
// 两条都不是样式偏好：
//  * 文件选择框藏起来的方式决定它还打不打得开。iOS Safari 拒绝用脚本打开一个
//    display:none 的 <input type=file>，按钮点下去毫无反应——这正是手机上「上传
//    那个键点不动」的样子。所以这里断言的是"它还在布局里"。
//  * 手机上没有截图可贴、也没有东西可拖，所以照片得有自己的入口。
import type { Component } from 'vue'
import type { Topic } from '@/cx_types'

import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { fireEvent, render, screen } from '@testing-library/vue'
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api')>()),
  uploadAttachment: async (_topic: string, file: File) => ({ path: `uploads/${file.name}`, mime: file.type }),
}))

import ChatPanel from './ChatPanel.vue'

import i18n, { setLocale } from '@/i18n'
import { loadMarkdownReader } from '@/test/markdownReader'

const Panel = ChatPanel as unknown as Component

const topic = {
  id: 't1',
  project_id: 'p1',
  parent_id: null,
  title: 't',
  kind: 'topic',
  status: 'active',
  created_by: 'u',
  created_at: '2026-09-08T00:00:00Z',
  updated_at: '2026-09-08T00:00:00Z',
} as Topic

beforeEach(() => {
  // These assertions read the Chinese copy.
  setLocale('zh-CN')
  // 「+」的菜单和底部面板是 VOverlay：happy-dom 没有 ResizeObserver、visualViewport，不补上浮层挂不起来。
  if (!('ResizeObserver' in globalThis)) {
    ;(globalThis as unknown as { ResizeObserver: unknown }).ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  }
  vi.stubGlobal('visualViewport', {
    width: 390,
    height: 844,
    offsetLeft: 0,
    offsetTop: 0,
    addEventListener() {},
    removeEventListener() {},
  })
  vi.stubGlobal(
    'WebSocket',
    class {
      close() {}
      send() {}
      addEventListener() {}
      removeEventListener() {}
    }
  )
  vi.stubGlobal('fetch', async (url: string) => ({
    ok: true,
    status: 200,
    json: async () =>
      String(url).includes('/progress')
        ? { code: 200, data: { items: [], updated_at: null } }
        : { code: 200, data: { data: [], total: 0 } },
  }))
})

/** 手机宽度：Vuetify 的断点读的是 window.innerWidth。 */
function mount(width: number, props: Record<string, unknown> = {}) {
  Object.defineProperty(window, 'innerWidth', { value: width, configurable: true })
  const { container } = render(Panel, {
    props: { topic, showComposer: true, ...props },
    global: { plugins: [createVuetify({ components, directives }), i18n] },
  })
  return container
}

function fileInputs(c: Element): HTMLInputElement[] {
  return Array.from(c.querySelectorAll<HTMLInputElement>('.composer-actions input[type="file"]'))
}

beforeAll(loadMarkdownReader)

describe('输入区的上传入口', () => {
  it('文件选择框藏起来但没有被 display:none —— 那样 iOS 上按钮就点不动了', () => {
    const inputs = fileInputs(mount(390))
    expect(inputs.length).toBeGreaterThan(0)
    for (const input of inputs) {
      expect(input.className).not.toContain('d-none')
      expect(getComputedStyle(input).display).not.toBe('none')
      expect(getComputedStyle(input).visibility).not.toBe('hidden')
    }
  })

  it('手机上照片和视频有自己的入口，点它打开的是相册（accept=image/*,video/*）', async () => {
    const c = mount(390)
    const media = fileInputs(c).find((i) => i.accept === 'image/*,video/*')
    expect(media).toBeTruthy()
    const opened = vi.spyOn(media!, 'click')
    await fireEvent.click(c.querySelector('[aria-label="更多操作"]')!)
    await fireEvent.click(await screen.findByRole('menuitem', { name: '发送照片或视频' }))
    expect(opened).toHaveBeenCalled()
  })

  it('点回形针打开的是任意文件，不是相册', async () => {
    const c = mount(390)
    const any = fileInputs(c).find((i) => !i.accept)
    expect(any).toBeTruthy()
    const opened = vi.spyOn(any!, 'click')
    await fireEvent.click(c.querySelector('[aria-label="更多操作"]')!)
    await fireEvent.click(await screen.findByRole('menuitem', { name: '上传文件（每个最大 10MB，视频 200MB）' }))
    expect(opened).toHaveBeenCalled()
  })

  // 桌面上截图一贴、文件一拖就完事了，「+」里不必再多一项「照片」。
  it('桌面上「+」里没有「照片」那一项', async () => {
    const c = mount(1440)
    await fireEvent.click(c.querySelector('[aria-label="更多操作"]')!)
    await screen.findByRole('menuitem', { name: '上传文件（每个最大 10MB，视频 200MB）' })
    expect(screen.queryByRole('menuitem', { name: '发送照片或视频' })).toBeNull()
  })
})

describe('把文件拖到消息上', () => {
  const dropOnMessages = (c: Element) =>
    fireEvent.drop(c.querySelector('.composer')?.previousElementSibling ?? c.firstElementChild!, {
      dataTransfer: { types: ['Files'], files: [new File(['x'], '实验记录.txt', { type: 'text/plain' })] },
    })

  it('没对准输入框也算给这条消息：文件进了输入框的待发条', async () => {
    await dropOnMessages(mount(1440))
    expect(await screen.findByRole('button', { name: '移除 实验记录.txt' })).toBeTruthy()
  })

  it('这里不能说话时不收', async () => {
    await dropOnMessages(mount(1440, { topic: { ...topic, id: 't2' }, composerClosed: '频道已归档' }))
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(screen.queryByRole('button', { name: '移除 实验记录.txt' })).toBeNull()
  })
})
