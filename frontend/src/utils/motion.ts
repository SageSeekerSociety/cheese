/**
 * 滚动的行为：系统开了「减弱动效」时用 'auto'（直接到位），否则用 'smooth'。
 *
 * `scrollIntoView({ behavior: 'smooth' })` 和 `scrollTo({ behavior: 'smooth' })` 是
 * 脚本发起的滚动，CSS 那条把时长压到接近 0 的全局兜底够不着它们——浏览器会照旧演
 * 一段平滑滚动。所以每处用到的都在这里问一次，跟着系统的偏好走。
 *
 * 没有 `window.matchMedia`（SSR、老环境、测试里没 stub）时按 'auto' 算：不动比动
 * 错更安全。
 */
export function scrollBehavior(): ScrollBehavior {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return 'auto'
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'
}

/** 系统开了「减弱动效」。脚本自己画的动画（图表）要问它：CSS 的全局兜底管不到。 */
export function reducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches
}

/**
 * 一条时长 token 是多少毫秒；读不出来是 null。
 *
 * 单位要认：源码写 `220ms`，打包后的样式里是 `.22s`。只取数字的话线上得到 0.22，脚本演的
 * 动画等于没演，而开发时一切正常。
 */
export function tokenMs(name: string): number | null {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  const amount = Number.parseFloat(value)
  if (!Number.isFinite(amount)) return null
  return /[\d.]s$/i.test(value) ? amount * 1000 : amount
}

interface Place {
  left: number
  top: number
  width: number
  height: number
}

// 这一批离场开始前，容器里每一项各在哪。一次走掉几项时，第一项脱出排版后其余的就已经挪了，
// 所以在第一项脱出之前一次量完，这一批改完就丢。
const places = new WeakMap<Element, Map<Element, Place>>()

function placesIn(list: Element): Map<Element, Place> {
  const known = places.get(list)
  if (known) return known
  const measured = new Map<Element, Place>()
  for (const item of list.children) {
    if (!(item instanceof HTMLElement)) continue
    const { marginLeft, marginTop } = getComputedStyle(item)
    measured.set(item, {
      left: item.offsetLeft - (Number.parseFloat(marginLeft) || 0),
      top: item.offsetTop - (Number.parseFloat(marginTop) || 0),
      width: item.offsetWidth,
      height: item.offsetHeight,
    })
  }
  places.set(list, measured)
  queueMicrotask(() => places.delete(list))
  return measured
}

/**
 * `<TransitionGroup name="m-list" @before-leave="pinLeaving">`：走掉的那一项离开时脱出排版
 * （absolute），后面的才能在同一刻滑过来补位。脱出之前先把它钉在原来的位置和宽度上，
 * 不然它会跳到容器的最前面、缩成内容的宽度再淡出。
 */
export function pinLeaving(el: Element): void {
  const place = el.parentElement ? placesIn(el.parentElement).get(el) : undefined
  if (!place || !(el instanceof HTMLElement)) return
  // 写在元素上而不只靠 .m-list-leave-active：列表项自己常带 position: relative（v-list-item）。
  Object.assign(el.style, {
    position: 'absolute',
    boxSizing: 'border-box',
    left: `${place.left}px`,
    top: `${place.top}px`,
    width: `${place.width}px`,
    height: `${place.height}px`,
  })
}
