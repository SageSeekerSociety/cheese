// 「移动或重命名」：改完名字按回车就提交，和「新建文件夹」一样，而且只提交一次。
import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { cleanup, fireEvent, render, screen } from '@testing-library/vue'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import LibraryNameDialog from './LibraryNameDialog.vue'

import { setLocale, t } from '@/i18n'

beforeEach(() => {
  setLocale('zh-CN')
  vi.stubGlobal('visualViewport', new EventTarget())
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('Enter in the name field submits the new place and name once', async () => {
  const view = render(LibraryNameDialog, {
    props: {
      modelValue: true,
      title: '移动或重命名',
      primaryLabel: '保存',
      name: '报价.xlsx',
      folder: '合同',
      folders: ['合同', '资料'],
    },
    global: { plugins: [createVuetify({ components, directives })] },
  })
  const name = await screen.findByLabelText(t('work.library.nameField'))
  await fireEvent.update(name, '报价2.xlsx')
  await fireEvent.keyDown(name, { key: 'Enter' })
  expect(view.emitted('submit')).toEqual([['合同/报价2.xlsx']])
  // 还在保存：再按一次不会再交一份。
  await view.rerender({ loading: true })
  await fireEvent.keyDown(name, { key: 'Enter' })
  expect(view.emitted('submit')).toHaveLength(1)
})
