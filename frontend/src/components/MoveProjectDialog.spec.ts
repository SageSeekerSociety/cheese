// 「移到团队」：只有一个团队能去时替人选好；有好几个时等人选。
import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { cleanup, fireEvent, render, screen } from '@testing-library/vue'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import MoveProjectDialog from './MoveProjectDialog.vue'

import i18n, { setLocale, t } from '@/i18n'

beforeEach(() => {
  setLocale('zh-CN')
  vi.stubGlobal('visualViewport', new EventTarget())
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

async function openWith(teams: { id: number; name: string }[]) {
  const props = { modelValue: false, teams: [], loading: true, moving: false, error: null }
  const view = render(MoveProjectDialog, {
    props,
    global: { plugins: [createVuetify({ components, directives }), i18n] },
  })
  await view.rerender({ modelValue: true })
  await view.rerender({ teams, loading: false })
  return view
}

const submit = () => screen.findByRole('button', { name: t('work.members.moveSubmit') })

it('the only team there is comes chosen', async () => {
  const view = await openWith([{ id: 3, name: '课程小队' }])
  await fireEvent.click(await submit())
  expect(view.emitted('move')).toEqual([[3]])
})

it('with several teams nothing is chosen for the person', async () => {
  const view = await openWith([
    { id: 3, name: '课程小队' },
    { id: 4, name: '实验室' },
  ])
  await fireEvent.click(await submit())
  expect(view.emitted('move')).toBeUndefined()
})
