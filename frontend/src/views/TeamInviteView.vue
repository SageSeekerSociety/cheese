<script setup lang="ts">
// 小队链接的落地页：看到小队，然后加入（小队开着审批时是申请）。没登录的人到不了这里：
// 路由上的 `spaceSignInGuard` 先把他送去登录，登录完回到这条地址。
import type { Team } from '@/types'

import { ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import TeamInviteViewView from './TeamInviteViewView.vue'

import { ApiError } from '@/api'
import { TeamsApi } from '@/api/teams'
import { t } from '@/i18n'

const props = defineProps<{ token: string }>()

const router = useRouter()
const team = ref<Team | null>(null)
const busy = ref(false)
const error = ref('')
const invalid = ref(false)
let loadSequence = 0

async function load() {
  const sequence = ++loadSequence
  team.value = null
  error.value = ''
  invalid.value = false
  busy.value = true
  try {
    const { team: result } = await TeamsApi.detailByJoinLink(String(props.token))
    if (sequence === loadSequence) team.value = result
  } catch (e) {
    if (sequence !== loadSequence) return
    invalid.value = e instanceof ApiError && e.status === 404
    error.value = invalid.value ? t('work.teamProfile.invalid') : t('work.teamProfile.failed')
  } finally {
    if (sequence === loadSequence) busy.value = false
  }
}

async function join(message: string) {
  const { team: result } = await TeamsApi.joinByJoinLink(String(props.token), { message: message || undefined })
  team.value = result
  // 成了成员就直接进去；待批准的留在这里，画面说清在等谁。
  if (result.joinStatus === 'member')
    await router.push({ name: 'TeamsDetailDefault', params: { handle: result.handle } })
}

watch(() => props.token, load, { immediate: true })
</script>

<template>
  <TeamInviteViewView :team="team" :join="join" :error="error" :busy="busy" :invalid="invalid" @load="load" />
</template>
