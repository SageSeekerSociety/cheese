/** 概览照旧按 Markdown 排一条记录，凭据清洗留下的 `***` 照样读得见。 */
import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { render, waitFor } from '@testing-library/vue'
import { beforeAll, beforeEach, describe, expect, it } from 'vitest'

import SiteRecordRow from './SiteRecordRow.vue'

import i18n, { setLocale } from '@/i18n'
import { loadMarkdownReader } from '@/test/markdownReader'

function mount(text: string) {
  return render(SiteRecordRow, {
    props: {
      block: {
        id: 'o1',
        kind: 'event',
        author_type: 'user',
        author: 'someone',
        created_at: '2026-12-01T06:00:00Z',
        content: '',
        meta: { record: { type: 'user' }, harness: 'claude', parts: [{ kind: 'text', text }] },
      },
      raw: false,
      loadImage: async () => '',
    } as never,
    global: { plugins: [createVuetify({ components, directives }), i18n] },
  })
}

// Markdown 的读法到之前 MarkdownView 先原样显示（`.md-plain-first`）：等它排完再看。
async function drawn(text: string) {
  const { container } = mount(text)
  await waitFor(() => expect(container.querySelector('.md-plain-first')).toBeNull())
  return container
}

beforeAll(loadMarkdownReader)
beforeEach(() => setLocale('zh-CN'))

describe('概览里的一条记录', () => {
  it('凭据清洗留下的 *** 读得见，不被排成粗斜体', async () => {
    const container = await drawn('printf \'GITHUB_TOKEN=***\\npassword="***"\\n\'')
    expect(container.textContent).toContain('GITHUB_TOKEN=***')
    expect(container.textContent).toContain('password="***"')
    expect(container.querySelector('em')).toBeNull()
  })

  it('代码里的 *** 照原样，不多出反斜杠', async () => {
    const container = await drawn(
      '运行 `TOKEN=***` 和 ``KEY=***`` 之后：\n\n```\npassword=***\n```\n\n~~~\nsecret=***\n~~~'
    )
    expect(container.textContent).toContain('TOKEN=***')
    expect(container.textContent).toContain('KEY=***')
    expect(container.textContent).toContain('password=***')
    expect(container.textContent).toContain('secret=***')
    expect(container.textContent).not.toContain('\\*')
  })

  it('别的 Markdown 照旧排版', async () => {
    const container = await drawn('a **bold** word')
    expect(container.querySelector('strong')?.textContent).toBe('bold')
  })
})
