import type { Router, RouteRecordRaw } from 'vue-router'
import type { Project } from '@/cx_types'

import { createMemoryHistory, createRouter, createWebHistory } from 'vue-router'
import { createVuetify } from 'vuetify'
import { VBtn, VIcon } from 'vuetify/components'
import { cleanup, fireEvent, render, waitFor } from '@testing-library/vue'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { topBarBack } from '../topBarBack'

import ParentBackButton from './ParentBackButton.vue'

import { setLocale } from '@/i18n'
import HomeRoutes, { inbox } from '@/router/home'
import { legacyProjectRedirects } from '@/router/legacyProjectPaths'
import SpacesRoutes from '@/router/spaces'
import TeamsRoutes from '@/router/teams'
import UserRoutes from '@/router/user'
import { workspaceRoutes } from '@/router/workspaceRoutes'
import { useWorkspaceStore } from '@/stores/workspace'
import { seedProject, seedProjects } from '@/test/seedQueries'

// Keep the production route hierarchy and redirects, without mounting page data loaders.
function withoutViews(record: RouteRecordRaw): RouteRecordRaw {
  return {
    ...record,
    components: { default: { template: '<div />' } },
    // 管理那一段的 `beforeEnter`（`router/spaces.ts` 的 `spaceManageGuard`）也是
    // 一个数据加载器：它先去取这个空间的管理员名单。这一份里没有真接口，取不到
    // 就等于「不是管理员」，人会被领到 `SpaceManageDenied`，父级自然也不是这一条
    // 声明的那个了。这一份钉的是「← 去哪儿」，取数留给钉守卫的那一份。
    beforeEnter: undefined,
    children: record.children?.map(withoutViews),
  } as RouteRecordRaw
}

afterEach(cleanup)

/** Vuetify 的断点读的是 window.innerWidth；桌面和手机上项目的「根」不是同一条路由。 */
const DESKTOP = 1280
const PHONE = 390

function widthIs(px: number) {
  Object.defineProperty(window, 'innerWidth', { value: px, writable: true, configurable: true })
}

let pinia: ReturnType<typeof createPinia>

beforeEach(() => {
  setLocale('zh-CN')
  widthIs(DESKTOP)
  pinia = createPinia()
  setActivePinia(pinia)
})

function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      ...legacyProjectRedirects,
      ...[HomeRoutes, inbox, SpacesRoutes, TeamsRoutes, UserRoutes, workspaceRoutes].map(withoutViews),
    ],
  })
}

// 真浏览器历史：`state.back` 只在这上面才有，成环的那几对要它才复现得出来。
function webRouter() {
  return createRouter({
    history: createWebHistory(),
    routes: [
      ...legacyProjectRedirects,
      ...[HomeRoutes, inbox, SpacesRoutes, TeamsRoutes, UserRoutes, workspaceRoutes].map(withoutViews),
    ],
  })
}

async function mount(router: ReturnType<typeof makeRouter>) {
  await router.isReady()
  return render(ParentBackButton, {
    global: { plugins: [router, pinia, createVuetify({ components: { VBtn, VIcon } })] },
  })
}

async function open(path: string) {
  const router = makeRouter()
  await router.push(path)
  const view = await mount(router)
  return { router, ...view }
}

const back = (q: { queryByRole: (r: string, o: { name: RegExp }) => HTMLElement | null }) =>
  q.queryByRole('link', { name: /^返回/ })

