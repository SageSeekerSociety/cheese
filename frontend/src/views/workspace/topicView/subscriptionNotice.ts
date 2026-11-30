// 私密频道顶上那一条：这个频道里有队友用某位成员电脑上的 Claude 订阅运行，频道里说的话
// 会随它的会话保存在那台电脑上（产品负责人 2026-11-30）。公开频道人人能读，不说这一句。
//
// 哪台电脑、归谁，是房间名册那一行带来的（后端 `topic_member_rows` 的
// `subscription_computer`）：有主人写主人，项目团队里没人认领的机器写机器名，团队以外
// 又没有主人的电脑不点名（别处也不对团队成员显示它的名字），只说是一位成员的电脑。
//
// 关掉是这个人在这个浏览器上对这个房间的事，记下的是关掉时那几位队友各自在哪台电脑上：
// 又进来一位这样的队友，或者一位队友换到了别人的电脑，这一条为它重新出现。记在浏览器里（`lib/browserStorage`）就够了——它是个
// 提醒，记丢了只是再看见一次。
import type { ComputedRef } from 'vue'
import type { Topic, TopicMemberRow } from '@/cx_types'

import { computed, ref, watch } from 'vue'

import { t } from '@/i18n'
import { memberName } from '@/lib/agentNames'
import { storageGetStrings, storageSetJson } from '@/lib/browserStorage'

const KEY_PREFIX = 'cheesex.subscriptionNotice.'

export interface SubscriptionNote {
  /** 那位队友的席位 handle。 */
  handle: string
  /** 关掉时记下的：哪位队友、在谁的哪台电脑上。 */
  key: string
  text: string
}

export function useSubscriptionNotice(opts: { room: () => Topic | null; roomAgents: ComputedRef<TopicMemberRow[]> }) {
  const dismissed = ref<string[]>([])
  watch(
    () => opts.room()?.id,
    (id) => {
      dismissed.value = id ? storageGetStrings(KEY_PREFIX + id) : []
    },
    { immediate: true }
  )

  const notes = computed<SubscriptionNote[]>(() => {
    if (!opts.room()?.members_only) return []
    return opts.roomAgents.value.flatMap((row) => {
      const computer = row.subscription_computer
      if (!computer) return []
      const key = `${row.member_handle}\n${computer.owner_name ?? ''}\n${computer.machine_name ?? ''}`
      if (dismissed.value.includes(key)) return []
      const agent = memberName(row) || row.member_handle
      const text = computer.owner_name
        ? t('work.channel.subscriptionNotice.owner', { agent, owner: computer.owner_name })
        : computer.machine_name
          ? t('work.channel.subscriptionNotice.machine', { agent, machine: computer.machine_name })
          : t('work.channel.subscriptionNotice.member', { agent })
      return [{ handle: row.member_handle, key, text }]
    })
  })

  function dismiss() {
    const id = opts.room()?.id
    if (!id) return
    dismissed.value = [...new Set([...dismissed.value, ...notes.value.map((n) => n.key)])]
    storageSetJson(KEY_PREFIX + id, dismissed.value)
  }

  return { notes, dismiss }
}
