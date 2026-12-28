// 写到一半的字：换一处再回来还在、各处互不相混，换人登录后谁也看不到上一个人的。
import { ref } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { useKeptDraft } from '@/composables/useKeptDraft'

const DAY = 24 * 60 * 60 * 1000

describe('drafts kept while writing', () => {
  beforeEach(async () => {
    vi.resetModules()
    localStorage.clear()
  })

  it('gives each place its own words back', () => {
    const task = ref('a')
    const note = useKeptDraft(() => `note:${task.value}`)
    note.value = '数据口径不对'
    task.value = 'b'
    expect(note.value).toBe('')
    note.value = '另一件'
    task.value = 'a'
    expect(note.value).toBe('数据口径不对')
  })

  it('is still there after the page is loaded again, and gone once sent', async () => {
    const before = await import('./keptDrafts')
    before.writeDraft('x', '写到一半')
    vi.resetModules()
    const after = await import('./keptDrafts')
    expect(after.readDraft('x')).toBe('写到一半')
    after.writeDraft('x', '')
    vi.resetModules()
    expect((await import('./keptDrafts')).readDraft('x')).toBe('')
  })

  it('does not bring back words older than a week, nor anyone else’s', async () => {
    const m = await import('./keptDrafts')
    m.writeDraft('old', '上个月的', Date.now() - 8 * DAY)
    m.writeDraft('mine', '我的')
    m.clearKeptDrafts()
    expect(m.readDraft('mine')).toBe('')
    m.writeDraft('old', '上个月的', Date.now() - 8 * DAY)
    vi.resetModules()
    expect((await import('./keptDrafts')).readDraft('old')).toBe('')
  })
})
