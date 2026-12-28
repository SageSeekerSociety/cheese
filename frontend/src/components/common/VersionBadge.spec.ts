// 内测版本徽标只画壳递进来的那个构建：没开徽标（或没取到）就什么都不画，开了就画短 sha。
import { cleanup, fireEvent, render, waitFor } from '@testing-library/vue'
import { afterEach, describe, expect, it, vi } from 'vitest'

const failures = vi.hoisted(() => [] as string[])
vi.mock('@/lib/toast', () => ({ toast: Object.assign(() => {}, { error: (text: string) => failures.push(text) }) }))

import VersionBadge from './VersionBadge.vue'

import { t } from '@/i18n'

afterEach(cleanup)

describe('VersionBadge', () => {
  it('draws nothing without a build, or when the box did not opt in', () => {
    expect(render(VersionBadge, { props: { version: null } }).container.querySelector('.version-badge')).toBeNull()
    cleanup()
    const off = render(VersionBadge, { props: { version: { sha: 'abcdef0123', short: 'abcdef0', badge: false } } })
    expect(off.container.querySelector('.version-badge')).toBeNull()
  })

  it('draws the short sha when the box opted in', () => {
    const view = render(VersionBadge, { props: { version: { sha: 'abcdef0123', short: 'abcdef0', badge: true } } })
    expect(view.getByText('abcdef0')).toBeTruthy()
  })

  it('says so when the browser refuses the copy', async () => {
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText: () => Promise.reject(new Error('denied')) } })
    const view = render(VersionBadge, { props: { version: { sha: 'abcdef0123', short: 'abcdef0', badge: true } } })
    await fireEvent.click(view.getByRole('button'))
    await waitFor(() => expect(failures).toEqual([t('navigation.copy.failed')]))
    vi.unstubAllGlobals()
  })
})
