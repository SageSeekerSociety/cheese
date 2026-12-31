// 题目详情这一层：题目名那一行的主操作、页签、右栏。量的是几条谁都能说出来的规矩：
//
// - 领取那颗按钮点不点得动，由接口给的事实决定（审核、截止、开始、人数、我的申请）；
// - 领了之后主操作变成交作业，多出「我的提交」；
// - 领取者和数据两个页签只给出题人和管理员，别人连名单接口都不问；
// - 用这道题新建项目只有一条路：开始做这道题；
// - 我的进度按我最新那一版提交与它的评审算。
//
// 接口在 API 层换掉：真 axios 会被 `src/test/setup-network.ts` 逮住。
// 页签内容是子路由，这里用空壳顶上 —— 它们各有各的测试。
import { createMemoryHistory, createRouter } from 'vue-router'
import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { cleanup, fireEvent, render, waitFor } from '@testing-library/vue'
import dayjs from 'dayjs'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const taskDetail = vi.fn()
const listSubmissions = vi.fn()
const getParticipants = vi.fn()
const createSubmission = vi.fn()
const updateParticipant = vi.fn()
const postSubmissionReview = vi.fn()
const join = vi.fn()
const getSubmissionQueue = vi.fn()

vi.mock('@/api/taskBoard', () => ({
  TaskBoardApi: {
    detail: (...a: unknown[]) => taskDetail(...a),
    listSubmissions: (...a: unknown[]) => listSubmissions(...a),
    getParticipants: (...a: unknown[]) => getParticipants(...a),
    createSubmission: (...a: unknown[]) => createSubmission(...a),
    updateParticipant: (...a: unknown[]) => updateParticipant(...a),
    postSubmissionReview: (...a: unknown[]) => postSubmissionReview(...a),
    join: (...a: unknown[]) => join(...a),
  },
}))
vi.mock('@/api/spaces', () => ({
  SpacesApi: { getSubmissionQueue: (...a: unknown[]) => getSubmissionQueue(...a) },
}))

vi.mock('vuetify-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

vi.mock('@/composables/usePageTitle', () => ({
  usePageTitle: () => ({ setDynamicTitle: vi.fn(), clearDynamicTitle: vi.fn() }),
}))

// 交作业表单开场问一次单个文件的上限，写进「提交须知」。
vi.mock('@/api/attachments', () => ({
  AttachmentsApi: { upload: vi.fn(), limits: vi.fn(async () => ({ maxFileBytes: 100 * 1024 * 1024 })) },
}))

// 领取/退队/实名/对话那几张对话框挂在老机器上（事件总线 + `TaskDialogs`），这里只留空壳。
vi.mock('@/views/tasks/components', async () => {
  const { defineComponent: dc, h: hh } = await import('vue')
  return {
    TaskDialogs: dc({
      name: 'TaskDialogsStub',
      props: ['taskData', 'availableTeams', 'loadingTeams', 'joinedTeams', 'selectedLeaveTeamId', 'participationInfo'],
      setup: () => () => hh('div'),
    }),
  }
})

import TaskRoster from './detail/Roster.vue'
import TaskSubmit from './detail/Submit.vue'
import TaskDetail from './Detail.vue'

import i18n, { setLocale } from '@/i18n'
import AccountService from '@/services/account'
import { useEvents } from '@/views/tasks/events'

const SPACE_ID = 7
const TASK_ID = 42
const DAY = 86_400_000
const BASE = `/spaces/${SPACE_ID}/tasks/${TASK_ID}`

const BASE_TASK = {
  id: TASK_ID,
  name: '把红黑树插一遍',
  intro: '写出每一步旋转',
  description: '**要求**：写出每一步旋转',
  approved: 'APPROVED',
  rejectReason: '',
  category: { id: 3, name: '基础题' },
  creator: { id: 1, username: 'cai', nickname: '蔡松洋' },
  topics: [],
  videoUrl: '',
  participants: { total: 0, approved: 0, examples: [] },
  participantLimit: 0,
  deadline: null as number | null,
  registrationStartAt: null as number | null,
  submitterType: 'USER',
  minTeamSize: 1,
  maxTeamSize: 1,
  resubmittable: true,
  createdAt: Date.now() - 3 * DAY,
  space: { id: SPACE_ID, name: '数据结构空间', admins: [] },
}

/** 申请通过时建好的那个项目。 */
const MY_PROJECT = { id: 'p-7', name: '红黑树' }

const APPROVED_ME = { hasParticipation: true, identities: [{ id: 11, type: 'USER', approved: 'APPROVED' }] }

function payload(task: Record<string, unknown> = {}, participation: Record<string, unknown> = {}) {
  return {
    task: { ...BASE_TASK, ...task },
    participation: { hasParticipation: false, identities: [], ...participation },
  }
}

const stub = { render: () => null }

function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/spaces/:spaceId/tasks', name: 'SpacesDetailTasksList', component: stub },
      {
        path: '/spaces/:spaceId/tasks/:taskId',
        component: TaskDetail,
        children: [
          { path: '', name: 'TasksDetail', component: stub },
          { path: 'submissions', name: 'TasksSubmissions', component: stub },
          // 交作业是真表单：交上之后外框（我的进度、页签上的版本号）跟不跟得上，要它来量。
          { path: 'submit', name: 'TasksSubmit', component: TaskSubmit },
          // 领取者也是真页签：出题人在这里批了领取、判了一版，页头和我的进度跟不跟得上，要它来量。
          { path: 'participants', name: 'TasksParticipants', component: TaskRoster },
          { path: 'insights', name: 'TasksInsights', component: stub },
          { path: 'versions', name: 'TasksVersions', component: stub },
        ],
      },
      { path: '/spaces/:spaceId/tasks/:taskId/edit', name: 'TasksEdit', component: stub },
      { path: '/projects/:projectId', name: 'project', component: stub },
      { path: '/teams', name: 'HomeTeamsMine', component: stub },
    ],
  })
}

