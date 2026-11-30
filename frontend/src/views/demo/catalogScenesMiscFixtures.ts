/**
 * 预览站「小队与后台那几屏拆出来的半张画面」那一组（`catalogScenesMisc.ts` 的条目）读的数据。
 *
 * 全是产品里真会出现的形状，照着 `@/types` 与 `@/cx_types` 那几个类型造：小队照
 * `types/teams.ts` 的 `Team`，设备照 `cx_types.ts` 的 `MyDevice`，空间申请照
 * `types/spaces.ts` 的 `SpaceApplication`。飞书那一屏收的是一句话和一格表单状态，
 * 不是一个接口回包，所以直接写常量。
 *
 * 这里只出数据（外加几个把参数拼成 props 的小函数），不引运行时要装的东西：哪一份配
 * 哪个组件、每一格看什么，在 `catalogScenesMisc.ts`。
 */
import type { LookedUpUser } from '@/api'
import type { MyDevice } from '@/cx_types'
import type { SpaceApplication, Team, TeamMember, TeamMembershipApplication } from '@/types'
import type { DeviceSandbox } from '@/types/deviceSandbox'
import type { User } from '@/types/users'

/** 一个人：`types/users.ts` 的 `User`。只填画得到的那几格。 */
export function user(over: Partial<User> = {}): User {
  return {
    id: 1,
    username: 'alice',
    nickname: '爱丽丝',
    avatarId: 3,
    intro: '',
    question_count: 0,
    answer_count: 0,
    ...over,
  }
}

// ---- 小队（MineView / ExploreView）-----------------------------------------

/** 一个小队：`types/teams.ts` 的 `Team`。 */
export function team(over: Partial<Team> = {}): Team {
  return {
    id: 1,
    handle: 'city-lab',
    name: '城市数据实验室',
    intro: '一起把城市数据用起来',
    avatarId: 3,
    owner: user({ id: 1, username: 'alice', nickname: '爱丽丝' }),
    admins: { total: 1, examples: [user({ id: 2, username: 'bob', nickname: '鲍勃' })] },
    members: { total: 4, examples: [user({ id: 3, username: 'carol', nickname: '卡罗尔' })] },
    role: 'OWNER',
    ...over,
  }
}

/** 「我的团队」那一列：两个真团队（个人团队在页面里被滤掉，这里不放）。 */
export const MY_TEAMS: Team[] = [
  team(),
  team({
    id: 2,
    handle: 'math-club',
    name: '数学建模社',
    intro: '每周一题，一起打磨',
    avatarId: 5,
    role: 'MEMBER',
  }),
]

/** 「发现小队」搜出来的一列。 */
export const SEARCH_TEAMS: Team[] = [
  team({ id: 7, handle: 'open-source', name: '开源小伙伴', intro: '把一个开源项目维护下去', avatarId: 8 }),
]

// ---- 成员这一屏（MembersView / TeamJoinLinkCard）----------------------------

/** 成员表里的一行：`types/teams.ts` 的 `TeamMember`。 */
export const TEAM_MEMBERS: TeamMember[] = [
  { role: 'OWNER', user: user({ id: 1, username: 'alice', nickname: '爱丽丝' }) },
  // 管理员读到的另一位管理员：服务端说移不了（`canRemove`），那一行就没有「移除成员」。
  { role: 'ADMIN', user: user({ id: 2, username: 'bob', nickname: '鲍勃' }), canRemove: false },
  { role: 'MEMBER', user: user({ id: 3, username: 'carol', nickname: '卡罗尔' }), canRemove: true },
  // 昵称长到一行放不下的管理员：窄屏上名字该截断，「管理员」那枚标签照样读得出来。
  {
    role: 'ADMIN',
    user: user({ id: 4, username: 'nova', nickname: '星野 Nova · 一个写不完的超长昵称' }),
    canRemove: true,
  },
]

/** 「加入申请」和「已发送邀请」两格共用这一种：`TeamMembershipApplication`。 */
export function application(over: Partial<TeamMembershipApplication> = {}): TeamMembershipApplication {
  return {
    id: 31,
    user: user({ id: 9, username: 'dora', nickname: '多拉' }),
    team: {
      id: 1,
      handle: 'city-lab',
      name: '城市数据实验室',
      intro: '一起把城市数据用起来',
      avatarId: 3,
      updatedAt: 1767225600000,
      createdAt: 1767225600000,
    },
    initiator: user({ id: 9, username: 'dora', nickname: '多拉' }),
    type: 'REQUEST',
    status: 'PENDING',
    role: 'MEMBER',
    message: '想跟着做城市数据的题',
    createdAt: 1767225600000,
    updatedAt: 1767225600000,
    ...over,
  }
}

/** 等着批的加入申请一格。 */
export const TEAM_JOIN_REQUESTS: TeamMembershipApplication[] = [application()]

