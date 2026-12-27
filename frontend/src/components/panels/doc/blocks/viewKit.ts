// Small helpers the block views share.
import type { NodeViewRendererProps } from '@tiptap/core'

import { animateWithTokens, slideFrom } from '@/components/motion/tokenAnimation'

export function posOf(getPos: NodeViewRendererProps['getPos']): number | null {
  const pos = typeof getPos === 'function' ? getPos() : undefined
  return typeof pos === 'number' ? pos : null
}

/** A design token's current value, for what draws its own colours (a chart, a diagram). */
export function token(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim()
}

/** Call `redraw` whenever the page switches between the light and the dark theme. */
export function onThemeChange(redraw: () => void): () => void {
  const observer = new MutationObserver(redraw)
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
  return () => observer.disconnect()
}

// ---- Motion for a person's own edit inside a block (design-system §9.2).
// Played from the action that made the change, never from the view being
// built: a view is rebuilt whenever the document is loaded or synced, and an
// item that fades in every time it is rebuilt is decoration.

/** A new item settles into place. */
export function arrive(el: Element | null): void {
  if (!(el instanceof HTMLElement)) return
  animateWithTokens(
    el,
    [
      { opacity: 0, transform: 'translateY(-4px)' },
      { opacity: 1, transform: 'none' },
    ],
    '--dur-base',
    '--ease-out'
  )
}

/** An item leaves before it is taken out; resolves when it is gone. */
export function depart(el: Element | null): Promise<void> {
  const leaving =
    el instanceof HTMLElement
      ? animateWithTokens(el, [{ opacity: 1 }, { opacity: 0 }], '--dur-quick', '--ease-in', 'forwards')
      : null
  if (!leaving) return Promise.resolve()
  return leaving.finished.then(
    () => undefined,
    () => undefined
  )
}

export { slideFrom }
