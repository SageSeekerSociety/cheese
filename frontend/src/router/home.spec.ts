// 首页这一层的每一页各自落在哪儿。
//
// 小队以前落在「发现」上：那是有意图才去的一段（找队友），而从底栏点进来的人
// 是回自己队里。落地页选错的代价是每天都要多点一下，而且第一屏看到的是一片
// 和你无关的队伍。
//
// 根地址也一样：登录后回到上次待的那个项目——每天第一件事是接着干活。新账号一个
// 项目都没有、也没走过新手引导，去引导；走过引导又没项目了的人落在待办上。
import { createRouter, createWebHistory } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import AccountService from '@/services/account'

const listProjects = vi.fn()
vi.mock('@/api', () => ({ listProjects: () => listProjects() }))

vi.mock('@/services/account', () => ({
  default: {
    loggedIn: false,
    sessionRestored: Promise.resolve(),
    user: { username: 'lin', nickname: '林', onboarded_at: null as string | null },
  },
}))
vi.mock('@/layouts/home/Home.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/views/home/HomeSidebar.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/views/home/HomeHub.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/views/InboxView.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/views/home/Landing.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/views/spaces/SpaceApplication.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/views/teams/Index.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/views/teams/Mine.vue', () => ({ default: { template: '<div />' } }))

import home, { inbox } from './home'

const blank = { template: '<div />' }

function router() {
  return createRouter({
    history: createWebHistory(),
    routes: [
      home,
      inbox,
      { path: '/account/signin', name: 'SignIn', component: blank },
      { path: '/welcome', name: 'welcome', component: blank },
      { path: '/projects/:projectId', name: 'workspace-project', component: blank },
      { path: '/projects/:projectId/tasks/:taskId', name: 'workspace-task', component: blank },
      { path: '/projects/:projectId/channels/:topicId', name: 'workspace-topic', component: blank },
      { path: '/projects/:projectId/overview', name: 'workspace-overview', component: blank },
      { path: '/projects/:projectId/members', name: 'project-members', component: blank },
      { path: '/:pathMatch(.*)*', name: 'catch-all', component: blank },
    ],
  })
}