describe('返回上一级', () => {
  it.each([
    ['/projects/project-a/channels/7', '/projects/project-a'],
    ['/projects/project-a/settings', '/projects/project-a'],
    ['/projects/project-a/agents', '/projects/project-a'],
    ['/projects/project-a/docs/weeklies', '/projects/project-a'],
    ['/spaces/42/tasks/7', '/spaces/42/tasks'],
    ['/spaces/42/tasks/7/submit', '/spaces/42/tasks/7'],
    ['/spaces/42/tasks/7/edit', '/spaces/42/tasks/7'],
    ['/spaces/42/tasks/publish', '/spaces/42/tasks'],
    ['/spaces/42/manage/settings/templates/create', '/spaces/42/manage/settings/templates'],
    ['/spaces/42/manage/settings/templates/2/edit', '/spaces/42/manage/settings/templates'],
    ['/spaces/42/tasks', '/home'],
    ['/teams/12/members', '/home'],
    ['/projects/project-a/members/linxia', '/projects/project-a/members'],
  ])('direct entry to %s returns to %s without browser history', async (path, parent) => {
    const { router, getByRole } = await open(path)
    const link = getByRole('link', { name: '返回上一级' })
    expect(link.getAttribute('href')).toBe(parent)
    expect(link.textContent).not.toContain('返回上一级')
    expect(link.getAttribute('title')).toBe('返回上一级')
    await fireEvent.click(link)
    await waitFor(() => expect(router.currentRoute.value.path).toBe(parent))
  })

  it.each(['/inbox', '/teams/mine', '/projects/project-a'])(
    'does not offer a return to nowhere on %s',
    async (path) => {
      const { queryByRole } = await open(path)
      expect(queryByRole('link', { name: '返回上一级' })).toBeNull()
    }
  )

  // 它指向的是**父**地址，而 vue-router 的非精确匹配认为「站在子路由上时父链接
  // 是激活的」，于是 Vuetify 一直给它盖一层 12% 的实底遮罩——顶栏左上角一个永远
  // 按下去的灰方块。返回是「离开这一层」，不是「你在这儿」。
  it.each(['/projects/project-a/channels/7', '/projects/project-a/settings', '/spaces/42/tasks/7'])(
    'does not sit in a pressed state on %s',
    async (path) => {
      const { getByRole } = await open(path)
      expect(getByRole('link', { name: '返回上一级' }).className).not.toContain('v-btn--active')
    }
  )

  it('updates the parent when navigating to another project', async () => {
    const { router, getByRole } = await open('/projects/project-a/channels/7')
    await router.push('/projects/project-c/settings')
    expect(getByRole('link', { name: '返回上一级' }).getAttribute('href')).toBe('/projects/project-c')
  })
})

// 贴链接直接打开、或者刷新之后，历史里没有"上一层"。这正是当初不敢用
// history.back() 的那件事——它会把人踢出整个应用。于是退到数据里的归属关系。
describe('没有来路时，退到项目所属的小队', () => {
  // 项目外框打开了 project-a，项目清单已经读回来。
  function projectsAre(projects: Project[]) {
    seedProjects(projects)
    seedProject('project-a', { topics: [], members: [], unread: {}, privateUnread: {}, notifyLevels: {} })
    useWorkspaceStore().openProject('project-a')
  }

  function ownedBy(team: number | null) {
    projectsAre([
      { id: 'project-a', name: 'A', created_at: '', team_id: team, team_handle: team === null ? null : `crew-${team}` },
    ])
  }

  it('← 指向项目所属的小队', async () => {
    ownedBy(12)
    const view = await open('/projects/project-a/running')
    expect(back(view)?.getAttribute('href')).toBe('/teams/crew-12')
  })

  // 历史遗留的行没有小队（新建项目一律会落到创建者的个人小队）。这种情况诚实的
  // 答案是没有上一层——不假装用户来过某个地方。
  // 项目在某人名下时，所属的是只有他自己的那个团队，地址是他的用户名，也只有他本人
  // 打得开。被邀请进来的人按下去只会看到「找不到」，所以对他们没有这一层。
  function ownedByPerson(handle: string) {
    projectsAre([{ id: 'project-a', name: 'A', created_at: '', team_id: 3, team_handle: handle, owner_handle: handle }])
  }

  it('自己名下的项目，← 回你名下的项目', async () => {
    localStorage.setItem('user', JSON.stringify({ id: 1, username: 'linxia' }))
    ownedByPerson('linxia')
    const view = await open('/projects/project-a/running')
    expect(back(view)?.getAttribute('href')).toBe('/teams/linxia')
    expect(back(view)?.getAttribute('title')).toBe('返回你名下的项目')
  })

  it('别人名下的项目，← 不指向对方打不开给你的那一页', async () => {
    localStorage.setItem('user', JSON.stringify({ id: 1, username: 'linxia' }))
    ownedByPerson('alice')
    const view = await open('/projects/project-a/running')
    expect(back(view)).toBeNull()
  })

  it('项目不属于任何小队时，← 不出现', async () => {
    ownedBy(null)
    const view = await open('/projects/project-a/running')
    expect(back(view)).toBeNull()
  })

  // 桌面上 `/projects/:id` 一帧都不停，当场被换成看板。看板却声明着"我的上一层是
  // /projects/:id"，所以那颗 ← 按下去只会被弹回看板自己——一颗按了没反应的按钮。
  it('桌面看板上那颗 ← 不再指向会把人弹回来的地址', async () => {
    ownedBy(null)
    const view = await open('/projects/project-a/running')
    expect(back(view)?.getAttribute('href')).not.toBe('/projects/project-a')
  })

  it('手机上看板仍然回话题列表：那是真的上一层', async () => {
    widthIs(PHONE)
    ownedBy(12)
    const view = await open('/projects/project-a/running')
    expect(back(view)?.getAttribute('href')).toBe('/projects/project-a')
  })
})

