import type { DocEditPolicyState } from '../api'

import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { cleanup, fireEvent, render } from '@testing-library/vue'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { setLocale } from '../i18n'

import ProjectDocEditPolicySettings from './ProjectDocEditPolicySettings.vue'

const UI = { plugins: [createVuetify({ components, directives })] }

function policy(overrides: Partial<DocEditPolicyState> = {}): DocEditPolicyState {
  return { mode: 'suggest_human_edited', ...overrides }
}

beforeEach(() => setLocale('zh-CN'))
afterEach(cleanup)

function mount(props: {
  state: DocEditPolicyState | null
  error?: string
  busy?: boolean
  readonly?: boolean
  agentName?: string
}) {
  return render(ProjectDocEditPolicySettings, {
    props: { error: '', busy: false, readonly: false, agentName: '芝士', ...props },
    global: UI,
  })
}

describe('ProjectDocEditPolicySettings', () => {
  it('shows the default mode and emits the chosen mode upward', async () => {
    const view = mount({ state: policy() })
    const def = await view.findByRole('radio', { name: /人改过的文档待采纳/ })
    expect(def.getAttribute('aria-checked')).toBe('true')
    await fireEvent.click(view.getByRole('radio', { name: /所有文档改动一律待采纳/ }))
    expect(view.emitted('choose')).toEqual([['always_suggest']])
    await fireEvent.click(view.getByRole('radio', { name: /芝士 可直接修改文档/ }))
    expect(view.emitted('choose')).toEqual([['always_suggest'], ['always_direct']])
  })

  it('disables options and shows a hint when readonly', async () => {
    const view = mount({ state: policy({ mode: 'always_direct' }), readonly: true })
    const radios = (await view.findAllByRole('radio')) as HTMLButtonElement[]
    expect(radios.every((r) => r.disabled)).toBe(true)
    expect(view.getByText(/修改项目设置/)).toBeTruthy()
  })

  it('disables options while saving', async () => {
    const view = mount({ state: policy(), busy: true })
    const radios = (await view.findAllByRole('radio')) as HTMLButtonElement[]
    expect(radios.every((r) => r.disabled)).toBe(true)
  })

  it('renders errors when loading or saving fails', () => {
    const view = mount({ state: null, error: '加载失败' })
    expect(view.getByText('加载失败')).toBeTruthy()
  })
})
