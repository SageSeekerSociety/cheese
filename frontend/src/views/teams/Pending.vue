<template>
  <PendingView
    :my-requests="myRequests"
    :my-invitations="myInvitations"
    :project-invitations="projectInvitations"
    :loading-my-requests="loadingMyRequests"
    :loading-my-invitations="loadingMyInvitations"
    :loading-project-invitations="loadingProjectInvitations"
    :failed-my-requests="failedMyRequests"
    :failed-my-invitations="failedMyInvitations"
    :failed-project-invitations="failedProjectInvitations"
    :my-requests-error="myRequestsError"
    :my-invitations-error="myInvitationsError"
    :project-invitations-error="projectInvitationsError"
    :answering="answering"
    @retry-requests="fetchMyJoinRequests"
    @retry-invitations="fetchMyInvitations"
    @retry-project-invitations="fetchProjectInvitations"
    @cancel-request="cancelRequest"
    @accept-invitation="acceptInvitation"
    @decline-invitation="declineInvitation"
    @answer-project-invitation="answerProjectInvitation"
  />
</template>

<script setup lang="ts">
import type { ProjectInvitation } from '@/cx_types'
import type { TeamMembershipApplication } from '@/types'

import { onMounted, ref } from 'vue'

import PendingView from './PendingView.vue'

import { listMyInvitations, respondToInvitation } from '@/api'
import { TeamsApi } from '@/api/teams'
import { t } from '@/i18n'
import { toast } from '@/lib/toast'
import { useDialog } from '@/plugins/dialog'

// 申请和邀请的状态
const myRequests = ref<TeamMembershipApplication[]>([])
const myInvitations = ref<TeamMembershipApplication[]>([])
const loadingMyRequests = ref(false)
const loadingMyInvitations = ref(false)
// 读失败和「一条都没有」是两件事：失败留在各自那一段里，空状态才说「暂无」。
const failedMyRequests = ref(false)
const myRequestsError = ref<string | null>(null)
const failedMyInvitations = ref(false)
const myInvitationsError = ref<string | null>(null)

// 项目邀请（cheesex 那一半）。和上面的小队邀请是两回事，只是同一种「等你答复」。
const projectInvitations = ref<ProjectInvitation[]>([])
const loadingProjectInvitations = ref(false)
const failedProjectInvitations = ref(false)
const projectInvitationsError = ref<string | null>(null)
/** 正在答复的那一条：项目邀请是它的 id，团队邀请是 `invitation-<id>`，我的申请是 `request-<id>`。 */
const answering = ref<string | null>(null)

const dialog = useDialog()
/** 拒绝了要对方重新邀请，自己收不回来：先问一句，写清是哪一个。 */
const sureToDecline = (name: string) =>
  dialog
    .confirm(t('teams.pending.declineBody'), {
      title: t('teams.pending.declineTitle', { name }),
      confirmLabel: t('teams.pending.decline'),
      danger: true,
    })
    .wait()

const fetchProjectInvitations = async () => {
  loadingProjectInvitations.value = true
  failedProjectInvitations.value = false
  projectInvitationsError.value = null
  try {
    projectInvitations.value = (await listMyInvitations()).data
  } catch (error) {
    // 这一段拿不到就在它自己那一格说清楚：小队那两段是这一页的主体，不该被它拖垮。
    failedProjectInvitations.value = true
    projectInvitationsError.value = error instanceof Error && error.message ? error.message : null
  } finally {
    loadingProjectInvitations.value = false
  }
}

const answerProjectInvitation = async (invitation: ProjectInvitation, accept: boolean) => {
  if (!accept && !(await sureToDecline(invitation.project_name || t('teams.pending.unnamedProject')))) return
  answering.value = invitation.id
  try {
    await respondToInvitation(invitation.id, accept)
    toast.success(accept ? t('teams.pending.joinedProject') : t('teams.pending.declineDone'))
    await fetchProjectInvitations()
  } catch (error) {
    console.error('Failed to answer the project invitation', error)
    toast.error(t('teams.pending.answerFailed'))
  } finally {
    answering.value = null
  }
}

// 获取我发起的申请
const fetchMyJoinRequests = async () => {
  loadingMyRequests.value = true
  failedMyRequests.value = false
  myRequestsError.value = null
  try {
    const response = await TeamsApi.listMyJoinRequests()
    myRequests.value = response.requests
  } catch (error) {
    console.error('Failed to load join requests', error)
    failedMyRequests.value = true
    myRequestsError.value = error instanceof Error && error.message ? error.message : null
  } finally {
    loadingMyRequests.value = false
  }
}

// 获取我收到的邀请
const fetchMyInvitations = async () => {
  loadingMyInvitations.value = true
  failedMyInvitations.value = false
  myInvitationsError.value = null
  try {
    const response = await TeamsApi.listMyInvitations()
    myInvitations.value = response.invitations
  } catch (error) {
    console.error('Failed to load invitations', error)
    failedMyInvitations.value = true
    myInvitationsError.value = error instanceof Error && error.message ? error.message : null
  } finally {
    loadingMyInvitations.value = false
  }
}

// 取消申请
const cancelRequest = async (requestId: number) => {
  answering.value = `request-${requestId}`
  try {
    await TeamsApi.cancelMyJoinRequest(requestId)
    toast.success(t('teams.pending.cancelDone'))
    await fetchMyJoinRequests()
  } catch (error) {
    console.error('Failed to cancel the join request', error)
    toast.error(t('teams.pending.cancelFailed'))
  } finally {
    answering.value = null
  }
}

// 接受邀请
const acceptInvitation = async (invitationId: number) => {
  answering.value = `invitation-${invitationId}`
  try {
    await TeamsApi.acceptInvitation(invitationId)
    toast.success(t('teams.pending.acceptDone'))
    await fetchMyInvitations()
  } catch (error) {
    console.error('Failed to accept the invitation', error)
    toast.error(t('teams.pending.acceptFailed'))
  } finally {
    answering.value = null
  }
}

// 拒绝邀请
const declineInvitation = async (invitationId: number) => {
  const team = myInvitations.value.find(({ id }) => id === invitationId)?.team
  if (!(await sureToDecline(team?.name ?? ''))) return
  answering.value = `invitation-${invitationId}`
  try {
    await TeamsApi.declineInvitation(invitationId)
    toast.success(t('teams.pending.declineDone'))
    await fetchMyInvitations()
  } catch (error) {
    console.error('Failed to decline the invitation', error)
    toast.error(t('teams.pending.declineFailed'))
  } finally {
    answering.value = null
  }
}

onMounted(async () => {
  await fetchMyJoinRequests()
  await fetchMyInvitations()
  await fetchProjectInvitations()
})
</script>
