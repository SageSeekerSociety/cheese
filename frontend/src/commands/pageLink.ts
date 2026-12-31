import type { RouteLocationRaw, Router } from 'vue-router'

import { shortRoute } from '@/lib/addresses'

/** 一个站内地址的完整链接：贴到别处、别人点开能到同一个地方。 */
export function linkOf(router: Router, to: RouteLocationRaw): string {
  return new URL(router.resolve(shortRoute(to)).href, window.location.origin).href
}
