// 侧栏最上面：侧栏头写你在哪儿（项目里是这个项目，首页一带是「首页」），点开是项目列表；
// 下面一整条搜索；项目、空间、后台里再下面「首页」一行，带等你处理的总件数，由它回首页。
import type { Project } from '@/cx_types'
import type { NavGenericItem } from './types'

import { computed, defineComponent, h } from 'vue'
import { createRouter, createWebHistory } from 'vue-router'
import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/vue'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'

import { provideAppNav } from './appNav'
import SidebarFrameTop from './SidebarFrameTop.vue'

import { t } from '@/i18n'
import { queryClient } from '@/query/client'
import { keys } from '@/query/keys'

vi.mock('@/me', () => ({ myHandle: () => 'me', myId: () => '1' }))

// 点开切换器会读一次「我加入的空间」（首页那份目录用的同一格缓存）。这一份文件里
// 只有下面「空间那一段」那几条真在乎它的内容，别处给一份空的——一个用例不该为了
// 一段自己没在测的名单去打真接口。
vi.mock('@/api/spaces', () => ({
  SpacesApi: {
    list: vi.fn(async () => ({ spaces: [] })),
    applications: vi.fn(async () => ({ items: [] })),
  },
}))

const vuetify = createVuetify({ components, directives })
const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/teams/:handle', name: 'TeamsDetailDefault', component: { template: '<div />' } },
    { path: '/my/archived-projects', name: 'my-archived-projects', component: { template: '<div />' } },
    // 空间那一段的两条去处：过审的进空间自己的目录，没过审的进那份申请。
    { path: '/spaces/:spaceId/tasks', name: 'SpacesDetailTasksList', component: { template: '<div />' } },
    { path: '/space-applications/:spaceId', name: 'HomeSpaceApplication', component: { template: '<div />' } },
    { path: '/inbox', component: { template: '<div />' } },
    { path: '/:rest(.*)', component: { template: '<div />' } },
  ],
})

beforeAll(() => {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} }),
  })
  if (!('visualViewport' in globalThis)) {
    ;(globalThis as unknown as { visualViewport: unknown }).visualViewport = {
      width: 1280,
      height: 800,
      offsetLeft: 0,
      offsetTop: 0,
      scale: 1,
      addEventListener() {},
      removeEventListener() {},
    }
  }
  if (!('devicePixelRatio' in globalThis)) {
    ;(globalThis as unknown as { devicePixelRatio: number }).devicePixelRatio = 1
  }
  if (!document.elementFromPoint) document.elementFromPoint = () => null
})

afterEach(cleanup)

const projects = [
  { id: 'p1', name: 'CS 课程助教', team_handle: 'ruc', team_name: '人大课程', owner_handle: 'teacher' },
  { id: 'p2', name: '机器学习导论', team_handle: 'ruc', team_name: '人大课程', owner_handle: 'teacher' },
  { id: 'p3', name: 'Agent 评测', team_handle: 'me', owner_handle: 'me' },
] as unknown as Project[]

function railOf(): NavGenericItem[] {
  return [
    {
      key: 'Home',
      type: 'item',
      title: '首页',
      icon: 'cheese',
      to: '/inbox',
      match: (path: string) => path === '/inbox' || path.startsWith('/teams'),
      badge: 5,
      shortcut: 1,
    },
    { key: 'cx-divider', type: 'divider' },
    ...projects.map((p, i) => ({
      key: `cx-${p.id}`,
      type: 'item' as const,
      title: p.name,
      projectId: p.id,
      to: `/projects/${p.id}`,
      match: (path: string) => path.startsWith(`/projects/${p.id}`),
      badge: [0, 3, 1][i],
      shortcut: i + 2,
    })),
    { key: 'cx-add', type: 'item', title: '新建项目', icon: 'mdi-plus', add: true, action: () => {} },
  ]
}