// 设备、连接这几页：手机上是从头像菜单推进来的一层，← 回首页；桌面上 rail 一直在，
// 它们不是谁的下一层，顶栏不画 ←。
describe('只在手机上是一层的页面', () => {
  function withPersonalPage() {
    const router = makeRouter()
    router.addRoute({
      name: 'my-devices',
      path: '/my/devices',
      component: { template: '<div />' },
      meta: { title: '我的设备', hideTabs: true, backTo: 'HomeHub', backOnPhoneOnly: true },
    })
    return router
  }

  it('手机上 ← 回首页', async () => {
    widthIs(PHONE)
    const router = withPersonalPage()
    await router.push('/my/devices')
    const view = await mount(router)
    expect(back(view)?.getAttribute('href')).toBe('/home')
  })

  it('桌面上不画 ←', async () => {
    const router = withPersonalPage()
    await router.push('/my/devices')
    const view = await mount(router)
    expect(back(view)).toBeNull()
  })
})

// 页面里还有一层比路由更近的「上一步」时（手机上话题里从别的页签回到对话），页面
// 接管这颗 ←；桌面上没有这一层，照旧回路由声明的上一层。
describe('页面接管 ←', () => {
  afterEach(() => (topBarBack.value = null))

  it('手机上点 ← 走页面给的那一步，不离开这一页', async () => {
    widthIs(PHONE)
    const onBack = vi.fn()
    topBarBack.value = { label: '返回对话', onBack }
    const { router, getByRole } = await open('/projects/project-a/channels/7')
    await fireEvent.click(getByRole('button', { name: '返回对话' }))
    expect(onBack).toHaveBeenCalledOnce()
    expect(router.currentRoute.value.path).toBe('/projects/project-a/channels/7')
  })

  it('桌面上照旧回上一层', async () => {
    const onBack = vi.fn()
    topBarBack.value = { label: '返回对话', onBack }
    const view = await open('/projects/project-a/channels/7')
    expect(back(view)?.getAttribute('href')).toBe('/projects/project-a')
  })
})

// 有来路，← 就回来处——哪怕这一页声明了上一层。声明的父级是**逻辑**上的上一层
// （话题的上一层是话题列表、人名页的上一层是名册），来处才是人真正刚看过的那一页：
// 从看板点进一条话题、从频道里点 @ 进人名页，← 该回到点进来的那一页。声明留着兜底，
// 刷新后、贴链接进来时没有来路（见下一组用例）。
//
// 这一组只认 `createWebHistory`：内存历史不写 `state.back`，每一页都长得像直开的。
// jsdom 里 `history.back()` 是空操作，所以断言落在「这一下会调 history.go(-1)」，
// 以及 vue-router 记着的来处正是刚看过的那一页。
describe('有来路时，← 回来处', () => {
  afterEach(() => vi.restoreAllMocks())

  /** 点这颗 ← 之后会落到哪一页：vue-router 记在 history state 里的上一个地址。
   *  jsdom 的 `window.history.state` 是空的，所以从 router 上读——组件读的是同一份。 */
  const willReturnTo = (router: Router) => router.options.history.state?.back

  it('频道里点 @ 进人名页，← 回那条频道', async () => {
    const router = webRouter()
    await router.push('/projects/project-a/channels/7')
    await router.push('/projects/project-a/members/linxia')
    const go = vi.spyOn(window.history, 'go')
    const { getByRole, queryByRole } = await mount(router)
    expect(willReturnTo(router)).toBe('/projects/project-a/channels/7')
    // 声明的父级是名册，来处是频道：这一页走的是来处，不是声明。
    expect(queryByRole('link', { name: /^返回/ })).toBeNull()
    await fireEvent.click(getByRole('button', { name: '返回' }))
    expect(go).toHaveBeenCalledWith(-1)
  })

  it.each([
    ['从一个话题跳到另一个话题', '/projects/project-a/channels/topic-a', '/projects/project-a/channels/7'],
    ['从小队页进项目设置', '/teams/12/members', '/projects/project-a/settings'],
    ['从待办进项目看板', '/inbox', '/projects/project-a/overview'],
  ])('%s：从 %s 跳到 %s 之后，← 退回来处而不是声明的父级', async (_, from, to) => {
    const router = webRouter()
    await router.push(from)
    await router.push(to)
    const go = vi.spyOn(window.history, 'go')
    const { getByRole, queryByRole } = await mount(router)
    expect(willReturnTo(router)).toBe(from)
    expect(queryByRole('link', { name: /^返回/ })).toBeNull()
    await fireEvent.click(getByRole('button', { name: '返回' }))
    expect(go).toHaveBeenCalledWith(-1)
  })

  // 名册进人名页是少见的「两条规则同结果」：来处正是声明的父级。有来路时按来处走，
  // 没有来路时按声明走（上一组用例），两条路通向同一页，用起来看不出差别。
  it('从名册进人名页，来处和声明的父级是同一页', async () => {
    const router = webRouter()
    await router.push('/projects/project-a/members')
    await router.push('/projects/project-a/members/linxia')
    const { getByRole, queryByRole } = await mount(router)
    expect(willReturnTo(router)).toBe('/projects/project-a/members')
    expect(queryByRole('link', { name: /^返回/ })).toBeNull()
    await fireEvent.click(getByRole('button', { name: '返回' }))
  })
})