async function mount(
  task: Record<string, unknown> = {},
  participation: Record<string, unknown> = {},
  path: string = BASE
) {
  taskDetail.mockImplementation(async () => payload(task, participation))
  const router = makeRouter()
  await router.push(path)
  await router.isReady()
  const utils = render(
    { template: '<router-view />' },
    {
      global: {
        plugins: [createVuetify({ components, directives }), router, createPinia(), i18n],
        // 对话框原地摊开：jsdom 没有 visualViewport，浮层一挂就抛；开着的时候里面的东西照常画。
        stubs: {
          VDialog: {
            props: ['modelValue'],
            template: '<div v-if="modelValue"><slot /></div>',
          },
        },
      },
    }
  )
  await waitFor(() => expect(utils.container.querySelector('h1')?.textContent).toContain('把红黑树插一遍'))
  return { ...utils, router }
}

const t = (key: string) => i18n.global.t(key)

function claimButton(container: Element) {
  return container.querySelector<HTMLButtonElement>('[data-testid="task-claim"]')
}

function hrefs(container: Element): string[] {
  return Array.from(container.querySelectorAll('a')).map((a) => a.getAttribute('href') ?? '')
}

/** 字正好是这一句的那颗按钮：领取者页签上的筛选也是按钮（「待批准领取」「待评审」），按包含找会找错。 */
function buttonNamed(scope: Element, text: string): HTMLButtonElement | null {
  return Array.from(scope.querySelectorAll('button')).find((b) => b.textContent?.trim() === text) ?? null
}

function buttonWith(scope: Element, text: string): HTMLButtonElement | null {
  return Array.from(scope.querySelectorAll('button')).find((b) => b.textContent?.includes(text)) ?? null
}

/** 题目名旁边那一枚：题目自己的状态。 */
function titleState(container: Element): string {
  return container.querySelector('[data-testid="task-state"]')?.textContent?.trim() ?? ''
}

/** 右栏「我的进度」里我这一份的状态。 */
function myStatus(container: Element): string {
  return container.querySelector('[data-testid="my-status"]')?.textContent?.trim() ?? ''
}

/** 字样正好是这一句的元素（不含子元素里的字）。 */
function textsExactly(container: Element, text: string): Element[] {
  return Array.from(container.querySelectorAll('*')).filter(
    (el) => el.children.length === 0 && el.textContent?.trim() === text
  )
}

