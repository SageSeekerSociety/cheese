// 一台机主接入的电脑能不能给会话沙箱，是它连上时自己答的（后端 `device.sandbox`）。
import type { MyDevice } from '@/cx_types'
import type { NoticeMessage } from '@/lib/noticeText'

/** What the machine last said; shown to those who manage it. `reason` is the sentence it said, in the `apiError`
 *  catalog; `command` the one command that fixes it on the machine, or null where none does. */
export interface DeviceSandbox {
  isolates: boolean
  reason: NoticeMessage | null
  command: string | null
  checked_at: string
}

/** 设备列表里这台电脑说过的话；null 是还没被问过，或看的人不管这台设备。 */
export function sandboxOf(device: MyDevice): DeviceSandbox | null {
  return device.sandbox ?? null
}
