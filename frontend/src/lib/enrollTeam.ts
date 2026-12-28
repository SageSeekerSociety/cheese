// 在哪个团队的设备页上打开过「接入设备」。命令拿去别的终端跑完，批准页只收到一个码，
// 不知道是哪个团队；同一个浏览器里刚打开过的那个就是人要接的，过了一小时不算。
import { storageGetJson, storageSetJson } from '@/lib/browserStorage'

const KEY = 'cheese:enroll-team'
const FRESH_MS = 60 * 60 * 1000

export function rememberEnrollTeam(teamId: number): void {
  storageSetJson(KEY, { teamId, at: Date.now() })
}

export function recentEnrollTeam(): number | null {
  const kept = storageGetJson(KEY) as { teamId?: unknown; at?: unknown } | null
  if (typeof kept?.teamId !== 'number' || typeof kept.at !== 'number') return null
  return Date.now() - kept.at < FRESH_MS ? kept.teamId : null
}
