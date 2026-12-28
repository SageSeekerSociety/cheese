// 停止分享：发出去的链接收不回来，没确认就不停。
import { beforeEach, expect, it, vi } from 'vitest'

const unshareDocument = vi.hoisted(() => vi.fn())
vi.mock('../api/documentShares', () => ({
  getDocumentShare: vi.fn(async () => ({ may_share: true, link: { token: 'tok' } })),
  shareDocument: vi.fn(),
  shareUrl: (token: string) => `https://example.test/s/${token}`,
  unshareDocument,
}))
vi.mock('../api/projectDocuments', () => ({ getDocumentAbout: vi.fn(async () => ({ title: '周报' })) }))
const confirmed = vi.hoisted(() => ({ answer: false }))
vi.mock('@/plugins/dialog', () => ({
  useDialog: () => ({ confirm: () => ({ wait: async () => confirmed.answer }) }),
}))

import { useDocumentShare } from './useDocumentShare'

beforeEach(() => unshareDocument.mockReset().mockResolvedValue({ link: null }))

it('keeps the link until stopping is confirmed', async () => {
  const sharer = useDocumentShare()
  await sharer.open('d1')
  confirmed.answer = false
  await sharer.unshare()
  expect(unshareDocument).not.toHaveBeenCalled()
  expect(sharer.url.value).toContain('tok')

  confirmed.answer = true
  await sharer.unshare()
  expect(sharer.url.value).toBeNull()
})
