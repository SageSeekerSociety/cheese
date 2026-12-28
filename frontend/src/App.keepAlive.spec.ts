// 装页面的那个 router-view 外面包着 keep-alive，这一段是整个页面缓存改动里最
// 容易被后人无声破坏的部分——三种破坏方式都不会让任何别的测试变红：
//
//   1. 白名单被改成黑名单、或者顺手把登录页加进去 → 上一个账号的表单状态留在
//      内存里给下一个人看（安全问题，屏幕上一切正常）。
//   2. v-memo="[]" 被挪进里面的 <component :is>（看着只是「放得更贴近一点」）
//      → 路由切换再也不换页，静默地一直显示旧页面。
//   3. :include 里的名字和组件的 defineOptions({ name }) 对不上 → 保活整个失
//      效，回退成「每进一个页面都要加载」，也就是这轮要修的那个毛病本身。
//
// 所以这里测的是从外面看得见的三件事：谁活着、谁不活、切了到底换没换页。
import { defineComponent, h, onActivated, onMounted, onUnmounted } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { render, screen, waitFor } from '@testing-library/vue'
import { createPinia } from 'pinia'
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

import { createDialogPlugin } from './plugins/dialog'
import App from './App.vue'
import i18n from './i18n'

import { identityChanges } from '@/lib/identity'
import { inbox } from '@/router/home'

vi.mock('@/api', async (original) => ({
  ...(await original<typeof import('@/api')>()),
  getAppVersion: vi.fn(async () => ({ sha: '', short: '', badge: false })),
  getFeedbackCounts: vi.fn(async () => ({ all: 0, hot: 0, resolved: 0, unread: 0 })),
  getFeedbackMeta: vi.fn(async () => ({ is_admin: false, hot_min_items: 5 })),
  listProjects: vi.fn(async () => ({ data: [] })),
}))
// 待办页用线上那条路由记录（保活只管外框直接画的那一层，这条记录挂在哪儿算数），换掉的只是内容。
vi.mock('@/views/InboxView.vue', () => ({ __esModule: true, default: page('InboxView', '待办内容') }))
vi.mock('@/views/home/HomeSidebar.vue', () => ({ __esModule: true, default: { template: '<nav />' } }))
vi.mock('@/components/common/VersionBadge.vue', () => ({ default: { template: '<span />' } }))
// App 一挂上就去取这两个（异步组件），这里的用例比它们取完结束得早，环境拆掉后才到
// 的那次加载会报错。它们和缓存哪一页无关，换成空壳。
vi.mock('@/commands/palette/CommandPalette.vue', () => ({ __esModule: true, default: { template: '<span />' } }))
vi.mock('@/views/desktop/DeviceConnect.vue', () => ({ __esModule: true, default: { template: '<span />' } }))

beforeAll(() => {
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  )
  Object.defineProperty(window, 'innerWidth', { value: 1280, writable: true, configurable: true })
})

// 每个页面把自己的生命周期写进这里，测试再来看这串账。
let lifecycle: string[] = []
beforeEach(() => {
  lifecycle = []
})

function page(name: string, body: string) {
  return defineComponent({
    name,
    setup() {
      onMounted(() => lifecycle.push(`mount:${name}`))
      onUnmounted(() => lifecycle.push(`unmount:${name}`))
      onActivated(() => lifecycle.push(`activate:${name}`))
      return () => h('div', body)
    },
  })
}

function mountApp() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      // 懒加载的路由记录（真实路由全是 `() => import(...)`）——保活的名字匹配
      // 必须穿得过这一层，不然线上一个页面都保不住。
      { path: '/profile', component: () => Promise.resolve(page('ProfileView', '个人主页内容')) },
      { path: '/elsewhere', component: page('ElsewhereView', '别处的内容') },
      {
        path: '/account/signin',
        name: 'signin',
        component: page('SignInView', '登录表单'),
        meta: { hideAppBar: true },
      },
      // 顶栏和 rail 会去解析这几个地址，配上它们只是为了别把测试输出淹在
      // 「No match found」里。
      { path: '/', component: page('HomeView', '首页内容') },
      { path: '/spaces', component: page('SpacesView', '空间内容') },
      inbox,
    ],
  })
  render(App, {
    global: {
      plugins: [createVuetify({ components, directives }), createPinia(), router, i18n, createDialogPlugin],
    },
  })
  return router
}

async function goTo(router: ReturnType<typeof mountApp>, path: string, expected: string) {
  await router.push(path)
  await waitFor(() => expect(screen.getByText(expected)).toBeTruthy())
}

describe('装页面的 router-view', () => {
  it('白名单里的页面走开再回来还是原来那一个，不重新挂载', async () => {
    const router = mountApp()
    await goTo(router, '/profile', '个人主页内容')
    await goTo(router, '/elsewhere', '别处的内容')
    await goTo(router, '/profile', '个人主页内容')

    // 只挂载过一次：回来的是同一个组件实例，所以它 onMounted 里的取数不会再跑
    // 一遍，屏幕上也就不会再转一次圈。
    expect(lifecycle.filter((e) => e === 'mount:ProfileView')).toHaveLength(1)
    expect(lifecycle).toContain('activate:ProfileView')
    expect(lifecycle).not.toContain('unmount:ProfileView')
  })

  it('白名单外的页面照旧卸载——登录页绝不能被留在内存里', async () => {
    const router = mountApp()
    await goTo(router, '/account/signin', '登录表单')
    await goTo(router, '/elsewhere', '别处的内容')

    // 这一条是「白名单被改成黑名单」「登录页被顺手加进白名单」的哨兵：缓存住
    // 登录页等于把上一个账号的填写状态留给下一台前的下一个人。
    expect(lifecycle).toContain('unmount:SignInView')
    expect(screen.queryByText('登录表单')).toBeNull()
    // 没被保活的东西不会「回来」，所以也不该有 activate。
    expect(lifecycle).not.toContain('activate:SignInView')
  })

  it('路由切换照常换页：屏幕上永远是当前这一页', async () => {
    // 这一条是 v-memo="[]" 被挪错位置的哨兵。它挂在 router-view 上（挡住父组件
    // 的重渲染），不能挂到里面的 <component :is> 上——挪进去就变成「这一格永远
    // 是第一次渲染的那个组件」，路由再怎么切页面都不换，而且一声不吭。
    const router = mountApp()

    await goTo(router, '/profile', '个人主页内容')
    expect(screen.queryByText('别处的内容')).toBeNull()

    await goTo(router, '/elsewhere', '别处的内容')
    expect(screen.queryByText('个人主页内容')).toBeNull()

    await goTo(router, '/profile', '个人主页内容')
    expect(screen.queryByText('别处的内容')).toBeNull()
  })

  it('待办页走开再回来还是原来那一个；换了人登录就不再留着', async () => {
    const router = mountApp()
    await goTo(router, '/inbox', '待办内容')
    await goTo(router, '/elsewhere', '别处的内容')
    await goTo(router, '/inbox', '待办内容')
    expect(lifecycle.filter((e) => e === 'mount:InboxView')).toHaveLength(1)

    await goTo(router, '/elsewhere', '别处的内容')
    identityChanges.value += 1
    await waitFor(() => expect(lifecycle).toContain('unmount:InboxView'))

    // 新登录的人的页面照常保活。
    await goTo(router, '/inbox', '待办内容')
    await goTo(router, '/elsewhere', '别处的内容')
    await goTo(router, '/inbox', '待办内容')
    expect(lifecycle.filter((e) => e === 'mount:InboxView')).toHaveLength(2)
  })
})
