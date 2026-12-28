/** 预览顶栏上的「发布网站」：点了去项目总览的「网站」那一块。那一块只在发布过、或者现在有
 *  东西可发布时才在，所以这颗按钮也一样；没有的话点过去什么都找不到。 */
import type { ProjectSiteInfo } from '../../cx_types'

import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { cleanup, render, screen, waitFor } from '@testing-library/vue'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { setLocale } from '@/i18n'

beforeEach(() => setLocale('zh-CN'))
afterEach(cleanup)

const getProjectSite = vi.fn()
vi.mock('../../api', () => ({
  getPreview: vi.fn(async () => null),
  getProjectSite: (...args: unknown[]) => getProjectSite(...args),
  PreviewRendererUnavailable: class extends Error {},
}))

import PanelPreviewHost from '@/components/work/PanelPreviewHost.vue'

function info(over: Partial<ProjectSiteInfo>): ProjectSiteInfo {
  return { can_publish: true, source_revision: 'a'.repeat(40), candidates: [], site: null, ...over }
}

async function mountWith(site: ProjectSiteInfo) {
  getProjectSite.mockReset().mockResolvedValue(site)
  render(PanelPreviewHost, {
    props: { topicId: 'topic-a', projectId: 'project-a', active: true },
    global: { plugins: [createVuetify({ components, directives })], stubs: { RouterLink: true } },
  })
  await waitFor(() => expect(getProjectSite).toHaveBeenCalled())
  await new Promise((r) => setTimeout(r, 0))
}

const CANDIDATE = { directory: 'site', entry_file: 'site/index.html' }

it('没有东西可发布时不给「发布网站」', async () => {
  await mountWith(info({}))
  expect(screen.queryByText('发布网站')).toBeNull()
})

it('有东西可发布、我也能发布时给', async () => {
  await mountWith(info({ candidates: [CANDIDATE] }))
  expect(await screen.findByText('发布网站')).toBeTruthy()
})

it('有东西可发布但我发布不了、也没发布过时不给', async () => {
  await mountWith(info({ candidates: [CANDIDATE], can_publish: false }))
  expect(screen.queryByText('发布网站')).toBeNull()
})
