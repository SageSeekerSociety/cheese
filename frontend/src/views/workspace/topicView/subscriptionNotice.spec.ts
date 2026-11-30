// 私密频道顶上那一条：频道里有队友用某位成员电脑上的 Claude 订阅运行，就说这个频道的对话
// 保存在谁的电脑上；公开频道不说。关掉之后不再出现，直到又来一位这样的队友。
import type { Topic, TopicMemberRow } from '@/cx_types'

import { computed, effectScope, nextTick, ref } from 'vue'
import { beforeEach, describe, expect, it } from 'vitest'

import { useSubscriptionNotice } from './subscriptionNotice'

import { setLocale, t } from '@/i18n'

beforeEach(() => {
  setLocale('zh-CN')
  localStorage.clear()
})

const kimi: TopicMemberRow = {
  topic_id: 'r1',
  member_handle: 'cheese-kimi',
  role: 'member',
  name: 'Kimi 写作',
  agent: true,
  subscription_computer: { owner_name: '张三' },
}
const codex: TopicMemberRow = {
  topic_id: 'r1',
  member_handle: 'cheese-codex',
  role: 'member',
  name: 'Codex 评审',
  agent: true,
  subscription_computer: { machine_name: '实验室工作站' },
}
const onKey: TopicMemberRow = { topic_id: 'r1', member_handle: 'cheese-key', role: 'member', name: '芝士', agent: true }

function mount(membersOnly: boolean, agents: TopicMemberRow[]) {
  const room = ref({ id: 'r1', members_only: membersOnly } as Topic)
  const roster = ref(agents)
  const scope = effectScope()
  const notice = scope.run(() =>
    useSubscriptionNotice({ room: () => room.value, roomAgents: computed(() => roster.value) })
  )!
  return { notice, roster, room }
}

describe('私密频道里对话保存在谁的电脑上', () => {
  it('私密频道说出电脑的主人；没人认领的团队机器说机器名；用平台密钥的队友不提', () => {
    const { notice } = mount(true, [kimi, codex, onKey])
    expect(notice.notes.value.map((n) => n.text)).toEqual([
      t('work.channel.subscriptionNotice.owner', { agent: 'Kimi 写作', owner: '张三' }),
      t('work.channel.subscriptionNotice.machine', { agent: 'Codex 评审', machine: '实验室工作站' }),
    ])
  })

  it('公开频道不说', () => {
    expect(mount(false, [kimi]).notice.notes.value).toEqual([])
  })

  it('关掉之后，回到这个房间也不再出现', async () => {
    mount(true, [kimi]).notice.dismiss()
    expect(mount(true, [kimi]).notice.notes.value).toEqual([])
  })

  it('又来一位这样的队友，为它重新出现', async () => {
    const { notice, roster } = mount(true, [kimi])
    notice.dismiss()
    roster.value = [kimi, codex]
    await nextTick()
    expect(notice.notes.value.map((n) => n.handle)).toEqual(['cheese-codex'])
  })

  it('团队以外又没有主人的电脑不点名，只说是一位成员的电脑', () => {
    const unnamed = { ...kimi, subscription_computer: {} }
    expect(mount(true, [unnamed]).notice.notes.value.map((n) => n.text)).toEqual([
      t('work.channel.subscriptionNotice.member', { agent: 'Kimi 写作' }),
    ])
  })

  it('关掉之后队友换到了别人的电脑，重新出现', async () => {
    const { notice, roster } = mount(true, [kimi])
    notice.dismiss()
    roster.value = [{ ...kimi, subscription_computer: { owner_name: '李四' } }]
    await nextTick()
    expect(notice.notes.value.map((n) => n.text)).toEqual([
      t('work.channel.subscriptionNotice.owner', { agent: 'Kimi 写作', owner: '李四' }),
    ])
  })
})
