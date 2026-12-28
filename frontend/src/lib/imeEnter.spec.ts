// @vitest-environment jsdom
// happy-dom ignores stopPropagation in the capture phase; jsdom and browsers do not.
// 拼音打到一半按回车是确认候选字，不是提交表单；字打完再按才提交。
import { fireEvent, render, screen } from '@testing-library/vue'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { installImeEnterGuard } from './imeEnter'

let uninstall: () => void
beforeEach(() => {
  uninstall = installImeEnterGuard()
})
afterEach(() => uninstall())

for (const when of ['keydown', 'keyup'] as const) {
  it(`confirming a candidate does not submit a field that submits on ${when}`, async () => {
    const submit = vi.fn()
    render({ template: `<input aria-label="名称" @${when}.enter="submit" />`, methods: { submit } })
    const field = screen.getByLabelText('名称')

    await fireEvent.keyDown(field, { key: 'Enter', isComposing: true })
    await fireEvent.keyUp(field, { key: 'Enter' })
    // Safari ends the composition first and marks the key with 229 instead.
    await fireEvent.keyDown(field, { key: 'Enter', keyCode: 229 })
    await fireEvent.keyUp(field, { key: 'Enter' })
    expect(submit).not.toHaveBeenCalled()

    await fireEvent.keyDown(field, { key: 'Enter' })
    await fireEvent.keyUp(field, { key: 'Enter' })
    expect(submit).toHaveBeenCalledTimes(1)
  })
}