// 没有来路时的链子：刷新后、贴链接进来，一路点 ← 顺着声明的层级往上走，停在最外层。
// 内存历史里 `state.back` 不存在，每一页都长得像直开的，正好演这条链子。
describe('没有来路时，一层层点 ← 会停在最外层', () => {
  it('看板 → 所属小队 → 最外层，一路走得上去', async () => {
    seedProjects([
      { id: 'project-a', name: 'A', created_at: '', team_id: 12, team_handle: 'crew-12', owner_handle: 'linxia' },
    ])
    seedProject('project-a', { topics: [], members: [], unread: {}, privateUnread: {}, notifyLevels: {} })
    useWorkspaceStore().openProject('project-a')
    const router = makeRouter()
    await router.push('/projects/project-a/overview')
    const { container } = await mount(router)
    const visited = [router.currentRoute.value.path]
    for (let i = 0; i < 6; i++) {
      const el = container.querySelector<HTMLElement>('[aria-label^="返回"]')
      if (!el) break
      const before = router.currentRoute.value.path
      await fireEvent.click(el)
      await waitFor(() => expect(router.currentRoute.value.path).not.toBe(before))
      visited.push(router.currentRoute.value.path)
    }
    expect(visited).toEqual(['/projects/project-a/overview', '/teams/crew-12', '/home'])
    expect(container.querySelector('[aria-label^="返回"]')).toBeNull()
  })
})

// 两个页面互相指着对方就是一个走不出去的死圈：身后的那一页声明着「我的上一层是
// 这一页」，这一页的 ← 又退到它，点多少次都在两页之间弹。首页 ↔ 团队页、项目根 ↔
// 频道页都是这么绕起来的。切断的办法不是丢掉「来路」这条语义，而是认出这一对之后
// 不吃它，改去最外层那一页——那里有进无出，圈就断在那里。
describe('两颗箭头互指时，退到最外层那一页', () => {
  afterEach(() => vi.restoreAllMocks())

  function teamIs(team: number | null) {
    seedProjects([
      {
        id: 'project-a',
        name: 'A',
        created_at: '',
        team_id: team,
        team_handle: team === null ? null : `crew-${team}`,
        owner_handle: 'linxia',
      },
    ])
    seedProject('project-a', { topics: [], members: [], unread: {}, privateUnread: {}, notifyLevels: {} })
    useWorkspaceStore().openProject('project-a')
  }

  // 团队页声明着 `backTo: 'HomeHub'`，首页身后又正是这个团队页。
  it('首页 ↔ 团队页：首页不吃这条历史，改回待办', async () => {
    const router = webRouter()
    await router.push('/teams/crew-12')
    await router.push('/home')
    const { getByRole, queryByRole } = await mount(router)
    expect(queryByRole('button', { name: '返回' })).toBeNull()
    expect(getByRole('link', { name: '返回待办' }).getAttribute('href')).toBe('/inbox')
  })

  // 频道页声明着 `backTo: 'workspace-project'`，而桌面上的项目根正是它。手机上的项目
  // 根就是频道列表本身，那一层是真的上一层，照旧按声明走（见上一组用例）。
  it('项目根 ↔ 频道页：根上改回待办，不是原地打转', async () => {
    teamIs(12)
    const router = webRouter()
    await router.push('/projects/project-a/channels/7')
    await router.push('/projects/project-a')
    const { getByRole, queryByRole } = await mount(router)
    expect(queryByRole('button', { name: '返回' })).toBeNull()
    expect(getByRole('link', { name: '返回待办' }).getAttribute('href')).toBe('/inbox')
  })

  // 项目总览不走这条路：它身后的团队页虽然不是它的上一层，总览自己声明的上一层
  // （项目根）在桌面上又会被弹回自己——所以它退到项目所属的团队页，是上面那组
  // 「没有来路时，退到项目所属的小队」管的那件事。整条链子有没有环见最后一条用例。

  // 待办是根：来处要是别的根（首页那一页在桌面上会被换成待办），底栏 / 侧栏那一下
  // 是「换一格」不是「回去」，所以不画。
  it('待办自己在根之间切换时不画 ←', async () => {
    const router = webRouter()
    await router.push('/home')
    await router.push('/inbox')
    const { queryByRole } = await mount(router)
    expect(queryByRole('link', { name: /^返回/ })).toBeNull()
    expect(queryByRole('button', { name: /^返回/ })).toBeNull()
  })

  // 手机上的最外层是首页，桌面上才是待办：侧栏和底栏的落点不是同一页。
  it('手机上从团队页回首页，首页也不画 ←', async () => {
    widthIs(PHONE)
    const router = webRouter()
    await router.push('/teams/12')
    await router.push('/home')
    const { queryByRole } = await mount(router)
    expect(queryByRole('link', { name: /^返回/ })).toBeNull()
    expect(queryByRole('button', { name: /^返回/ })).toBeNull()
  })
})

