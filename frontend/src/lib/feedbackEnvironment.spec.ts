import { afterEach, describe, expect, it, vi } from 'vitest'

import { feedbackEnvironment, noteFeedbackOrigin } from './feedbackEnvironment'

function browsing(userAgent: string) {
  vi.stubGlobal('navigator', { ...navigator, userAgent })
}

afterEach(() => vi.unstubAllGlobals())

describe('人提的反馈带上的环境', () => {
  it('写的是真在用的浏览器和系统', () => {
    browsing(
      'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36 Edg/141.0.0.0'
    )
    expect(feedbackEnvironment('3f2a91c')).toContain('Edge 141, Windows')

    browsing(
      'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Safari/605.1.15'
    )
    expect(feedbackEnvironment('3f2a91c')).toContain('Safari 18, macOS')
  })

  it('页面是来提反馈之前在用的那一页，反馈自己的几页不算', () => {
    noteFeedbackOrigin('workspace-project')
    noteFeedbackOrigin('FeedbackCenter')
    noteFeedbackOrigin('FeedbackDetail')
    const environment = feedbackEnvironment(null)
    expect(environment).toContain('workspace-project')
    expect(environment).not.toContain('Feedback')
  })
})
