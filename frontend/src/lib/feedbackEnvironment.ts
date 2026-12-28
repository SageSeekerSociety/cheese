// 人自己提的反馈带上的「环境」：平台版本、浏览器、系统、窗口多大、从哪一页过来。照实记下来，
// 不用人去填，管理员也不用回头问。
//
// 公开的反馈谁都能看到这一行，所以只有这几项：页面记的是路由的名字，不是地址，看不出是
// 哪个项目、哪个频道。
import { inDesktopApp } from '@/lib/desktopApp'
import { deviceOf, osOf } from '@/lib/deviceName'

let page: string | null = null

/** 从哪一页离开的。反馈自己的几页不算：要记的是来提反馈之前在用的那一页。 */
export function noteFeedbackOrigin(routeName: unknown): void {
  if (typeof routeName === 'string' && !routeName.startsWith('Feedback')) page = routeName
}

/** 认不出的浏览器只写系统。 */
function browserOn(userAgent: string): string | null {
  const device = deviceOf(userAgent)
  if (!device) return osOf(userAgent)
  // Edge 和 Opera 的 User-Agent 里也写着 Chrome，先认它们自己的。
  const major =
    /\b(?:Edg(?:e|A|iOS)?|OPR)\/(\d+)/.exec(userAgent) ??
    /\b(?:Firefox|FxiOS|Chrome|CriOS|Version)\/(\d+)/.exec(userAgent)
  return `${[device.browser, major?.[1]].filter(Boolean).join(' ')}, ${device.os}`
}

export function feedbackEnvironment(version: string | null): string {
  return [
    version,
    inDesktopApp() ? 'desktop app' : null,
    browserOn(navigator.userAgent),
    `${window.innerWidth}×${window.innerHeight}`,
    page,
  ]
    .filter(Boolean)
    .join(', ')
}
