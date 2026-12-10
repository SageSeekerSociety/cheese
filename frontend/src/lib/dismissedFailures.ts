// 顶部红色断开行上点过 × 的那几次失败：按「这个人 + 这一次失败（那条失败记录的 id）」记在这台浏览器里。
//
// 记的是某一次失败而不是某位队友：同一位之后再失败，是一条新的失败记录、新的 id，照常显示。
// 原来的消失条件（队友再开口、或者重新开工）不受影响，这只是在它之上多一层过滤。
//
// 只记在本机：换设备、换浏览器会再看到一次。为了「关掉一条报错」专门加一份后端状态不值得，
// 而且那条失败本来就会在队友下一次开口时自己没掉。
//
// 按 handle 分开存：同一台浏览器换个账号进来，看到的是那个人自己关过的。

import { storageGetStrings, storageSetJson } from '@/lib/browserStorage'

const PREFIX = 'cheesex.dismissedFailures.v1:'

/** 一个人最多记这么多条。失败记录 id 是 uuid，几百条也只有十几 KB；超了丢最早关的。 */
export const DISMISSED_LIMIT = 200

function key(handle: string): string | null {
  const normalized = handle.trim()
  return normalized ? `${PREFIX}${encodeURIComponent(normalized)}` : null
}

/** 这个人在这台浏览器上关过的失败记录 id，先关的在前。 */
export function loadDismissedFailures(handle: string): string[] {
  const storageKey = key(handle)
  return storageKey ? storageGetStrings(storageKey) : []
}

/** 记下关掉了这一次失败，返回记完之后的整份。存不进去（隐私模式、配额满）也照样返回，这一次会话算数。 */
export function dismissFailure(handle: string, failureId: string, current: readonly string[]): string[] {
  const next = [...current.filter((id) => id !== failureId), failureId].slice(-DISMISSED_LIMIT)
  const storageKey = key(handle)
  if (storageKey) storageSetJson(storageKey, next)
  return next
}
