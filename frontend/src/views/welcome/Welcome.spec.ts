// 新手引导：第一问记下身份，第二问介绍「新手题」空间里的四道题、按身份标一道推荐，
// 点「去新手题空间」就进那个空间，人自己挑题去领；这一步不建项目。跳过引导的人进一个以
// 名字命名的项目。称呼用账号上的昵称，不再问。
import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { fireEvent, render } from '@testing-library/vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/http'
import i18n, { setLocale } from '@/i18n'

const finishOnboarding = vi.fn()
vi.mock('@/api', () => ({ finishOnboarding: (a: unknown) => finishOnboarding(a) }))
const spacesChanged = vi.fn()
vi.mock('@/api/spacesChanged', () => ({
  changesSpaces: (write: Promise<unknown>) => write.then((r) => (spacesChanged(), r)),
}))
vi.mock('@/query/projects', () => ({ refreshProjects: vi.fn().mockResolvedValue(undefined) }))
const replace = vi.fn()
const back = vi.fn()
const history = { state: {} as { back?: string | null } }
vi.mock('vue-router', () => ({
  useRouter: () => ({ replace, back, options: { history } }),
  RouterLink: { template: '<a><slot /></a>' },
}))
const account = vi.hoisted(() => ({
  user: {
    id: 1,
    username: 'lin',
    nickname: '林小满',
    onboarded_at: null,
    work_role: null,
    organization: null,
  } as Record<string, unknown>,
}))
vi.mock('@/services/account', () => ({ default: account }))

import Welcome from './Welcome.vue'

function mount(again = false) {
  return render(Welcome, {
    props: { again },
    global: {
      plugins: [createVuetify({ components, directives }), i18n],
      stubs: { 'router-link': { template: '<a><slot /></a>' } },
    },
  })
}

beforeEach(() => {
  setLocale('zh-CN')
  vi.clearAllMocks()
  account.user = { id: 1, username: 'lin', nickname: '林小满', onboarded_at: null, work_role: null, organization: null }
  finishOnboarding.mockResolvedValue({
    project_id: null,
    root_topic_id: null,
    space_id: 7,
    starters: { web: 41, slides: 42, lesson: 43, own: 44 },
    teammate: null,
  })
  history.state = {}
})

async function next(view: ReturnType<typeof mount>) {
  await fireEvent.click(view.getByRole('button', { name: '继续' }))
}

describe('新手引导', () => {
  it('sends the person to the starters space without making a project', async () => {
    const view = mount()
    await fireEvent.click(view.getByRole('button', { name: /上课、做课程项目/ }))
    await next(view)
    expect(view.getByRole('heading', { name: '去新手题空间领一道题' })).toBeTruthy()
    expect(finishOnboarding).not.toHaveBeenCalled()

    await fireEvent.click(view.getByRole('button', { name: '去新手题空间' }))
    await vi.waitFor(() => expect(replace).toHaveBeenCalled())
    expect(finishOnboarding.mock.calls[0][0]).toEqual({ work_role: 'student', organization: '', to_starters: true })
    expect(replace).toHaveBeenCalledWith({ name: 'SpacesDetail', params: { spaceId: '7' } })
    // 首页侧栏要重读空间：这个空间刚加进来。
    expect(spacesChanged).toHaveBeenCalled()
    expect(account.user.onboarded_at).toBeTruthy()
  })

  it('opens the starter the person clicks', async () => {
    const view = mount()
    await next(view)
    await fireEvent.click(view.getByRole('button', { name: /把学期总结做成汇报 PPT/ }))
    await vi.waitFor(() => expect(replace).toHaveBeenCalled())
    expect(finishOnboarding.mock.calls[0][0]).toMatchObject({ to_starters: true })
    expect(replace).toHaveBeenCalledWith({ name: 'TasksDetail', params: { spaceId: '7', taskId: '42' } })
  })

  it('introduces all four starters and marks the one for the role picked, first', async () => {
    const view = mount()
    await fireEvent.click(view.getByRole('button', { name: /上高中/ }))
    await next(view)
    const items = view.getAllByRole('listitem').map((li) => li.textContent ?? '')
    expect(items).toHaveLength(4)
    expect(items[0]).toContain('做一页互动讲题')
    expect(items[0]).toContain('推荐')
    expect(items[3]).toContain('自己写第一件事')
    expect(items.filter((text) => text.includes('推荐'))).toHaveLength(1)
  })

  it('recommends the slides starter to a teacher', async () => {
    const view = mount()
    await fireEvent.click(view.getByRole('button', { name: /教课、带学生/ }))
    await next(view)
    expect(view.getAllByRole('listitem')[0].textContent).toContain('把学期总结做成汇报 PPT')
  })

  it('skipping the guide still makes a project and opens it', async () => {
    finishOnboarding.mockResolvedValue({ project_id: 'p1', root_topic_id: 'general', space_id: 7, teammate: '芝士' })
    const view = mount()
    await fireEvent.click(view.getByRole('button', { name: '跳过引导' }))
    await vi.waitFor(() => expect(replace).toHaveBeenCalled())
    expect(finishOnboarding.mock.calls[0][0]).toMatchObject({ project_name: '林小满的项目', intent: '' })
    expect(finishOnboarding.mock.calls[0][0].work_role).toBeUndefined()
    expect(replace).toHaveBeenCalledWith({ name: 'workspace-topic', params: { projectId: 'p1', topicId: 'general' } })
  })

  it('opened again from the help menu, keeps the earlier answers and offers no skipping', async () => {
    account.user = { ...account.user, onboarded_at: '2026-10-11T00:00:00Z', work_role: 'teacher' }
    const view = mount(true)
    expect(view.getByRole('button', { name: /教课、带学生/ }).getAttribute('aria-pressed')).toBe('true')
    expect(view.queryByRole('button', { name: '跳过引导' })).toBeNull()
    // 再看一遍的人没有项目要建：给的是「退出引导」，不是「跳过引导」。
    expect(view.getByRole('button', { name: '退出引导' })).toBeTruthy()
  })

  it('opened again from the help menu, can be left without making a project', async () => {
    account.user = { ...account.user, onboarded_at: '2026-10-11T00:00:00Z' }
    const view = mount(true)
    await fireEvent.click(view.getByRole('button', { name: '退出引导' }))
    expect(finishOnboarding).not.toHaveBeenCalled()
    expect(replace).toHaveBeenCalledWith({ name: 'HomeDefault' })
  })

  it('opened again from the help menu, leaves back to the page it came from', async () => {
    account.user = { ...account.user, onboarded_at: '2026-10-11T00:00:00Z' }
    history.state = { back: '/projects/p1/overview' }
    const view = mount(true)
    await next(view)
    await fireEvent.click(view.getByRole('button', { name: '退出引导' }))
    expect(back).toHaveBeenCalled()
    expect(replace).not.toHaveBeenCalled()
  })

  it('says why the project was not made and stays on the page', async () => {
    finishOnboarding.mockRejectedValue(new ApiError(504, '代码仓库服务响应超时', 'RepoTimeout'))
    const view = mount()
    await fireEvent.click(view.getByRole('button', { name: '跳过引导' }))
    expect(await view.findByRole('alert')).toBeTruthy()
    expect(view.getByRole('alert').textContent).toContain('代码仓库服务响应超时')
    expect(replace).not.toHaveBeenCalled()
  })
})