async function mount(path: string, reorder = vi.fn(), props: { homeArea?: boolean } = {}) {
  await router.push(path)
  await router.isReady()
  const Host = defineComponent({
    setup() {
      provideAppNav({
        items: computed(railOf),
        projects: computed(() => projects),
        reorder,
        loggedIn: computed(() => true),
        frame: { top: SidebarFrameTop, foot: SidebarFrameTop },
        foldSidebar: computed(() => null),
        unfoldSidebar: computed(() => null),
      })
      return () => h(SidebarFrameTop, props)
    },
  })
  return render(Host, { global: { plugins: [vuetify, router] } })
}

describe('侧栏头写你在哪儿', () => {
  it('项目里写当前项目的全名和团队，别的项目里等你的件数汇总在旁边', async () => {
    const view = await mount('/projects/p1/topics/t1')
    const button = view.getByTestId('project-switcher')
    expect(button.textContent).toContain('CS 课程助教')
    expect(button.textContent).toContain('人大课程')
    // 机器学习导论 3 件 + Agent 评测 1 件；当前项目自己的不算。
    expect(button.textContent).toContain('4')
    // 侧栏头里只有你在哪儿，回首页的链接不在头里。
    expect(button.querySelector('a[href="/inbox"]')).toBeNull()
  })

  it('首页一带写「首页」，别处写「选择项目」', async () => {
    const home = await mount('/teams/ruc')
    expect(home.getByTestId('project-switcher').textContent?.trim()).toBe('首页')
    cleanup()
    const elsewhere = await mount('/admin')
    expect(elsewhere.getByTestId('project-switcher').textContent).toContain(t('work.sidebar.chooseProject'))
  })

  it('点开是项目列表，能按名字筛', async () => {
    const view = await mount('/projects/p1')
    await fireEvent.click(view.getByTestId('project-switcher'))
    const rows = await screen.findAllByTestId('project-switcher-row')
    expect(rows.map((r) => r.textContent)).toEqual([
      expect.stringContaining('CS 课程助教'),
      expect.stringContaining('机器学习导论'),
      expect.stringContaining('Agent 评测'),
    ])
    // 当前项目那一行是选中态。
    expect(rows[0].getAttribute('aria-current')).toBe('page')
    await fireEvent.update(screen.getByTestId('project-switcher-search'), '机器')
    const filtered = await screen.findAllByTestId('project-switcher-row')
    expect(filtered).toHaveLength(1)
    expect(filtered[0].textContent).toContain('机器学习导论')
  })
})

