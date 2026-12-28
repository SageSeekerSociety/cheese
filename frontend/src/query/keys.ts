// 每一种服务器资源在缓存里的名字。
//
// 按「属于谁」分层：`['project', id, …]` 是一个项目的，`['room', id, …]` 是一段对话的
// （频道、任务、私聊都是房间）。分层是为了两件事：
//
// - 一处变了，按前缀把那一片标过期：`['room', id]` 是这个房间的一切。
// - 一份响应可以填好几个 key：频道接口一次带回成员、进行中的任务、置顶时，各自写进
//   自己那一格，读它们的地方不用知道数据是从哪来的。
//
// 同一种资源只有一个 key 和一个读取函数（在 `query/` 下按领域放），别处不再各存一份。
import type { TaskDeliveryFilter, TaskFilter } from '@/api/tasks'

export const keys = {
  /** 我能看到的项目。 */
  projects: () => ['projects'] as const,

  /** 我所在的团队（首页侧栏和手机首页共用这一份目录）。 */
  myTeams: () => ['teams', 'my'] as const,
  /** 我加入的空间，加上还没过审的申请（首页同一份目录）。 */
  mySpaces: () => ['spaces', 'my'] as const,

  project: (projectId: string) => ['project', projectId] as const,
  projectRow: (projectId: string) => ['project', projectId, 'row'] as const,
  projectTopics: (projectId: string) => ['project', projectId, 'topics'] as const,
  projectMembers: (projectId: string) => ['project', projectId, 'members'] as const,
  projectAgents: (projectId: string) => ['project', projectId, 'agents'] as const,
  projectRoles: (projectId: string) => ['project', projectId, 'roles'] as const,
  projectUnread: (projectId: string, me: string) => ['project', projectId, 'unread', me] as const,
  projectPrivateUnread: (projectId: string, me: string) => ['project', projectId, 'private-unread', me] as const,
  projectNotifyLevels: (projectId: string) => ['project', projectId, 'notify-levels'] as const,
  /** 项目里的任务：前缀标过期时所有筛选一起作废。 */
  projectTasks: (projectId: string) => ['project', projectId, 'tasks'] as const,
  projectOpenTasks: (projectId: string) => ['project', projectId, 'tasks', 'open'] as const,
  projectClosedTasks: (
    projectId: string,
    filter: { channel: string | null; whose: TaskFilter; delivery: TaskDeliveryFilter }
  ) => ['project', projectId, 'tasks', 'closed', filter] as const,
  projectSite: (projectId: string) => ['project', projectId, 'site'] as const,
  projectOverview: (projectId: string) => ['project', projectId, 'overview'] as const,
  projectProgress: (projectId: string) => ['project', projectId, 'progress'] as const,
  projectSituation: (projectId: string) => ['project', projectId, 'situation'] as const,
  projectDocs: (projectId: string, kind: string) => ['project', projectId, 'docs', kind] as const,
  projectSkills: (projectId: string) => ['project', projectId, 'skills'] as const,
  projectDefaultModel: (projectId: string) => ['project', projectId, 'default-model'] as const,
  projectInvitations: (projectId: string) => ['project', projectId, 'invitations'] as const,
  projectChannels: (projectId: string) => ['project', projectId, 'channels'] as const,
  projectArtifact: (projectId: string, artifactId: string) => ['project', projectId, 'artifact', artifactId] as const,
  projectLibraryRoot: (projectId: string, dir: string) => ['project', projectId, 'library-root', dir] as const,
  projectDocumentsRoot: (projectId: string) => ['project', projectId, 'documents-root'] as const,

  awaitingMe: () => ['inbox', 'awaiting-me'] as const,
  inboxNotifications: (unreadOnly: boolean) => ['inbox', 'notifications', unreadOnly] as const,
  ownTeam: (handle: string) => ['teams', 'own', handle] as const,
  teamDevices: (teamId: number) => ['teams', teamId, 'devices'] as const,
  notificationPreferences: () => ['user', 'notification-preferences'] as const,
  userProfile: (handle: string) => ['user', handle, 'profile-row'] as const,
  userRecentTopics: (handle: string) => ['user', handle, 'recent-topics'] as const,

  room: (roomId: string) => ['room', roomId] as const,
  /** 房间这一行本身（标题、状态、可见性）。 */
  roomRow: (roomId: string) => ['room', roomId, 'row'] as const,
  roomMembers: (roomId: string) => ['room', roomId, 'members'] as const,
  roomProgress: (roomId: string) => ['room', roomId, 'progress'] as const,
  roomTasks: (roomId: string) => ['room', roomId, 'tasks'] as const,
  roomTaskList: (roomId: string, filter: object) => ['room', roomId, 'tasks', filter] as const,
  /** 任务房间里的那个任务。 */
  roomTask: (roomId: string) => ['room', roomId, 'task'] as const,
  roomPreview: (roomId: string) => ['room', roomId, 'preview'] as const,
  roomPins: (roomId: string) => ['room', roomId, 'pins'] as const,
  /** 频道的例行事务（概览里列着的那几条）。 */
  roomRoutines: (roomId: string) => ['room', roomId, 'routines'] as const,
  /** 一段对话的章节（频道或任务，键是那段对话的 id）。 */
  roomChapters: (conversationId: string) => ['room', conversationId, 'chapters'] as const,
  roomThreads: (roomId: string) => ['room', roomId, 'threads'] as const,
  /** 一条支线本身（它是一段对话，所以按房间分层），带着它挂着的那条主线消息。 */
  roomThread: (threadId: string) => ['room', threadId, 'thread'] as const,
  roomEnvironment: (roomId: string) => ['room', roomId, 'environment'] as const,
  /** 这段对话里还活着的反馈提案卡。 */
  roomFeedbackProposals: (roomId: string) => ['room', roomId, 'feedback-proposals'] as const,
  /** 这个房间里 AI 队友提议、还在等人的技能。 */
  roomSkillProposals: (roomId: string) => ['room', roomId, 'skill-proposals'] as const,
  /** 任务从哪来、带着什么（任务页的「相关」）。 */
  taskRelated: (taskId: string) => ['room', taskId, 'related'] as const,
  taskReviewComments: (taskId: string) => ['room', taskId, 'review-comments'] as const,
  /** 对话最新的那一页：打开房间先画它，预取也是取它。 */
  roomNewestBlocks: (roomId: string) => ['room', roomId, 'blocks', 'newest'] as const,

  /** 文档元数据（标题、创建人）。 */
  documentAbout: (documentId: string) => ['document', documentId, 'about'] as const,
}