// 根上那颗 ←：有来路就画，没有就不画。根是终点站——刷新、贴链接进来时身后什么都没有，
// 画一颗只能原地打转；可人是从别处点下来的，「我刚才在哪」照样有答案。
describe('根上有来路才画 ←', () => {
  it.each([
    ['桌面：从频道落到待办', DESKTOP, '/projects/project-a/channels/7', '/inbox'],
    ['手机：从频道落到首页', PHONE, '/projects/project-a/channels/7', '/home'],
  ])('%s，← 退回来路', async (_, width, from, root) => {
    widthIs(width)
    const router = webRouter()
    await router.push(from)
    await router.push(root)
    const go = vi.spyOn(window.history, 'go')
    const { getByRole, queryByRole } = await mount(router)
    expect(queryByRole('link', { name: /^返回/ })).toBeNull()
    await fireEvent.click(getByRole('button', { name: '返回' }))
    expect(go).toHaveBeenCalledWith(-1)
  })

  // 刷新、贴链接直开：历史里没有上一页，根上什么都不画——不用一颗按了没反应的按钮
  // 假装还有上一层。
  it.each(['/inbox', '/home', '/projects/project-a'])('直开 %s 不画 ←', async (root) => {
    widthIs(PHONE)
    const view = await open(root)
    expect(view.queryByRole('link', { name: /^返回/ })).toBeNull()
    expect(view.queryByRole('button', { name: /^返回/ })).toBeNull()
  })

  // 来路也是根（底栏 / 侧栏在几格之间换）：那是换一格，不是回去。
  it.each([
    ['手机：首页 → 待办', PHONE, '/home', '/inbox'],
    ['手机：待办 → 首页', PHONE, '/inbox', '/home'],
  ])('%s 不画 ←', async (_, width, from, root) => {
    widthIs(width)
    const router = webRouter()
    await router.push(from)
    await router.push(root)
    const { container } = await mount(router)
    expect(container.querySelector('a, button')).toBeNull()
  })

  // 手机上频道列表就是项目根：身后那条频道的 ← 正落在它身上，再画一颗就是两颗箭头
  // 互指（见 `behindPointsHere`）。这一颗不画，圈断在频道那儿。
  it('手机：从频道落到频道列表不画 ←，那一颗会跟频道的 ← 互指', async () => {
    widthIs(PHONE)
    const router = webRouter()
    await router.push('/projects/project-a/channels/7')
    await router.push('/projects/project-a')
    const { container } = await mount(router)
    expect(container.querySelector('a, button')).toBeNull()
  })

  it('页面栈里的一层照常有 ←', async () => {
    widthIs(PHONE)
    const router = webRouter()
    await router.push('/inbox')
    await router.push('/projects/project-a/channels/7')
    const { container } = await mount(router)
    expect(container.querySelector('a, button')).not.toBeNull()
  })

  // 桌面上团队页声明着 `backTo: 'HomeHub'`，而 `/home` 一落地就换成待办。于是
  // 「团队页 → 待办」这一对在真实历史里是：待办身后是团队页，团队页的 ← 又指向
  // 首页那一格——真点起来就是两页来回弹。这一颗不画。
  it('桌面：从团队页落到待办不画 ←，团队页的 ← 会指回这一格', async () => {
    const router = webRouter()
    await router.push('/teams/crew-12')
    // 侧栏「首页」那一格落的是 `/inbox`，桌面上它是待办本身。
    await router.push('/inbox')
    const { container } = await mount(router)
    expect(container.querySelector('a, button')).toBeNull()
  })
})