describe('题目详情', () => {
  beforeEach(() => {
    setLocale('zh-CN')
    setActivePinia(createPinia())
    // 默认是「路人」：非出题人、非管理员。
    AccountService.user = null
    listSubmissions.mockImplementation(async () => ({ submissions: [], page: {} }))
    getParticipants.mockImplementation(async () => ({ participants: [] }))
    getSubmissionQueue.mockImplementation(async () => ({ submissions: [] }))
  })

  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('审过了、没截止、没满：领取按钮点得动，点了走领取那条路', async () => {
    // 申请比名额多，但通过的还没到上限：还能申请。
    const { container } = await mount({ participants: { total: 7, approved: 1, examples: [] }, participantLimit: 5 })
    const events = useEvents()
    const joined = vi.fn()
    events.on('join-clicked', joined)

    const btn = claimButton(container)!
    expect(btn.disabled).toBe(false)
    await fireEvent.click(btn)
    expect(joined).toHaveBeenCalled()
  })

  it('领取的请求还在路上：领取按钮点不动，免得再领一次', async () => {
    AccountService.user = { id: 5, username: 'stu' } as never
    let answer: (v: unknown) => void = () => {}
    join.mockImplementation(() => new Promise((resolve) => (answer = resolve)))
    const { container } = await mount({ startMode: 'APPLY' })

    useEvents().emit('submit-verify', { phone: '13800000000' })
    await waitFor(() => expect(join).toHaveBeenCalled())
    expect(claimButton(container)?.disabled).toBe(true)

    answer({ participant: { id: 11 }, project: null })
    await waitFor(() => expect(claimButton(container)?.disabled).toBe(false))
  })

  it.each([
    ['题目还在审', { approved: 'NONE' }, {}],
    ['题目被驳回', { approved: 'DISAPPROVED' }, {}],
    ['已截止', { deadline: Date.now() - DAY }, {}],
    ['还没开始', { registrationStartAt: Date.now() + DAY }, {}],
    ['人数已满', { participants: { total: 3, approved: 3, examples: [] }, participantLimit: 3 }, {}],
  ])('%s：领取按钮点不动', async (_, task, participation) => {
    const { container } = await mount(task, participation)

    expect(claimButton(container)?.disabled).toBe(true)
  })

  it.each([
    ['直接开始', 'DIRECT'],
    ['申请制', 'APPLY'],
  ])('%s的题人数已满：按钮写「人数已满」，点不动', async (_, startMode) => {
    const { container } = await mount({
      startMode,
      participants: { total: 4, approved: 3, examples: [] },
      participantLimit: 3,
    })

    expect(claimButton(container)?.textContent).toContain(t('tasks.page.state.full'))
    expect(claimButton(container)?.disabled).toBe(true)
  })

  it.each([
    ['还在等批', 'NONE', 'tasks.page.mine.pending'],
    ['被拒了', 'DISAPPROVED', 'tasks.page.mine.rejected'],
  ])('我的申请%s：按钮是灰的、写明这一份走到哪了，页头没有开始、继续或交作业', async (_, approved, said) => {
    const { container } = await mount(
      { startMode: 'APPLY', joined: approved === 'NONE', submittable: false },
      { hasParticipation: true, identities: [{ id: 11, type: 'USER', approved }] }
    )

    expect(claimButton(container)?.textContent).toContain(t(said))
    expect(claimButton(container)?.disabled).toBe(true)
    // 题目名旁边说的是题目，对谁都一样。
    expect(titleState(container)).toBe(t('tasks.page.state.open'))
    expect(container.querySelector('[data-testid="task-continue"]')).toBeNull()
    expect(buttonWith(container, t('tasks.page.submit.first'))).toBeNull()
  })

  it.each([
    ['个人', { submitterType: 'USER' }, { id: 11, type: 'USER', approved: 'NONE' }],
    ['团队', { submitterType: 'TEAM' }, { id: 12, type: 'TEAM', approved: 'NONE', teamName: '红队' }],
  ])('%s领取还在等批：没有「提交作业」，按钮写明在等通过，也没有「我的提交」', async (_, task, identity) => {
    // 接口对等批的报名也回 `joined: true`，只有 `submittable` 是 false。
    const { container } = await mount(
      { ...task, joined: true, submittable: false },
      { hasParticipation: true, identities: [identity] }
    )

    expect(buttonWith(container, t('tasks.page.submit.first'))).toBeNull()
    expect(hrefs(container)).not.toContain(`${BASE}/submit`)
    expect(claimButton(container)?.textContent).toContain(t('tasks.page.mine.pending'))
    expect(hrefs(container)).not.toContain(`${BASE}/submissions`)
  })

  it.each([
    ['直接开始', 'DIRECT', 'tasks.page.claim.start'],
    ['申请制', 'APPLY', 'tasks.page.claim.claim'],
  ])('%s的题：按钮说点了会怎样', async (_, startMode, label) => {
    const { container } = await mount({ startMode })

    expect(claimButton(container)?.textContent).toContain(t(label))
    expect(claimButton(container)?.disabled).toBe(false)
  })

  // 题目名旁边说题目自己的状态，对谁都一样；我这一份的状态在右栏「我的进度」，按钮说我现在能做什么
  // （Zhifei 2026-10-26）。手上有领取的人只看自己的提交截止：没到就能开始、接着做和交。
  const approvedMe = (mine: number) => ({
    hasParticipation: true,
    identities: [{ id: 11, type: 'USER', approved: 'APPROVED', deadline: mine }],
  })

  it('申请制的题过了申请截止才通过：标题写「申请已截止」，我在自己的截止之前照样能开始做', async () => {
    const mine = Date.now() + 5 * DAY
    const { container } = await mount(
      {
        startMode: 'APPLY',
        joined: true,
        submittable: true,
        myProject: null,
        deadline: Date.now() - DAY,
        userDeadline: mine,
      },
      approvedMe(mine)
    )

    expect(titleState(container)).toBe(t('tasks.page.state.applyClosed'))
    expect(claimButton(container)?.textContent).toContain(t('tasks.page.claim.start'))
    expect(claimButton(container)?.disabled).toBe(false)
    expect(myStatus(container)).toBe(t('tasks.side.canStart'))
    expect(textsExactly(container, t('tasks.side.deadlineApply'))).toHaveLength(1)
  })

  it('直接开始的题截止了、出题人把我的截止改到之后：标题写「已截止」，我照样能开始做', async () => {
    const mine = Date.now() + 5 * DAY
    const { container } = await mount(
      {
        startMode: 'DIRECT',
        joined: true,
        submittable: true,
        myProject: null,
        deadline: Date.now() - DAY,
        userDeadline: mine,
      },
      approvedMe(mine)
    )

    expect(titleState(container)).toBe(t('tasks.page.state.closed'))
    expect(claimButton(container)?.textContent).toContain(t('tasks.page.claim.start'))
    expect(claimButton(container)?.disabled).toBe(false)
    expect(myStatus(container)).toBe(t('tasks.side.canStart'))
    expect(textsExactly(container, t('tasks.side.deadline'))).toHaveLength(1)
    expect(textsExactly(container, t('tasks.side.deadlineApply'))).toHaveLength(0)
  })

  it.each([
    ['题目还在收申请', Date.now() + 7 * DAY, 'tasks.page.state.open'],
    ['申请截止也过了', Date.now() - 2 * DAY, 'tasks.page.state.applyClosed'],
  ])(
    '通过了还没开始、我自己的截止过了、%s：标题照旧说题目，按钮是灰的「已过期」，我的进度写「已过期」',
    async (_, deadline, title) => {
      const mine = Date.now() - DAY
      const { container } = await mount(
        { startMode: 'APPLY', joined: true, submittable: true, myProject: null, deadline, userDeadline: mine },
        approvedMe(mine)
      )

      expect(titleState(container)).toBe(t(title))
      expect(claimButton(container)?.textContent).toContain(t('tasks.page.claim.expired'))
      expect(claimButton(container)?.disabled).toBe(true)
      expect(myStatus(container)).toBe(t('tasks.side.expired'))
      expect(textsExactly(container, t('tasks.page.mine.doing'))).toHaveLength(0)
    }
  )

  it('开始做了、我自己的截止过了：照样能「继续做」进项目，我的进度写「已过期」，没有「提交作业」', async () => {
    const mine = Date.now() - DAY
    const { container } = await mount(
      {
        startMode: 'APPLY',
        joined: true,
        submittable: true,
        myProject: MY_PROJECT,
        deadline: Date.now() - 2 * DAY,
        userDeadline: mine,
      },
      approvedMe(mine)
    )

    expect(titleState(container)).toBe(t('tasks.page.state.applyClosed'))
    expect(container.querySelector('[data-testid="task-continue"]')).not.toBeNull()
    expect(myStatus(container)).toBe(t('tasks.side.expired'))
    expect(hrefs(container)).not.toContain(`${BASE}/submit`)
  })

  it('没有领取的人：申请截止过了的申请制题，标题和按钮都写「申请已截止」', async () => {
    const { container } = await mount({ startMode: 'APPLY', deadline: Date.now() - DAY })

    expect(titleState(container)).toBe(t('tasks.page.state.applyClosed'))
    expect(claimButton(container)?.textContent).toContain(t('tasks.page.state.applyClosed'))
    expect(claimButton(container)?.disabled).toBe(true)
    expect(container.querySelector('[data-testid="my-status"]')).toBeNull()
  })

  it('没有领取的人：截止了的直接开始题，标题和按钮都写「已截止」', async () => {
    const { container } = await mount({ startMode: 'DIRECT', deadline: Date.now() - DAY })

    expect(titleState(container)).toBe(t('tasks.page.state.closed'))
    expect(claimButton(container)?.textContent).toContain(t('tasks.page.state.closed'))
    expect(claimButton(container)?.disabled).toBe(true)
  })

  it('我的申请通过了：主操作是「继续做」，打开从这道题来的那个项目', async () => {
    const { container } = await mount(
      { joined: true, submittable: true, myProject: { id: 'p-7', name: '红黑树' } },
      APPROVED_ME
    )

    const go = container.querySelector('[data-testid="task-continue"]')
    expect(go?.textContent).toContain(t('tasks.page.claim.continue'))
    expect(go?.getAttribute('href')).toBe('/projects/p-7')
    expect(claimButton(container)).toBeNull()
    expect(myStatus(container)).toBe(t('tasks.page.mine.doing'))
  })

  it('申请通过了还没有项目：「开始做这道题」先问一遍（导师在这时同意），按了「开始做」才建项目并进去', async () => {
    join.mockResolvedValue({ participant: { id: 11 }, project: { id: 'p-9', name: '红黑树' } })
    const { container, router } = await mount(
      {
        startMode: 'APPLY',
        joined: true,
        submittable: true,
        myProject: null,
        mentors: [{ handle: 'cai', nickname: '蔡老师' }],
      },
      APPROVED_ME
    )
    const events = useEvents()
    const asked = vi.fn()
    events.on('start-dialog-open', asked)

    const btn = claimButton(container)!
    expect(btn.disabled).toBe(false)
    expect(btn.textContent).toContain(t('tasks.page.claim.start'))
    await fireEvent.click(btn)

    expect(asked).toHaveBeenCalledWith(true)
    expect(join).not.toHaveBeenCalled()
    events.emit('start-confirmed', undefined)
    await waitFor(() => expect(router.currentRoute.value.fullPath).toBe('/projects/p-9'))
    expect(join).toHaveBeenCalledWith(TASK_ID, { agreeMentors: true }, undefined)
  })

  it('批过之后：有「提交作业」', async () => {
    const { container } = await mount({ joined: true, submittable: true, myProject: MY_PROJECT }, APPROVED_ME)

    await waitFor(() => expect(hrefs(container)).toContain(`${BASE}/submit`))
    expect(claimButton(container)).toBeNull()
  })

  it('上限 0 是「不限」：人再多也领得动', async () => {
    const { container } = await mount({ participants: { total: 30, approved: 30, examples: [] }, participantLimit: 0 })

    expect(claimButton(container)?.disabled).toBe(false)
  })

  it('领了之后：没有领取按钮，主操作是去交作业，多出「我的提交」', async () => {
    const { container } = await mount({ myProject: MY_PROJECT }, APPROVED_ME)

    expect(claimButton(container)).toBeNull()
    await waitFor(() => expect(hrefs(container)).toContain(`${BASE}/submit`))
    expect(hrefs(container)).toContain(`${BASE}/submissions`)
  })

  it('只能交一次、而且已经交过：不再给交作业的入口', async () => {
    listSubmissions.mockImplementation(async () => ({
      submissions: [{ id: 88, version: 1, review: { reviewed: false } }],
      page: {},
    }))
    const { container } = await mount({ resubmittable: false }, APPROVED_ME)

    await waitFor(() => expect(listSubmissions).toHaveBeenCalled())
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(hrefs(container)).not.toContain(`${BASE}/submit`)
  })

  // 交不了的领取不给「提交作业」：服务端过了自己的截止、或题目对他截止了都不收（canStillAct）。
  it.each([
    ['我自己的截止过了', { startMode: 'APPLY', userDeadline: Date.now() - DAY }, false],
    [
      '直接开始的题截止了、我的截止还没到',
      { startMode: 'DIRECT', deadline: Date.now() - DAY, userDeadline: Date.now() + DAY },
      true,
    ],
  ])('%s：交作业的入口在不在', async (_, task, offered) => {
    const { container } = await mount({ joined: true, submittable: true, myProject: MY_PROJECT, ...task }, APPROVED_ME)

    await waitFor(() => expect(hrefs(container)).toContain(`${BASE}/submissions`))
    expect(hrefs(container).includes(`${BASE}/submit`)).toBe(offered)
  })

  it('题目已结束：不再给交作业的入口', async () => {
    const { container } = await mount({ endedAt: Date.now() - DAY }, APPROVED_ME)

    await waitFor(() => expect(listSubmissions).toHaveBeenCalled())
    expect(hrefs(container)).not.toContain(`${BASE}/submit`)
  })

  it('我的进度按我那一份最新一版提交与它的评审算', async () => {
    listSubmissions.mockImplementation(async () => ({
      submissions: [{ id: 88, version: 3, review: { reviewed: true, detail: { accepted: true } } }],
      page: {},
    }))
    const { container } = await mount({}, APPROVED_ME)

    expect(listSubmissions).toHaveBeenCalledWith(TASK_ID, 11, {
      pageSize: 1,
      sort_by: 'createdAt',
      sort_order: 'desc',
      queryReview: true,
    })
    await waitFor(() => expect(container.textContent).toContain(i18n.global.t('tasks.side.versionPassed', { n: 3 })))
  })

  it('交上一版之后，我的进度和「我的提交」上的版本号当场跟上，不用刷新', async () => {
    let versions: { id: number; version: number; review: { reviewed: boolean } }[] = []
    listSubmissions.mockImplementation(async () => ({ submissions: versions, page: {} }))
    createSubmission.mockImplementation(async () => {
      versions = [{ id: 90, version: 1, review: { reviewed: false } }]
      return {}
    })
    const { container, getByRole } = await mount(
      { submittable: true, submissionSchema: [{ type: 'TEXT', prompt: '成果说明' }] },
      { hasParticipation: true, identities: [{ id: 11, type: 'USER', approved: 'APPROVED', canSubmit: true }] },
      `${BASE}/submit`
    )
    await waitFor(() => expect(myStatus(container)).toBe(t('tasks.side.canStart')))

    await fireEvent.update(getByRole('textbox', { name: '成果说明' }), '旋转了三次')
    await fireEvent.submit(container.querySelector('form')!)

    await waitFor(() => expect(createSubmission).toHaveBeenCalledWith(TASK_ID, 11, [{ text: '旋转了三次' }], null))
    await waitFor(() => expect(container.textContent).toContain(i18n.global.t('tasks.side.versionPending', { n: 1 })))
    const mineTab = Array.from(container.querySelectorAll('a')).find((a) =>
      a.getAttribute('href')?.endsWith('/submissions')
    )
    expect(mineTab?.querySelector('.td__tab-count')?.textContent).toBe('1')
  })

  it('出题人在「领取者」里批了自己的领取：回到「说明」，页头已是「提交作业」，不用刷新', async () => {
    AccountService.user = { id: 1, nickname: '蔡松洋' } as never
    let approved = 'NONE'
    getParticipants.mockImplementation(async () => ({
      participants: [
        { id: 11, member: { id: 1, name: '蔡松洋', intro: '', avatarId: null }, createdAt: Date.now(), approved },
      ],
    }))
    updateParticipant.mockImplementation(async () => {
      approved = 'APPROVED'
      return {}
    })
    const { container, router } = await mount(
      { joined: true, submittable: false, participants: { total: 1, approved: 1, examples: [] } },
      { hasParticipation: true, identities: [{ id: 11, type: 'USER', approved: 'NONE' }] },
      `${BASE}/participants`
    )
    // 批准之后再问，接口说的就是批过的那一份。
    taskDetail.mockImplementation(async () =>
      payload(
        {
          joined: true,
          submittable: approved === 'APPROVED',
          // 批准时项目就建好了。
          myProject: approved === 'APPROVED' ? MY_PROJECT : null,
          participants: { total: 1, approved: 1, examples: [] },
        },
        { hasParticipation: true, identities: [{ id: 11, type: 'USER', approved }] }
      )
    )
    await waitFor(() => expect(buttonNamed(container, t('tasks.roster.approve'))).not.toBeNull())

    await fireEvent.click(buttonNamed(container, t('tasks.roster.approve'))!)
    await waitFor(() => expect(updateParticipant).toHaveBeenCalled())
    await router.push(BASE)

    await waitFor(() => expect(hrefs(container)).toContain(`${BASE}/submit`))
    expect(claimButton(container)).toBeNull()
    expect(container.textContent).not.toContain(t('tasks.page.claim.pending'))
    expect(myStatus(container)).toBe(t('tasks.page.mine.doing'))
  })

  it('出题人在「领取者」里判了自己那一版：回到「说明」，我的进度写的是判过的结果', async () => {
    AccountService.user = { id: 1, nickname: '蔡松洋' } as never
    let review: Record<string, unknown> = { reviewed: false }
    const version = () => ({
      id: 90,
      version: 1,
      participantId: 11,
      createdAt: Date.now(),
      content: [],
      submitter: { nickname: '蔡松洋' },
      review,
    })
    listSubmissions.mockImplementation(async () => ({
      submissions: [version()],
      page: { page_start: 0, page_size: 10, has_more: false, total: 1 },
    }))
    getParticipants.mockImplementation(async () => ({
      participants: [
        {
          id: 11,
          member: { id: 1, name: '蔡松洋', intro: '', avatarId: null },
          createdAt: Date.now(),
          approved: 'APPROVED',
        },
      ],
    }))
    getSubmissionQueue.mockImplementation(async () => ({ submissions: [version()] }))
    postSubmissionReview.mockImplementation(async () => {
      review = { reviewed: true, detail: { accepted: false, score: 0, comment: '' } }
      return {}
    })
    const { container, router } = await mount(
      { joined: true, submittable: true, participants: { total: 1, approved: 1, examples: [] } },
      APPROVED_ME
    )
    await waitFor(() => expect(container.textContent).toContain(i18n.global.t('tasks.side.versionPending', { n: 1 })))

    await router.push(`${BASE}/participants`)
    await waitFor(() => expect(buttonNamed(container, t('tasks.roster.review'))).not.toBeNull())
    await fireEvent.click(buttonNamed(container, t('tasks.roster.review'))!)
    const reject = await waitFor(() => {
      const radio = Array.from(container.querySelectorAll<HTMLInputElement>('input[type="radio"]')).find(
        (r) => r.value === 'false'
      )
      expect(radio).toBeTruthy()
      return radio!
    })
    reject.checked = true
    await fireEvent.input(reject)
    await fireEvent.change(reject)
    await fireEvent.click(buttonWith(container, t('tasks.submissionHistory.submit'))!)
    await waitFor(() => expect(postSubmissionReview).toHaveBeenCalled())
    await router.push(BASE)

    await waitFor(() => expect(container.textContent).toContain(i18n.global.t('tasks.side.versionFailed', { n: 1 })))
    expect(container.textContent).not.toContain(i18n.global.t('tasks.side.versionPending', { n: 1 }))
  })

  it('判完一份接着是下一位待评审的人，全判完就收起', async () => {
    AccountService.user = { id: 1, nickname: '蔡松洋' } as never
    const judged = new Set<number>()
    const people = [
      { id: 21, name: '周舟', createdAt: 2 },
      { id: 22, name: '许一', createdAt: 1 },
    ]
    const version = (participantId: number) => ({
      id: participantId * 10,
      version: 1,
      participantId,
      createdAt: Date.now(),
      content: [],
      submitter: { nickname: '' },
      review: judged.has(participantId)
        ? { reviewed: true, detail: { accepted: false, score: 0, comment: '' } }
        : { reviewed: false },
    })
    listSubmissions.mockImplementation(async (_task: number, participantId: number) => ({
      submissions: [version(participantId)],
      page: { page_start: 0, page_size: 10, has_more: false, total: 1 },
    }))
    getParticipants.mockImplementation(async () => ({
      participants: people.map((p) => ({
        id: p.id,
        member: { id: p.id, name: p.name, intro: '', avatarId: null },
        createdAt: p.createdAt,
        approved: 'APPROVED',
      })),
    }))
    getSubmissionQueue.mockImplementation(async () => ({ submissions: people.map((p) => version(p.id)) }))
    postSubmissionReview.mockImplementation(async (_task: number, participantId: number) => {
      judged.add(participantId)
      return {}
    })
    const { container, router } = await mount({ participants: { total: 2, approved: 2, examples: [] } })
    await router.push(`${BASE}/participants`)
    await waitFor(() => expect(buttonNamed(container, t('tasks.roster.review'))).not.toBeNull())
    await fireEvent.click(buttonNamed(container, t('tasks.roster.review'))!)

    const titleOf = (name: string) => i18n.global.t('tasks.page.reviewTitle', { name })
    async function rejectNow(name: string) {
      await waitFor(() => expect(container.textContent).toContain(titleOf(name)))
      const radio = await waitFor(() => {
        const found = container.querySelector<HTMLInputElement>('input[type="radio"][value="false"]')
        expect(found).toBeTruthy()
        return found!
      })
      radio.checked = true
      await fireEvent.input(radio)
      await fireEvent.change(radio)
      await fireEvent.click(buttonNamed(container, t('tasks.submissionHistory.submit'))!)
    }
    await rejectNow('周舟')
    await rejectNow('许一')

    await waitFor(() => expect([...judged]).toEqual([21, 22]))
    await waitFor(() => expect(container.querySelector('input[type="radio"]')).toBeNull())
  })

  it('不是出题人：领取者和数据两个页签都没有，名单接口也不问', async () => {
    const { container } = await mount({ participants: { total: 3, approved: 3, examples: [] } })

    expect(getParticipants).not.toHaveBeenCalled()
    expect(hrefs(container)).not.toContain(`${BASE}/participants`)
    expect(hrefs(container)).not.toContain(`${BASE}/insights`)
  })

  it('看得见这道题的人都有「历史版本」页签，不必是出题人', async () => {
    const { container } = await mount()

    const tab = [...container.querySelectorAll('a')].find((a) => a.getAttribute('href') === `${BASE}/versions`)
    expect(tab?.textContent?.trim()).toBe('历史版本')
  })

  it('出题人：领取者和数据两个页签都在', async () => {
    AccountService.user = { id: 1, nickname: '蔡松洋' } as never
    const { container } = await mount()

    expect(hrefs(container)).toContain(`${BASE}/participants`)
    expect(hrefs(container)).toContain(`${BASE}/insights`)
  })

  it('出题人：「参与者」页签上的数只算申请通过的，等批的不算', async () => {
    AccountService.user = { id: 1, nickname: '蔡松洋' } as never
    const { container } = await mount({ participants: { total: 4, approved: 1, examples: [] } })

    const roster = [...container.querySelectorAll('a')].find((a) =>
      a.getAttribute('href')?.endsWith(`${BASE}/participants`)
    )
    expect(roster?.textContent?.trim()).toBe(`${t('tasks.page.tabs.roster')}1`)
  })

  it('没领这道题：右栏不列从它来的项目', async () => {
    const { container } = await mount({ myProject: { id: 'p-1', name: '红黑树小组的项目' } })

    expect(container.querySelectorAll('.ts .ts__project')).toHaveLength(0)
  })

  it('领了这道题：「我的进度」只列我这一份开出来的项目，点得进去，没有第二条新建项目的路', async () => {
    const { container } = await mount({ myProject: { id: 'p-1', name: '红黑树小组的项目' } }, APPROVED_ME)

    // 只此一个：这道题别人开的项目（名字也都是题目名）不出现在我的进度里。
    const links = await waitFor(() => {
      const found = [...container.querySelectorAll<HTMLAnchorElement>('.ts .ts__project')]
      expect(found).toHaveLength(1)
      return found
    })
    expect(links[0].getAttribute('href')).toBe('/projects/p-1')
    expect(links[0].textContent?.trim()).toBe('红黑树小组的项目')
    expect(container.querySelector('.ts')!.textContent).not.toContain('新建项目')
  })

  it('报名还在等批：「我的进度」不列项目', async () => {
    const { container } = await mount(
      { myProject: { id: 'p-1', name: '红黑树小组的项目' } },
      { hasParticipation: true, identities: [{ id: 11, type: 'USER', approved: 'NONE' }] }
    )

    expect(container.querySelectorAll('.ts .ts__project')).toHaveLength(0)
  })

  it.each([
    ['DIRECT', '这道题还没开放'],
    ['APPLY', '还没到申请时间'],
  ])('%s 的题还没开放：领不了的原因按开始方式说', async (startMode, said) => {
    const { container } = await mount({
      startMode,
      participationEligibility: {
        user: { eligible: false, reasons: [{ code: 'REGISTRATION_NOT_STARTED', message: 'not yet' }] },
      },
    })

    expect(container.textContent).toContain(said)
  })

  it('领不了的原因说中文：认得出的按原因说，认不出的给一句通用的，不露后端的英文', async () => {
    const { container } = await mount({
      participationEligibility: {
        user: { eligible: false, reasons: [{ code: 'TASK_NOT_APPROVED', message: 'Task is not approved yet.' }] },
      },
    })
    expect(container.textContent).not.toContain('Task is not approved yet.')
    expect(container.textContent).toContain(t('tasks.eligibility.TASK_NOT_APPROVED'))

    cleanup()
    const other = await mount({
      participationEligibility: {
        user: { eligible: false, reasons: [{ code: 'SOMETHING_NEW', message: 'Something new happened.' }] },
      },
    })
    expect(other.container.textContent).not.toContain('Something new happened.')
    expect(other.container.textContent).toContain(t('tasks.eligibility.unknown'))
  })

  it('我的进度写的是我这份报名自己的截止，按我的钟点到分钟；题目的截止不顶替它', async () => {
    // 本地时间造出来的时刻：不管测试机在哪个时区，这一刻在本地都是 10 月 24 日 16:05。
    const mine = new Date(2030, 9, 24, 16, 5).getTime()
    const closes = new Date(2030, 9, 26, 9, 0).getTime()
    const { container } = await mount(
      { deadline: closes, userDeadline: closes },
      { hasParticipation: true, identities: [{ id: 11, type: 'USER', approved: 'APPROVED', deadline: mine }] }
    )

    const line = container.querySelector('[data-testid="my-deadline"]')
    expect(line?.textContent).toContain('10月24日 16:05')
    expect(line?.textContent).not.toContain('10月26日')
    expect(line?.textContent).toContain(
      i18n.global.t('tasks.side.daysLeft', { n: dayjs(mine).startOf('day').diff(dayjs().startOf('day'), 'day') })
    )
  })

  it('还在等批准的报名没有自己的截止，不写那一行', async () => {
    const { container } = await mount(
      { deadline: new Date(2030, 9, 26, 9, 0).getTime() },
      { hasParticipation: true, identities: [{ id: 11, type: 'USER', approved: 'NONE', deadline: null }] }
    )
    expect(container.querySelector('[data-testid="my-deadline"]')).toBeNull()
  })

  it('提交期限按天说：老数据里存的毫秒也换成天', async () => {
    const { container } = await mount({ defaultDeadline: 14 * DAY })
    expect(container.textContent).toContain(i18n.global.t('tasks.side.periodValue', { n: 14 }))

    cleanup()
    const days = await mount({ defaultDeadline: 30 })
    expect(days.container.textContent).toContain(i18n.global.t('tasks.side.periodValue', { n: 30 }))
  })

  it('题目信息里的难度星，每颗只有一个名字「难度 N / 5」，不念两遍', async () => {
    const { getByRole, queryAllByRole } = await mount({ rank: 2 })

    for (const n of [1, 2, 3, 4, 5]) expect(getByRole('radio', { name: `难度 ${n} / 5` })).toBeTruthy()
    expect(queryAllByRole('radio', { name: /难度.*难度/ })).toHaveLength(0)
    expect(queryAllByRole('button', { name: /难度/ })).toHaveLength(0)
  })

  it('我自己的截止过了 21 小时：我的进度不说「今天截止」，和交作业表单一样说已经截止', async () => {
    const { container } = await mount(
      { submittable: true, submissionSchema: [{ type: 'TEXT', prompt: '成果说明' }] },
      {
        hasParticipation: true,
        identities: [
          { id: 11, type: 'USER', approved: 'APPROVED', canSubmit: true, deadline: Date.now() - 21 * 3_600_000 },
        ],
      },
      `${BASE}/submit`
    )

    await waitFor(() => expect(container.querySelector('.expired-text')?.textContent).toBe(t('shell.countdown.closed')))
    const line = container.querySelector('[data-testid="my-deadline"]')?.textContent ?? ''
    expect(line).not.toContain(t('tasks.side.dueToday'))
    expect([t('tasks.side.closed'), i18n.global.t('tasks.side.overdue', { n: 1 })].some((s) => line.includes(s))).toBe(
      true
    )
  })
})
