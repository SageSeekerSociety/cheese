import { defineComponent } from 'vue'
import { cleanup, render as renderComponent } from '@testing-library/vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  listMyJoinRequests: vi.fn(),
  listMyInvitations: vi.fn(),
  listProjects: vi.fn(),
  cancelMyJoinRequest: vi.fn(),
  acceptInvitation: vi.fn(),
  declineInvitation: vi.fn(),
  respondToInvitation: vi.fn(),
}))
vi.mock('@/api/teams', () => ({ TeamsApi: api }))
vi.mock('@/api', () => ({ listMyInvitations: api.listProjects, respondToInvitation: api.respondToInvitation }))
// 确认框里点了什么由这一格决定；拒绝之前先问。
const sure = vi.hoisted(() => ({ answer: true }))
vi.mock('@/plugins/dialog', () => ({ useDialog: () => ({ confirm: () => ({ wait: async () => sure.answer }) }) }))
vi.mock('vuetify-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

import Pending from './Pending.vue'

import { PENDING_INVITATIONS, PENDING_REQUESTS, PROJECT_INVITATIONS } from '@/views/demo/catalogScenesMisc3Fixtures'

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => {
    resolve = done
  })
  return { promise, resolve }
}
const flushPromises = () => new Promise<void>((resolve) => setTimeout(resolve, 0))
let state: Record<string, unknown>
let send: (event: string, ...args: unknown[]) => void
const Probe = defineComponent({
  props: [
    'myRequests',
    'myInvitations',
    'projectInvitations',
    'loadingMyRequests',
    'loadingMyInvitations',
    'loadingProjectInvitations',
    'failedMyRequests',
    'failedMyInvitations',
    'failedProjectInvitations',
    'myRequestsError',
    'myInvitationsError',
    'projectInvitationsError',
    'answering',
  ],
  setup(props, { emit }) {
    state = props
    send = emit
    return () => null
  },
})
function render() {
  renderComponent(Pending, { global: { stubs: { PendingView: Probe } } })
}
beforeEach(() => {
  sure.answer = true
  vi.resetAllMocks()
  api.listMyJoinRequests.mockResolvedValue({ requests: PENDING_REQUESTS })
  api.listMyInvitations.mockResolvedValue({ invitations: PENDING_INVITATIONS })
  api.listProjects.mockResolvedValue({ data: PROJECT_INVITATIONS })
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('申请与邀请容器', () => {
  it('初次读取按申请、团队邀请、项目邀请的顺序进行', async () => {
    const requests = deferred<{ requests: typeof PENDING_REQUESTS }>()
    const invitations = deferred<{ invitations: typeof PENDING_INVITATIONS }>()
    api.listMyJoinRequests.mockReturnValueOnce(requests.promise)
    api.listMyInvitations.mockReturnValueOnce(invitations.promise)
    render()
    await flushPromises()
    expect(state['loadingMyRequests']).toBe(true)
    expect(api.listMyInvitations).not.toHaveBeenCalled()
    expect(api.listProjects).not.toHaveBeenCalled()
    requests.resolve({ requests: PENDING_REQUESTS })
    await flushPromises()
    expect(state['myRequests']).toEqual(PENDING_REQUESTS)
    expect(state['loadingMyInvitations']).toBe(true)
    expect(api.listProjects).not.toHaveBeenCalled()
    invitations.resolve({ invitations: PENDING_INVITATIONS })
    await flushPromises()
    expect(api.listProjects).toHaveBeenCalledOnce()
  })

  it('一段失败不阻断后续读取，各段重试仅刷新自己的数据', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined)
    api.listMyJoinRequests.mockRejectedValueOnce(new Error('requests timeout'))
    render()
    await flushPromises()
    expect(state['failedMyRequests']).toBe(true)
    expect(state['myRequestsError']).toBe('requests timeout')
    expect(state['projectInvitations']).toEqual(PROJECT_INVITATIONS)
    send('retryRequests')
    await flushPromises()
    expect(state['failedMyRequests']).toBe(false)
    expect(api.listMyInvitations).toHaveBeenCalledOnce()
    send('retryInvitations')
    await flushPromises()
    expect(api.listMyInvitations).toHaveBeenCalledTimes(2)
    send('retryProjectInvitations')
    await flushPromises()
    expect(api.listProjects).toHaveBeenCalledTimes(2)
  })

  it('取消、接受与拒绝走各自接口，并重取对应团队列表', async () => {
    render()
    await flushPromises()
    send('cancelRequest', 1)
    await flushPromises()
    expect(api.cancelMyJoinRequest).toHaveBeenCalledWith(1)
    expect(api.listMyJoinRequests).toHaveBeenCalledTimes(2)
    send('acceptInvitation', 2)
    await flushPromises()
    send('declineInvitation', 3)
    await flushPromises()
    expect(api.acceptInvitation).toHaveBeenCalledWith(2)
    expect(api.declineInvitation).toHaveBeenCalledWith(3)
    expect(api.listMyInvitations).toHaveBeenCalledTimes(3)
  })

  it('拒绝邀请先问一句：没确认，团队和项目的邀请都还在', async () => {
    sure.answer = false
    render()
    await flushPromises()
    send('declineInvitation', PENDING_INVITATIONS[0].id)
    send('answerProjectInvitation', PROJECT_INVITATIONS[0], false)
    await flushPromises()
    expect(api.declineInvitation).not.toHaveBeenCalled()
    expect(api.respondToInvitation).not.toHaveBeenCalled()
  })

  it.each([true, false])('项目答复 %s 在答复和刷新期间保持 answering，并保留旧行', async (accept) => {
    const response = deferred<void>()
    const refresh = deferred<{ data: typeof PROJECT_INVITATIONS }>()
    render()
    await flushPromises()
    api.respondToInvitation.mockReturnValueOnce(response.promise)
    api.listProjects.mockReturnValueOnce(refresh.promise)
    send('answerProjectInvitation', PROJECT_INVITATIONS[0], accept)
    await flushPromises()
    expect(api.respondToInvitation).toHaveBeenCalledWith(PROJECT_INVITATIONS[0].id, accept)
    expect(state['answering']).toBe(PROJECT_INVITATIONS[0].id)
    response.resolve()
    await flushPromises()
    expect(state['loadingProjectInvitations']).toBe(true)
    expect(state['answering']).toBe(PROJECT_INVITATIONS[0].id)
    expect(state['projectInvitations']).toEqual(PROJECT_INVITATIONS)
    refresh.resolve({ data: [] })
    await flushPromises()
    expect(state['answering']).toBeNull()
    expect(state['projectInvitations']).toEqual([])
  })
})
