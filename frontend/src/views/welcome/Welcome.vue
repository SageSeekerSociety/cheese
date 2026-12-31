<script setup lang="ts">
// 新手引导：一个项目都没有、也没走过引导的人登录后落在这里（router/home.ts
// `landingForMember`），帮助菜单「新手引导」带 `?again=1` 再走一遍。
//
// 画面在 WelcomeView.vue。这一页接住它交出来的回答（`POST /users/me/onboarding`）：
// 人成为「新手题」空间的成员，然后进那个空间自己挑一道题；在题目页领了，项目建好、
// 「综合」的输入框里写好第一句，新手引导的浮窗接着带（composables/useProjectTour.ts）。
// 跳过引导的人进一个以名字命名的项目，空间照样在侧栏里。
import type { WelcomeFinish } from './WelcomeView.vue'

import { ref } from 'vue'
import { useRouter } from 'vue-router'

import WelcomeView from './WelcomeView.vue'

import { finishOnboarding } from '@/api'
import { changesSpaces } from '@/api/spacesChanged'
import { t } from '@/i18n'
import { storageSetJson } from '@/lib/browserStorage'
import { refreshProjects } from '@/query/projects'
import AccountService from '@/services/account'
import errorHandler from '@/services/ErrorHandler'

defineProps<{ again?: boolean }>()
const router = useRouter()
const me = AccountService.user
const busy = ref(false)
const failure = ref('')

async function finish({ answers, skipAll, starter }: WelcomeFinish) {
  busy.value = true
  failure.value = ''
  let done: Awaited<ReturnType<typeof finishOnboarding>>
  try {
    done = await changesSpaces(finishOnboarding(answers))
  } catch (e) {
    // 服务端说了为什么就说那一句；断网、未知错误没有原因可说，只说没成。
    const reason = await errorHandler.explain(e as Error, '')
    if (skipAll) failure.value = reason ? t('welcome.failed', { reason }) : t('welcome.failedRetry')
    else failure.value = reason ? t('welcome.enterFailed', { reason }) : t('welcome.enterFailedRetry')
    busy.value = false
    return
  }
  // 已经成了：之后哪一步没成，都不再说「失败」。
  try {
    rememberOnAccount(answers, skipAll)
    if (done.project_id) {
      // 跳过了引导：进那个以名字命名的项目。
      await refreshProjects()
      await router.replace(
        done.root_topic_id
          ? { name: 'workspace-topic', params: { projectId: done.project_id, topicId: done.root_topic_id } }
          : { name: 'workspace-project', params: { projectId: done.project_id } }
      )
    } else {
      // 点了哪道就打开哪道，没点就去空间里自己挑：在题目页领了，项目才建出来。
      const spaceId = String(done.space_id)
      await router.replace(
        starter
          ? { name: 'TasksDetail', params: { spaceId, taskId: String(done.starters[starter]) } }
          : { name: 'SpacesDetail', params: { spaceId } }
      )
    }
  } finally {
    busy.value = false
  }
}

// 从帮助菜单再看一遍的那次，随时能走：回到来时的页面（多半是项目里）。没有上一页
// （直接打开这个地址、或者刚从别的站跳过来）就回首页，由它带回上次待的地方。
function leave() {
  if (router.options.history.state?.back) router.back()
  else void router.replace({ name: 'HomeDefault' })
}

// 账号上记下这次的回答：登录态里那份用户记录也要跟着变，否则同一个标签页回到首页
// 时还以为没走过引导。
function rememberOnAccount(answers: WelcomeFinish['answers'], skipAll: boolean) {
  const user = AccountService.user
  if (!user) return
  AccountService.user = {
    ...user,
    onboarded_at: user.onboarded_at ?? new Date().toISOString(),
    ...(skipAll ? {} : { work_role: answers.work_role ?? null, organization: answers.organization?.trim() || null }),
  }
  storageSetJson('user', AccountService.user)
}
</script>

<template>
  <WelcomeView :again="again" :me="me" :busy="busy" :failure="failure" @finish="finish" @exit="leave" />
</template>
