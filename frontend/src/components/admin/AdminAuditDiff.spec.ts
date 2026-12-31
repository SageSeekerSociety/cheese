/**
 * AdminAuditDiff（最近操作 →「查看改动」）。
 *
 * 一条审计行的 `before` 是写前那条模型的整份快照，`after` 是这次写提交的那几个字段
 * （改名字只带名字、停用只带 `blocked`）。所以「改动」只能是 `after` 里那几个字段
 * 和写前的对比：写前快照里有、这次没提交的字段是**没动**，不是被删成了「—」。
 */
import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { render, screen } from '@testing-library/vue'
import { describe, expect, it, vi } from 'vitest'

// 键名透传：断言直接写键名，不跟着中文文案改。
vi.mock('vue-i18n', async (importOriginal) => {
  const actual = await importOriginal<typeof import('vue-i18n')>()
  return { ...actual, useI18n: () => ({ t: (key: string) => key }) }
})

import AdminAuditDiff from './AdminAuditDiff.vue'

const BEFORE = {
  name: 'claude-opus-5-5',
  label: 'claude-opus-5-5',
  blocked: true,
  selectable: false,
  upstream_model: 'anthropic/claude-opus-5-5',
  prices: { input: 4e-6, output: 2e-5 },
  capabilities: { reasoning: true, vision: true },
}

function mount(before: Record<string, unknown> | null, after: Record<string, unknown> | null) {
  return render(AdminAuditDiff, {
    props: { before, after },
    global: { plugins: [createVuetify({ components, directives })] },
  })
}

function listed(): string[] {
  return screen.queryAllByRole('listitem').map((row) => row.textContent ?? '')
}

describe('AdminAuditDiff', () => {
  it('an edit lists only the fields it changed, not every field it left alone', () => {
    mount(BEFORE, {
      label: 'claude-opus-5-5 ~',
      capabilities: { reasoning: true, vision: true },
      selectable: false,
    })
    const rows = listed()
    expect(rows).toHaveLength(1)
    expect(rows[0]).toContain('models.audit.diff.field.label')
    expect(rows[0]).toContain('claude-opus-5-5 ~')
  })

  it('an edit that changed nothing says so', () => {
    mount(BEFORE, { selectable: false })
    expect(listed()).toEqual([])
    expect(screen.getByText('models.audit.diff.empty')).toBeTruthy()
  })

  it('a deleted model shows every field it had going away', () => {
    mount(BEFORE, null)
    expect(listed()).toHaveLength(Object.keys(BEFORE).length)
  })

  it('a new model shows every field it was given', () => {
    mount(null, { name: 'm', label: 'M' })
    expect(listed()).toHaveLength(2)
  })
})