// 空间也在这份列表里，另起一段摆在项目下面（负责人 2026-12-08 定的摆法）。名单读的是
// 首页那份目录用的同一格缓存（`query/homeNav` 的 `mySpacesQuery`）：同一份请求，两边
// 不会各画各的。
describe('列表里的空间那一段', () => {
  const SPACES = [
    { id: 7, name: '操作系统 2026 春' },
    { id: 8, name: '数据库原理', review: 'PENDING' as const },
    { id: 9, name: '编译原理研讨', review: 'REJECTED' as const },
  ]

  beforeEach(() => {
    queryClient.clear()
    queryClient.setQueryData(keys.mySpaces(), SPACES)
  })

  async function openSwitcher() {
    const view = await mount('/projects/p1')
    await fireEvent.click(view.getByTestId('project-switcher'))
    return view
  }

  it('项目在上、空间另起一段在下，两段各有小标题', async () => {
    await openSwitcher()
    const projects = await screen.findAllByTestId('project-switcher-row')
    const spaces = await screen.findAllByTestId('project-switcher-space')
    expect(spaces.map((r) => r.textContent)).toEqual([
      expect.stringContaining('操作系统 2026 春'),
      expect.stringContaining('数据库原理'),
      expect.stringContaining('编译原理研讨'),
    ])
    expect(projects).toHaveLength(3)
    // 两段各写着自己是哪一段，项目那个在上、空间那个在下：读的人先看到「项目」，
    // 跟着是三个项目；再看到「空间」，跟着是三个空间。
    const projectsHead = screen.getByText(t('navigation.projects'))
    const spacesHead = screen.getByText(t('navigation.spaces'))
    const after = (a: Element, b: Element) => Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING)
    expect(after(projectsHead, projects[0])).toBe(true)
    expect(after(projects[projects.length - 1], spacesHead)).toBe(true)
    expect(after(spacesHead, spaces[0])).toBe(true)
  })

  it('没过审的写着是哪一种，点进去是那份申请；过审的进空间自己的目录', async () => {
    await openSwitcher()
    const spaces = await screen.findAllByTestId('project-switcher-space')
    expect(spaces[0].textContent).toContain('操作系统 2026 春')
    expect(spaces[0].getAttribute('href')).toBe('/spaces/7/tasks')
    expect(spaces[0].textContent).not.toContain(t('home.nav.spaceReview.PENDING'))
    expect(spaces[1].textContent).toContain(t('home.nav.spaceReview.PENDING'))
    expect(spaces[1].getAttribute('href')).toBe('/space-applications/8')
    expect(spaces[2].textContent).toContain(t('home.nav.spaceReview.REJECTED'))
    expect(spaces[2].getAttribute('href')).toBe('/space-applications/9')
  })

  it('只有一个搜索框，项目和空间一起筛', async () => {
    await openSwitcher()
    const search = screen.getByTestId('project-switcher-search')
    // 打空间的名字：项目那一段空了，只剩两个名字里有这两个字的空间。
    await fireEvent.update(search, '原理')
    expect(screen.queryAllByTestId('project-switcher-row')).toHaveLength(0)
    expect((await screen.findAllByTestId('project-switcher-space')).map((r) => r.textContent)).toEqual([
      expect.stringContaining('数据库原理'),
      expect.stringContaining('编译原理研讨'),
    ])
    // 打项目的名字：空间那一段整个收起来，连小标题都不留。
    await fireEvent.update(search, '机器')
    expect((await screen.findAllByTestId('project-switcher-row')).map((r) => r.textContent)).toEqual([
      expect.stringContaining('机器学习导论'),
    ])
    expect(screen.queryAllByTestId('project-switcher-space')).toHaveLength(0)
    expect(screen.queryByText(t('navigation.spaces'))).toBeNull()
  })

  it('一个空间都没有时不画那一段（连小标题也不出现）', async () => {
    queryClient.setQueryData(keys.mySpaces(), [])
    await openSwitcher()
    expect(screen.queryAllByTestId('project-switcher-space')).toHaveLength(0)
    expect(screen.queryByText(t('navigation.spaces'))).toBeNull()
  })
})

describe('「首页」那一行', () => {
  // 项目、空间、后台的侧栏头写的是你在哪儿，回首页要一下就够得着，等你处理的总件数也得一直看得见。
  it('项目里：一下回首页，带等你处理的总件数', async () => {
    const view = await mount('/projects/p1/topics/t1')
    const row = within(view.container as HTMLElement).getByRole('link', { name: /^首页/ })
    expect(row.getAttribute('href')).toBe('/inbox')
    expect(row.textContent).toContain('5')
    await fireEvent.click(row)
    await vi.waitFor(() => expect(router.currentRoute.value.path).toBe('/inbox'))
  })

  it('空间、后台的侧栏也有', async () => {
    for (const path of ['/spaces/s1/announcements', '/admin']) {
      const view = await mount(path)
      expect(
        within(view.container as HTMLElement)
          .getByRole('link', { name: /^首页/ })
          .getAttribute('href'),
        path
      ).toBe('/inbox')
      cleanup()
    }
  })

  it('首页那一格的侧栏没有这一行：侧栏头已经写着「首页」', async () => {
    const view = await mount('/teams/ruc', vi.fn(), { homeArea: true })
    expect(view.getByTestId('project-switcher').textContent?.trim()).toBe('首页')
    expect(view.container.querySelector('a[href="/inbox"]')).toBeNull()
  })
})
