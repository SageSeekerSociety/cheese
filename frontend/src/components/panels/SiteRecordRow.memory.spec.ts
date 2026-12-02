/** 芝士改了一条记忆：现场那一行说改了哪一条，改动收在「改动」下面，展开才看。 */
import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { render } from '@testing-library/vue'
import { beforeEach, describe, expect, it } from 'vitest'

import SiteRecordRow from './SiteRecordRow.vue'

import i18n, { setLocale } from '@/i18n'

const DIFF = [
  '--- release-freeze',
  '+++ release-freeze',
  '@@ -1,2 +1,2 @@',
  '-description: 12-05 起冻结',
  '+description: 2026-12-05 起移动端发版冻结',
  ' type: project',
].join('\n')

function mount(meta: Record<string, unknown>) {
  return render(SiteRecordRow, {
    props: {
      block: {
        id: 'r1',
        kind: 'event',
        author_type: 'platform',
        author: 'system',
        created_at: '2026-12-01T06:00:00Z',
        content: '项目共享记忆改了一条：release-freeze',
        run_record: true,
        meta: {
          severity: 'info',
          who: 'platform',
          detail_label: '改动',
          i18n: {
            content: {
              key: 'memoryNoteUpdated',
              params: { where: { key: 'memoryScopeTeam', params: {} }, name: 'release-freeze' },
            },
            detail_label: { key: 'labelChanges', params: {} },
          },
          ...meta,
        },
      },
      raw: false,
      loadImage: async () => '',
    } as never,
    global: { plugins: [createVuetify({ components, directives }), i18n] },
  })
}

beforeEach(() => setLocale('zh-CN'))

describe('a memory change in the site', () => {
  it('names the memory and folds the change under 改动', async () => {
    const view = mount({ event_type: 'memory_changed', detail: DIFF })

    expect(view.getByText('项目共享记忆改了一条：release-freeze')).toBeTruthy()
    const details = view.container.querySelector('details') as HTMLDetailsElement
    expect(details.hasAttribute('open')).toBe(false)
    expect(details.querySelector('summary')?.textContent?.trim()).toBe('改动')
    expect(details.textContent).toContain('2026-12-05 起移动端发版冻结')
    expect(details.textContent).toContain('12-05 起冻结')
  })

  it('reads in the reader’s language', async () => {
    setLocale('en')
    const view = mount({ event_type: 'memory_changed', detail: DIFF })

    expect(view.getByText('Shared project memory updated: release-freeze')).toBeTruthy()
    expect(view.getByText('Changes')).toBeTruthy()
  })

  it('a record with nothing to show has no expander', () => {
    const view = mount({ event_type: 'memory_changed' })

    expect(view.container.querySelector('details')).toBeNull()
  })
})