describe('首页那一层', () => {
  beforeEach(() => {
    localStorage.clear()
    listProjects.mockReset().mockResolvedValue({ data: [{ id: 'p1' }, { id: 'p2' }] })
    AccountService.user!.onboarded_at = null
    AccountService.loggedIn = false
    AccountService.sessionRestored = Promise.resolve()
    delete (window as { __TAURI__?: unknown }).__TAURI__
  })
  it('小队落在「我的」上', async () => {
    const r = router()
    await r.push('/teams')
    expect(r.currentRoute.value.name).toBe('HomeTeamsMine')
  })

  it('未登录时根地址展示公开首页', async () => {
    const r = router()
    await r.push('/')
    expect(r.currentRoute.value.name).toBe('HomeDefault')
    expect(r.currentRoute.value.meta.publicLanding).toBe(true)
  })

  // 推广页是给还没进来的人看的。**只给未登录的人**：`titleKey` 和标题都是一句
  // 推广词，回访的人不该在根地址上看见它。
  it('登录后根地址回到上次待的那个项目', async () => {
    localStorage.setItem('cheesex.layout', JSON.stringify({ lastProjectId: 'p2' }))
    AccountService.loggedIn = true
    const r = router()
    await r.push('/')
    expect(r.currentRoute.value.name).toBe('workspace-project')
    expect(r.currentRoute.value.params.projectId).toBe('p2')
  })

  // 手机把后台那一页从内存里收走之后，再打开不是回到原来那一页，而是从根地址重新落
  // 一次：落到上次待的那件任务，而不是项目首页——「回到刚才那件事」不该多一跳。
  it('登录后根地址落回上次待的那件任务', async () => {
    localStorage.setItem(
      'cheesex.layout',
      JSON.stringify({
        lastProjectId: 'p2',
        lastPlaceByProject: { p2: { path: 'tasks/318', room: 't9' } },
      })
    )
    AccountService.loggedIn = true
    const r = router()
    await r.push('/')
    expect(r.currentRoute.value.name).toBe('workspace-task')
    expect(r.currentRoute.value.params.projectId).toBe('p2')
    expect(r.currentRoute.value.params.taskId).toBe('318')
  })

  // 待在频道里也一样：落回那个频道，不是项目首页。
  it('登录后根地址落回上次待的那个频道', async () => {
    localStorage.setItem(
      'cheesex.layout',
      JSON.stringify({
        lastProjectId: 'p2',
        lastPlaceByProject: { p2: { path: 'channels/t9', room: 't9' } },
      })
    )
    AccountService.loggedIn = true
    const r = router()
    await r.push('/')
    expect(r.currentRoute.value.name).toBe('workspace-topic')
    expect(r.currentRoute.value.params.topicId).toBe('t9')
  })

  // 「上次待的地方」不只认任务和频道：项目里任何一页都算，比如成员页。
  it('登录后根地址落回上次待的那一页（成员页）', async () => {
    localStorage.setItem(
      'cheesex.layout',
      JSON.stringify({
        lastProjectId: 'p2',
        lastPlaceByProject: { p2: { path: 'members', room: null } },
      })
    )
    AccountService.loggedIn = true
    const r = router()
    await r.push('/')
    expect(r.currentRoute.value.name).toBe('project-members')
    expect(r.currentRoute.value.params.projectId).toBe('p2')
  })

  // 记的是别的项目里的地方：眼下要落的是这个人的第一个项目，那一份跟它没关系。
  it('上次那个项目没记过地方时，照旧落在项目首页', async () => {
    localStorage.setItem(
      'cheesex.layout',
      JSON.stringify({
        lastProjectId: 'p2',
        lastPlaceByProject: { p1: { path: 'tasks/318', room: 't9' } },
      })
    )
    AccountService.loggedIn = true
    const r = router()
    await r.push('/')
    expect(r.currentRoute.value.name).toBe('workspace-project')
    expect(r.currentRoute.value.params.projectId).toBe('p2')
  })

  // 存的那一份可能是老版本写的、也可能被人手改过：没有地址（或者地址写成了一整条
  // 带项目前缀的路径）的当没记过，不去拼一个打不开的地址。
  it('记着的地方不成立时落到项目首页', async () => {
    localStorage.setItem(
      'cheesex.layout',
      JSON.stringify({
        lastProjectId: 'p2',
        lastPlaceByProject: { p2: { room: 't9' } },
      })
    )
    AccountService.loggedIn = true
    const r = router()
    await r.push('/')
    expect(r.currentRoute.value.name).toBe('workspace-project')
  })

  // 上次那个项目这个人已经不在里面了（或者存的是上一个登录者的）：不把他送去 403。
  it('上次那个项目不在自己的清单里时，落在自己的第一个项目上', async () => {
    localStorage.setItem('cheesex.layout', JSON.stringify({ lastProjectId: '别人的项目' }))
    AccountService.loggedIn = true
    const r = router()
    await r.push('/')
    expect(r.currentRoute.value.params.projectId).toBe('p1')
  })

  it('一个项目都没有、也没走过引导的人登录后去新手引导', async () => {
    listProjects.mockResolvedValue({ data: [] })
    AccountService.loggedIn = true
    const r = router()
    await r.push('/')
    expect(r.currentRoute.value.name).toBe('welcome')
  })

  // 走过（或跳过了）引导，后来退出或删光了项目：不再被拉回引导。
  it('走过引导、现在一个项目都没有的人落在待办上', async () => {
    listProjects.mockResolvedValue({ data: [] })
    AccountService.user!.onboarded_at = '2026-10-11T00:00:00Z'
    AccountService.loggedIn = true
    const r = router()
    await r.push('/')
    expect(r.currentRoute.value.name).toBe('inbox')
  })

  it('有项目的人不进引导', async () => {
    AccountService.loggedIn = true
    const r = router()
    await r.push('/')
    expect(r.currentRoute.value.name).toBe('workspace-project')
  })

  it('项目清单读不到时落在待办上，而不是停在推广页', async () => {
    listProjects.mockRejectedValue(new Error('offline'))
    AccountService.loggedIn = true
    const r = router()
    await r.push('/')
    expect(r.currentRoute.value.name).toBe('inbox')
  })

  it('原来的空间列表地址回到待办', async () => {
    AccountService.loggedIn = true
    const r = router()
    await r.push('/spaces')
    expect(r.currentRoute.value.name).toBe('inbox')
  })

  it('一份空间申请有自己的地址', async () => {
    AccountService.loggedIn = true
    const r = router()
    await r.push('/space-applications/9')
    expect(r.currentRoute.value.name).toBe('HomeSpaceApplication')
    expect(r.currentRoute.value.params.spaceId).toBe('9')
  })

  // 我的工作那一页已经拆了：地址不再有，走到未知地址上。
  it('我的工作这一页不再存在', async () => {
    AccountService.loggedIn = true
    const r = router()
    await r.push('/work')
    expect(r.currentRoute.value.name).toBe('catch-all')
  })

  // 离开超过 15 分钟再回来：访问令牌过期，恢复会话要先换一个新的。换回来之前
  // loggedIn 是 false，根地址不能拿这个答案去决定——回访的人不该先看一眼推广页。
  it('会话还在恢复时根地址等它恢复完再落地', async () => {
    let restored!: () => void
    AccountService.sessionRestored = new Promise<void>((resolve) => (restored = resolve))
    const r = router()
    const navigation = r.push('/')
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(r.currentRoute.value.name).toBeUndefined()
    AccountService.loggedIn = true
    restored()
    await navigation
    expect(r.currentRoute.value.name).toBe('workspace-project')
  })

  // 桌面 app 是已经装上的人在用：没登录就去登录，不看推广页。浏览器里照旧。
  it('桌面 app 里未登录时根地址去登录', async () => {
    ;(window as { __TAURI__?: unknown }).__TAURI__ = { core: { invoke: vi.fn() } }
    const r = router()
    await r.push('/')
    expect(r.currentRoute.value.name).toBe('SignIn')
  })

  it('桌面 app 里登录后根地址同样回到项目', async () => {
    ;(window as { __TAURI__?: unknown }).__TAURI__ = { core: { invoke: vi.fn() } }
    AccountService.loggedIn = true
    const r = router()
    await r.push('/')
    expect(r.currentRoute.value.name).toBe('workspace-project')
  })

  // 落哪一处两端走的是同一份判断，桌面 app 不另立一条：`__TAURI__` 只决定没登录时去
  // 登录页还是看推广页，和登录后落哪儿无关。
  it('桌面 app 里登录后也落回上次待的地方', async () => {
    ;(window as { __TAURI__?: unknown }).__TAURI__ = { core: { invoke: vi.fn() } }
    localStorage.setItem(
      'cheesex.layout',
      JSON.stringify({
        lastProjectId: 'p2',
        lastPlaceByProject: { p2: { path: 'tasks/318', room: 't9' } },
      })
    )
    AccountService.loggedIn = true
    const r = router()
    await r.push('/')
    expect(r.currentRoute.value.name).toBe('workspace-task')
  })
})
