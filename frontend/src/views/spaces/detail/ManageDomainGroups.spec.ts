// 域名组管理：没读到说没读到，不说「暂无域名组」；没存成说原因、框和写的都留着；组描述
// 打开编辑时看得到，保存时一起存。
import type { Component } from 'vue'

import { createMemoryHistory, createRouter } from 'vue-router'
import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/vue'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const listDomainGroups = vi.fn()
const updateDomainGroup = vi.fn()
vi.mock('@/api/spaces', () => ({
  SpacesApi: {
    listDomainGroups: (...a: unknown[]) => listDomainGroups(...a),
    updateDomainGroup: (...a: unknown[]) => updateDomainGroup(...a),
  },
}))
const toastError = vi.fn()
vi.mock('vuetify-sonner', () => ({ toast: { success: vi.fn(), error: (...a: unknown[]) => toastError(...a) } }))

import ManageDomainGroups from './ManageDomainGroups.vue'

import { ApiError } from '@/api/http'
import i18n, { setLocale } from '@/i18n'
import { useSpaceStore } from '@/stores/space'

const GROUP = { id: 3, name: '本校', description: '教职工和学生', domains: ['example.edu'] }

async function mount() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/spaces/:spaceId/groups', component: { template: '<div />' } }],
  })
  await router.push('/spaces/11/groups')
  const pinia = createPinia()
  setActivePinia(pinia)
  useSpaceStore().setCurrentSpaceId(11)
  return render(ManageDomainGroups as Component, {
    global: { plugins: [createVuetify({ components, directives }), router, pinia, i18n] },
  })
}

beforeEach(() => {
  setLocale('zh-CN')
  vi.stubGlobal('visualViewport', new EventTarget())
  vi.spyOn(console, 'error').mockImplementation(() => {})
  listDomainGroups.mockReset().mockResolvedValue({ groups: [GROUP] })
  updateDomainGroup.mockReset().mockResolvedValue({})
  toastError.mockReset()
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('域名组管理', () => {
  it('没读到时说没读到、给重试，重试成功就列出来', async () => {
    listDomainGroups.mockRejectedValueOnce(new ApiError(500, '服务暂时不可用'))
    await mount()

    await screen.findByText('加载域名组失败')
    expect(screen.queryByText('暂无域名组')).toBeNull()
    await fireEvent.click(screen.getByRole('button', { name: '重试' }))

    await screen.findByText('本校')
  })

  it('编辑时看得到组描述，保存时一起交上去', async () => {
    await mount()
    await fireEvent.click(await screen.findByRole('button', { name: '编辑域名组' }))
    const description = (await screen.findByLabelText('组描述')) as HTMLTextAreaElement
    expect(description.value).toBe('教职工和学生')

    await fireEvent.update(description, '只给教职工')
    await fireEvent.click(screen.getByRole('button', { name: '确认' }))

    await waitFor(() =>
      expect(updateDomainGroup).toHaveBeenCalledWith(11, 3, expect.objectContaining({ description: '只给教职工' }))
    )
  })

  it('没存成：说服务端那句原因，框和写的都还在', async () => {
    updateDomainGroup.mockRejectedValue(new ApiError(409, '已经有同名的域名组'))
    await mount()
    await fireEvent.click(await screen.findByRole('button', { name: '编辑域名组' }))
    await fireEvent.update(await screen.findByLabelText('组名称'), '全校')
    await fireEvent.click(screen.getByRole('button', { name: '确认' }))

    await waitFor(() => expect(toastError).toHaveBeenCalledWith('已经有同名的域名组'))
    expect((screen.getByLabelText('组名称') as HTMLInputElement).value).toBe('全校')
  })
})
