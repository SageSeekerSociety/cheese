/** 原始记录里的一句话照记录里的字显示：凭据清洗留下的 `***` 读得见，不被当成 Markdown 吃掉。 */
import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { render, waitFor } from '@testing-library/vue'
import { beforeAll, beforeEach, describe, expect, it } from 'vitest'

import SiteRecordRow from './SiteRecordRow.vue'

import i18n, { setLocale } from '@/i18n'
import { loadMarkdownReader } from '@/test/markdownReader'

const SCRUBBED = 'printf \'GITHUB_TOKEN=***\\npassword="***"\\n\''

function mount(raw: boolean, parts: Record<string, unknown>[]) {
  return render(SiteRecordRow, {
    props: {
      block: {
        id: 'r1',
        kind: 'event',
        author_type: 'user',
        author: 'someone',
        created_at: '2026-11-30T06:00:00Z',
        content: '',
        meta: { record: { type: 'user' }, harness: 'claude', parts },
      },
      raw,
      loadImage: async () => '',
    } as never,
    global: { plugins: [createVuetify({ components, directives }), i18n] },
  })
}

// Markdown 的读法按需加载，到之前 MarkdownView 先原样显示（`.md-plain-first`）：等它不在了再看，
// 否则就算被当成 Markdown 吃掉，也照样读得到 `***`。
async function settled(raw: boolean, parts: Record<string, unknown>[]) {
  const { container } = mount(raw, parts)
  await waitFor(() => expect(container.querySelector('.md-plain-first')).toBeNull())
  return container
}

beforeAll(loadMarkdownReader)
beforeEach(() => setLocale('zh-CN'))

describe('原始记录里的一句话', () => {
  it('凭据清洗留下的 *** 照原样读得见', async () => {
    const container = await settled(true, [{ kind: 'text', text: SCRUBBED }])
    expect(container.textContent).toContain(SCRUBBED)
  })

  it('长到要展开的一段也照原样', async () => {
    const text = [SCRUBBED, ...Array.from({ length: 20 }, (_, i) => `line ${i} **x**`)].join('\n')
    const container = await settled(true, [{ kind: 'text', text }])
    expect(container.textContent).toContain('line 19 **x**')
  })

  it('思考也照原样', async () => {
    const container = await settled(true, [{ kind: 'thinking', text: 'token=*** and **bold**' }])
    expect(container.textContent).toContain('token=*** and **bold**')
  })

  it('概览里照旧按 Markdown 排', async () => {
    const { container } = mount(false, [{ kind: 'text', text: 'a **bold** word' }])
    await waitFor(() => expect(container.querySelector('strong')?.textContent).toBe('bold'))
  })
})
