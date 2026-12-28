// 空间设置的几张表单：改了没保存，离开前要问；没改、改回去、存好了、正在删空间，都不问。
// 「问不问」看浏览器离开页面的那一问（`beforeunload` 被拦下）；站内跳转问的是同一份登记
// （`lib/unsavedChanges.ts`）。
import type { Component } from 'vue'
import type { Space } from '@/types'

import { createMemoryHistory, createRouter } from 'vue-router'
import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { cleanup, fireEvent, render, waitFor } from '@testing-library/vue'
import { createPinia } from 'pinia'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'

vi.mock('@/components/common/Editor/TipTapEditor.vue', () => ({
  default: { name: 'TipTapEditorStub', props: ['modelValue', 'aria-label', 'output'], template: '<div />' },
}))

import { blankTemplate } from '../templateDraft'
import TemplateFormView from '../TemplateFormView.vue'

import AccessView from './AccessView.vue'
import BasicInfoView from './BasicInfoView.vue'

import i18n, { setLocale } from '@/i18n'
import { installUnsavedGuard } from '@/lib/unsavedChanges'

const router = createRouter({
  history: createMemoryHistory(),
  routes: [{ path: '/:any(.*)*', name: 'SpacesDetailSettingsTemplates', component: { template: '<div />' } }],
})

beforeAll(() => {
  setLocale('zh-CN')
  installUnsavedGuard(
    router,
    async () => true,
    () => false
  )
})
afterEach(cleanup)

const asksBeforeLeaving = () => {
  const leaving = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(leaving)
  return leaving.defaultPrevented
}

function mount(view: unknown, props: Record<string, unknown>) {
  return render(view as Component, {
    props,
    global: { plugins: [createVuetify({ components, directives }), i18n, router, createPinia()] },
  })
}

const SPACE = { id: 8, name: '操作系统', intro: '每周一题', avatarId: null, visibleTaskLimit: null } as unknown as Space

describe('空间设置里改了没保存', () => {
  it('基本信息：改了名称要问，改回去、存好了不问', async () => {
    const view = mount(BasicInfoView, {
      space: SPACE,
      isManager: true,
      isOwner: true,
      saving: false,
      deleting: false,
    })
    await waitFor(() => expect((view.getByLabelText('名称') as HTMLInputElement).value).toBe('操作系统'))
    expect(asksBeforeLeaving()).toBe(false)

    await fireEvent.update(view.getByLabelText('名称'), '操作系统 2026')
    expect(asksBeforeLeaving()).toBe(true)
    await fireEvent.update(view.getByLabelText('名称'), '操作系统')
    expect(asksBeforeLeaving()).toBe(false)

    await fireEvent.update(view.getByLabelText('名称'), '操作系统 2026')
    await view.rerender({ space: { ...SPACE, name: '操作系统 2026' } })
    expect(asksBeforeLeaving()).toBe(false)
  })

  it('基本信息：正在删这个空间，离开不问', async () => {
    const view = mount(BasicInfoView, {
      space: SPACE,
      isManager: true,
      isOwner: true,
      saving: false,
      deleting: false,
    })
    await fireEvent.update(view.getByLabelText('名称'), '改了一半')
    await view.rerender({ deleting: true })

    expect(asksBeforeLeaving()).toBe(false)
  })

  it('开放范围：改了要问，和存着的一样不问', async () => {
    const view = mount(AccessView, { openScope: ['计算机学院'], openRequest: null, saving: false })
    expect(asksBeforeLeaving()).toBe(false)

    await fireEvent.update(view.container.querySelector('#space-access-scope')!, '计算机学院\n软件学院')
    expect(asksBeforeLeaving()).toBe(true)
    await view.rerender({ openScope: ['计算机学院', '软件学院'] })
    expect(asksBeforeLeaving()).toBe(false)
  })

  it('题目模板：写了要问，没写不问', async () => {
    const view = mount(TemplateFormView, {
      initial: blankTemplate(),
      isEditing: false,
      listRoute: { name: 'SpacesDetailSettingsTemplates' },
    })
    expect(asksBeforeLeaving()).toBe(false)

    await fireEvent.update(view.container.querySelector('#tpl-name')!, '实验报告')
    expect(asksBeforeLeaving()).toBe(true)
  })
})