/** 已经发出去、还没回音的邀请一格。 */
export const TEAM_INVITATIONS: TeamMembershipApplication[] = [
  application({
    id: 41,
    type: 'INVITATION',
    // 邀请是团队这边发出去的：发起人是所有者，收件人是被请的那位。
    initiator: user({ id: 1, username: 'alice', nickname: '爱丽丝' }),
    user: user({ id: 12, username: 'erin', nickname: '艾琳' }),
    message: null,
  }),
]

/** 邀请框里按用户名查到的那一位：`api/members.ts` 的 `LookedUpUser`。 */
export const FOUND_USER: LookedUpUser = { id: 12, handle: 'erin', name: '艾琳', avatar_id: null }

// ---- 设备（ComputeView）----------------------------------------------------

/** 一台属于自己的设备：`cx_types.ts` 的 `MyDevice`。 */
export function device(over: Partial<MyDevice> = {}): MyDevice {
  return {
    device_id: 'dev-3f9a21',
    name: '书房的 Mac mini',
    online: true,
    team_id: 1,
    screens: [],
    ...over,
  }
}

/** Online and offline team devices. */
export const DEVICES: MyDevice[] = [
  device({
    device_id: 'dev-3f9a21',
    name: '书房的 Mac mini',
    online: true,
    screens: [],
  }),
  // The API also sends when an offline device was last heard from; `MyDevice` leaves it to `lastSeenOf`.
  {
    ...device({ device_id: 'dev-8b1c04', name: '客厅的 NUC', online: false }),
    last_seen_at: new Date(Date.now() - 3 * 3600_000).toISOString(),
  } as MyDevice,
]

/** 一台设备上次答的能不能给会话沙箱：后端 `device.sandbox.status`。默认是 Ubuntu 的 AppArmor 拦住了。 */
export function deviceSandbox(over: Partial<DeviceSandbox> = {}): DeviceSandbox {
  return {
    isolates: false,
    reason: { key: 'sandboxAppArmor', params: { user: 'alice', profile: 'team-12' } },
    command: 'sudo "$(command -v cheesehost)" --profile team-12 sandbox allow --user alice',
    checked_at: '2026-11-30T08:00:00Z',
    ...over,
  }
}

/** 设备页上四台设备：一台 AppArmor 拦住、一台能放沙箱、一台 Windows（没有命令可给）、一台没问过。 */
export const DEVICES_SANDBOX: MyDevice[] = [
  { ...device({ device_id: 'dev-ubuntu', name: 'ubuntu-lab', online: true }), sandbox: deviceSandbox() } as MyDevice,
  {
    ...device({ device_id: 'dev-mac', name: 'andy-macbook', online: true }),
    sandbox: deviceSandbox({ isolates: true, reason: null, command: null }),
  } as MyDevice,
  {
    ...device({ device_id: 'dev-win', name: 'lab-windows', online: false }),
    last_seen_at: new Date(Date.now() - 3 * 3600_000).toISOString(),
    sandbox: deviceSandbox({ reason: { key: 'sandboxNoneOnWindows', params: { system: 'win32' } }, command: null }),
  } as MyDevice,
  {
    ...device({ device_id: 'dev-gpu', name: 'gpu-box', online: false }),
    last_seen_at: new Date(Date.now() - 2 * 86400_000).toISOString(),
    sandbox: null,
  } as MyDevice,
]

// ---- 空间申请（AdminSpacesPageView）----------------------------------------

/** 一条开版申请：`types/spaces.ts` 的 `SpaceApplication`。 */
export function spaceApplication(over: Partial<SpaceApplication> = {}): SpaceApplication {
  return {
    kind: 'create',
    id: 1,
    avatarId: 4,
    name: '计算机视觉兴趣组',
    intro: '看论文、跑 demo、一起复现',
    reviewStatus: 'PENDING',
    description: '看论文、跑 demo、一起复现',
    owner: 'dana',
    reviewReason: null,
    reviewedBy: null,
    reviewedAt: null,
    createdAt: '2026-09-28T02:00:00Z',
    ...over,
  }
}

/** 待审核那三堆：一条全新的、一条已经过的、一条被驳回的。 */
export const APPLICATIONS: SpaceApplication[] = [
  spaceApplication(),
  spaceApplication({
    id: 2,
    name: '嵌入式小组',
    intro: '从点灯到跑通一个 RTOS',
    description: '从点灯到跑通一个 RTOS',
    owner: 'erin',
    reviewStatus: 'APPROVED',
    reviewedBy: 'andy',
    reviewedAt: '2026-09-29T02:00:00Z',
  }),
  spaceApplication({
    id: 3,
    name: '量子计算读书会',
    intro: '从线性代数读到量子线路',
    description: '从几篇综述开始',
    owner: 'frank',
    reviewStatus: 'REJECTED',
    reviewReason: '请补充一份可以照着走的开课计划',
    reviewedBy: 'andy',
    reviewedAt: '2026-09-29T03:00:00Z',
  }),
]
