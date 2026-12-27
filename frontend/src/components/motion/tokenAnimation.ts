import { onBeforeUnmount, onUnmounted } from 'vue'

import { reducedMotion, tokenMs } from '@/utils/motion'

/**
 * 用设计 token 的时长和曲线跑一段 `el.animate()`：给 `<Transition>` 演不出来的那几处
 * （元素没有进出、只是换了内容或高度）。跑完不留样式，中途被下一段盖过去也不用收拾。
 *
 * 系统开了「减弱动效」、或者环境没有这个接口（测试）时不跑，返回 null，调用方直接到位。
 */
export function animateWithTokens(
  el: HTMLElement | null | undefined,
  keyframes: Keyframe[],
  duration: '--dur-press' | '--dur-quick' | '--dur-base' | '--dur-slow',
  easing: '--ease-out' | '--ease-in' | '--ease-standard' | '--ease-move',
  fill: FillMode = 'none'
): Animation | null {
  if (!el || typeof el.animate !== 'function' || reducedMotion()) return null
  const css = getComputedStyle(document.documentElement)
  return el.animate(keyframes, {
    duration: tokenMs(duration) ?? 0,
    easing: css.getPropertyValue(easing).trim() || 'ease',
    fill,
  })
}

/** 换了位置的一块从原来那里（`from`）滑到现在的位置。 */
export function slideFrom(el: Element | null | undefined, from: DOMRect | undefined): void {
  if (!(el instanceof HTMLElement) || !from) return
  const to = el.getBoundingClientRect()
  const dx = from.left - to.left
  const dy = from.top - to.top
  if (!dx && !dy) return
  animateWithTokens(
    el,
    [{ transform: `translate(${dx}px, ${dy}px)` }, { transform: 'none' }],
    '--dur-base',
    '--ease-move'
  )
}

/**
 * 一块内容换了高度（展开全文、面板换一层）：从 `from` 接着长到或收到现在的高度，旁边的东西
 * 跟着让位。快慢和 `FoldTransition` 一样：长出来用 --dur-base，收回去快一档；比一屏半还高时
 * 直接到位，返回 null。
 */
export function animateHeight(el: HTMLElement | null | undefined, from: number): Animation | null {
  const to = el?.offsetHeight ?? 0
  if (!from || !to || from === to || Math.max(from, to) > window.innerHeight * 1.5) return null
  const frames = [from, to].map((height) => ({ height: `${height}px`, maxHeight: 'none', overflow: 'hidden' }))
  return to > from
    ? animateWithTokens(el, frames, '--dur-base', '--ease-out')
    : animateWithTokens(el, frames, '--dur-quick', '--ease-in')
}

/**
 * 浮在页面上的一层随自己的组件一起卸载时，`<Transition>` 等不到它离场。卸载之后把画面放回
 * 去淡出再摘掉：只是一张画，点不到、读不到，底下的页面这时已经可以用了。
 *
 * `scrollers` 是里面会滚的那几块：摘下来的元素会丢掉滚动位置，淡出那一下就跳回顶上了。
 */
export function useFadeOutOnUnmount(layer: () => HTMLElement | null | undefined, scrollers?: string): void {
  let el: HTMLElement | null = null
  let opacity = '1'
  let scrolled: [HTMLElement, number][] = []
  onBeforeUnmount(() => {
    el = layer() ?? null
    if (!el) return
    // 进场到一半就关：从此刻的明暗接着淡。
    opacity = getComputedStyle(el).opacity || '1'
    if (!scrollers) return
    scrolled = Array.from(el.querySelectorAll<HTMLElement>(scrollers), (part) => [part, part.scrollTop])
  })
  onUnmounted(() => {
    const gone = el
    if (!gone || gone.isConnected) return
    gone.setAttribute('inert', '')
    document.body.append(gone)
    for (const [part, top] of scrolled) part.scrollTop = top
    const fade = animateWithTokens(gone, [{ opacity }, { opacity: 0 }], '--dur-quick', '--ease-in', 'forwards')
    if (fade) fade.onfinish = fade.oncancel = () => gone.remove()
    else gone.remove()
  })
}
