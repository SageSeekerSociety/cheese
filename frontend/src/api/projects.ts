import type { ListPayload, Project, ProjectSite, ProjectSiteInfo, WaitingItem } from '../cx_types'
import type { ProjectAvatarSpec } from '../utils/projectAvatar'

import { ApiError, request } from './http'

export function listProjects(teamId?: number): Promise<ListPayload<Project>> {
  const q = teamId != null ? `?team_id=${teamId}` : ''
  return request<ListPayload<Project>>(`/projects${q}`)
}

/** 待我处理：跨项目、点到我的那些事项，最近动过的在前。
 *
 *  和看板读同一份规则（后端 `room_task/presentation.py`），所以一件事在看板上是待
 *  处理，在这里就是待处理。它不是通知列表的另一种视图：通知是事件记录，答不出
 *  「现在还没处理完的有哪些」。 */
export function listAwaitingMe(): Promise<ListPayload<WaitingItem>> {
  return request<ListPayload<WaitingItem>>('/awaiting-me')
}

/** 新手引导最后一步（`POST /users/me/onboarding`）：回答存到账号上，人成为「新手题」空间的
 *  成员。带 `to_starters` 不建项目，去空间里领题；不带就按回答建项目（跳过引导时那个
 *  以名字命名的项目），`project_id` 每走一遍引导选一次，重试补完同一个项目。 */
interface GuideAnswers {
  work_role?: WorkRole | null
  organization?: string
}
export type OnboardingAnswers =
  | (GuideAnswers & { to_starters: true })
  | (GuideAnswers & { project_id: string; project_name: string; intent: string; to_starters?: false })
export type WorkRole = 'student' | 'highschool' | 'teacher' | 'office' | 'research' | 'maker' | 'other'
/** 新手题空间里的四道题，和后端 `app/domain/onboarding/starters.py` 的 `StarterKey` 一致。 */
export type StarterKey = 'web' | 'slides' | 'lesson' | 'own'

export function finishOnboarding(answers: OnboardingAnswers): Promise<{
  project_id: string | null
  root_topic_id: string | null
  /** 「新手题」空间，人已经是它的成员。 */
  space_id: number
  /** 四道新手题各是空间里的哪一道题目。 */
  starters: Record<StarterKey, number>
  teammate: string | null
}> {
  return request('/users/me/onboarding', { method: 'POST', body: JSON.stringify(answers) })
}

/** 新手引导要的事实：这个人在这个项目里交给过芝士没有、芝士回过没有、项目采纳过交付没有；
 *  `learned` 是他在哪个项目里亲手采纳过交付——那样就不用再带了。 */
export function getStartSteps(
  projectId: string
): Promise<{ asked: boolean; answered: boolean; accepted: boolean; learned: boolean }> {
  return request(`/projects/${encodeURIComponent(projectId)}/start-steps`)
}

export function createProject(
  name: string,
  teamId?: number,
  forgeKind?: 'forgejo' | 'github_app',
  intent?: string,
  agentName?: string,
  id?: string
): Promise<Project> {
  return request<Project>('/projects', {
    method: 'POST',
    body: JSON.stringify({
      id,
      name,
      team_id: teamId,
      forge_kind: forgeKind,
      // 建项目时问的那一句「你打算做什么」。空串就是没答，服务端不写任何东西。
      intent,
      agent_name: agentName,
    }),
  })
}

// Single project card.
export function getProject(projectId: string): Promise<Project> {
  return request<Project>(`/projects/${encodeURIComponent(projectId)}`)
}

/** 给项目改名（能改设置的人才行）。地址里的短名不跟着变。 */
export function renameProject(projectId: string, name: string): Promise<{ id: string; name: string }> {
  return request<{ id: string; name: string }>(`/projects/${encodeURIComponent(projectId)}/name`, {
    method: 'PUT',
    body: JSON.stringify({ name }),
  })
}

/** 换项目格子画的东西（项目设置里能改设置的人才行）。kind 为 null 回到从项目名取字的默认格子。 */
export function setProjectAvatar(projectId: string, avatar: ProjectAvatarSpec): Promise<ProjectAvatarSpec> {
  return request<ProjectAvatarSpec>(`/projects/${encodeURIComponent(projectId)}/avatar`, {
    method: 'PUT',
    body: JSON.stringify(avatar),
  })
}

/** 归档项目：只有所有者能做。项目从所有人的列表里消失、不能再修改，里面的内容都保留。 */
export function archiveProject(projectId: string): Promise<Project> {
  return request<Project>(`/projects/${encodeURIComponent(projectId)}/archive`, { method: 'POST' })
}

/** 取消归档：项目和随它一起归档的话题回来。 */
export function unarchiveProject(projectId: string): Promise<Project> {
  return request<Project>(`/projects/${encodeURIComponent(projectId)}/unarchive`, { method: 'POST' })
}

/** 我归档过的项目 —— 它们只在这里列出来。 */
export function listArchivedProjects(): Promise<ListPayload<Project>> {
  return request<ListPayload<Project>>('/projects?archived=true')
}

/** 后端拒绝写入一个已归档项目时，错误名是这个。 */
export function isProjectArchivedError(e: unknown): boolean {
  return e instanceof ApiError && e.code === 'ProjectArchivedError'
}

export function getProjectSite(projectId: string): Promise<ProjectSiteInfo> {
  return request<ProjectSiteInfo>(`/projects/${encodeURIComponent(projectId)}/site`)
}

export function publishProjectSite(
  projectId: string,
  body: { directory: string; expected_source_revision: string }
): Promise<ProjectSite> {
  return request<ProjectSite>(`/projects/${encodeURIComponent(projectId)}/site`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function requestSiteSession(projectId: string): Promise<{ url: string; grant: string }> {
  return request<{ url: string; grant: string }>(`/projects/${encodeURIComponent(projectId)}/site-session`, {
    method: 'POST',
  })
}

export type DocEditPolicyMode = 'suggest_human_edited' | 'always_suggest' | 'always_direct'

export interface DocEditPolicyState {
  mode: DocEditPolicyMode
}

export function getDocEditPolicy(projectId: string): Promise<DocEditPolicyState> {
  return request<DocEditPolicyState>(`/projects/${encodeURIComponent(projectId)}/doc-edit-policy`)
}

export function setDocEditPolicy(projectId: string, mode: DocEditPolicyMode): Promise<DocEditPolicyState> {
  return request<DocEditPolicyState>(`/projects/${encodeURIComponent(projectId)}/doc-edit-policy`, {
    method: 'PUT',
    body: JSON.stringify({ mode }),
  })
}
