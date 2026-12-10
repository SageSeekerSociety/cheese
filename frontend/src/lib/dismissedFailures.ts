// 第一版只记在本机：顶部红色行上点过 × 的失败，按 handle 存在这台浏览器的 localStorage 里。
// 现在改存服务器（`api/failureDismissals.ts`），这里只剩把本机旧记录搬上去的那一步：
// 页面上出现一条本机记着关过的失败时，替这个人在服务器上关一次，再从本机删掉这一条；
// 删空了整个键也删掉。没再出现的那些（队友早已再开口、红行已经自己没了）留着也不会再用到。

import { storageGetStrings, storageRemove, storageSetJson } from '@/lib/browserStorage'

const PREFIX = 'cheesex.dismissedFailures.v1:'

function key(handle: string): string | null {
  const normalized = handle.trim()
  return normalized ? `${PREFIX}${encodeURIComponent(normalized)}` : null
}

/** 这个人在这台浏览器上（第一版里）关过、还没搬到服务器的失败记录 id。 */
export function legacyDismissedFailures(handle: string): string[] {
  const storageKey = key(handle)
  return storageKey ? storageGetStrings(storageKey) : []
}

/** 这几条已经在服务器上关好了：从本机删掉，删空就把整个键删掉。 */
export function forgetLegacyDismissed(handle: string, moved: readonly string[]): void {
  const storageKey = key(handle)
  if (!storageKey || !moved.length) return
  const gone = new Set(moved)
  const left = storageGetStrings(storageKey).filter((id) => !gone.has(id))
  if (left.length) storageSetJson(storageKey, left)
  else storageRemove(storageKey)
}
