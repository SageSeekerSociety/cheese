import { afterEach, expect, it, vi } from 'vitest'

import { animateWithTokens } from './tokenAnimation'

afterEach(() => document.documentElement.removeAttribute('style'))

// 打包会把 220ms 压成 .22s：两种写法演出来必须一样长。
it.each(['220ms', '.22s', '0.22s'])('时长写成 %s 时演 220 毫秒', (written) => {
  document.documentElement.style.setProperty('--dur-base', written)
  const el = document.createElement('div')
  const animate = vi.fn((_frames: Keyframe[], options: KeyframeAnimationOptions) => ({ effect: options }))
  Object.assign(el, { animate })

  const run = animateWithTokens(el, [{ opacity: 0 }, { opacity: 1 }], '--dur-base', '--ease-out')

  expect((run as unknown as { effect: KeyframeAnimationOptions }).effect.duration).toBe(220)
})
