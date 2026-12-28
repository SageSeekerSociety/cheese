import { ref } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { useTaskParticipation } from './useTaskParticipation'

import { ApiError } from '@/api/http'
import i18n from '@/i18n'
import { forgetComposerDraft, loadComposerDraft, saveComposerDraft } from '@/lib/composerDrafts'

const mocks = vi.hoisted(() => ({
  join: vi.fn(),
  push: vi.fn(),
  emit: vi.fn(),
  handlers: {} as Record<string, (value: number) => void>,
}))
vi.mock('@/api/taskBoard', () => ({ TaskBoardApi: { join: mocks.join } }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push: mocks.push }) }))
vi.mock('@/plugins/dialog', () => ({ useDialog: () => ({}) }))
vi.mock('@/services/account', () => ({ default: { user: { id: 11 } } }))
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }))
vi.mock('vuetify-sonner', () => ({ toast: toasts }))
vi.mock('../events', () => ({
  useEvents: () => ({
    on: (name: string, handler: (value: number) => void) => {
      mocks.handlers[name] = handler
    },
    emit: mocks.emit,
  }),
}))

function setup(submitterType: 'TEAM' | 'USER') {
  return useTaskParticipation({
    taskData: ref({ id: 7, submitterType }),
    loadTaskData: vi.fn(),
  } as unknown as Parameters<typeof useTaskParticipation>[0])
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.join.mockResolvedValue({ project: { id: 'shared-project' } })
})

describe('registration enters its workspace', () => {
  it('uses the selected team and enters the project returned by registration', async () => {
    const flow = setup('TEAM')
    mocks.handlers['select-team'](42)
    await flow.handleVerifyInfoSubmit({ email: 'student@example.test' })
    expect(mocks.join).toHaveBeenCalledWith(7, expect.objectContaining({ email: 'student@example.test' }), 42)
    expect(mocks.push).toHaveBeenCalledWith('/projects/shared-project')
  })

  it('requires a team instead of silently registering the person', async () => {
    const flow = setup('TEAM')
    await flow.handleVerifyInfoSubmit({})
    expect(mocks.join).not.toHaveBeenCalled()
    expect(mocks.emit).toHaveBeenCalledWith('team-selection-dialog-open', true)
  })

  it('opens an individual registration workspace', async () => {
    await setup('USER').handleVerifyInfoSubmit({})
    expect(mocks.join).toHaveBeenCalledWith(7, expect.any(Object))
    expect(mocks.push).toHaveBeenCalledWith('/projects/shared-project')
  })

  it.each([['USER'], ['TEAM']] as const)(
    'an application to a %s task that waits for approval stays on the task and says it was sent',
    async (submitterType) => {
      // 申请制: the project opens on approval, so the claim answers with none.
      mocks.join.mockResolvedValueOnce({ participant: { id: 3 }, project: null })
      const flow = setup(submitterType)
      if (submitterType === 'TEAM') mocks.handlers['select-team'](42)
      await flow.handleVerifyInfoSubmit({})
      expect(mocks.push).not.toHaveBeenCalled()
      expect(toasts.success).toHaveBeenCalledWith(i18n.global.t('tasks.participation.applied'))
    }
  )

  it('a new-user starter opens in its 综合 with the first request written to the teammate', async () => {
    forgetComposerDraft('room-1')
    mocks.join.mockResolvedValueOnce({
      project: { id: 'p1', root_topic_id: 'room-1', first_request: { teammate: '小芝', text: '先给我三行计划。' } },
    })
    await setup('USER').handleVerifyInfoSubmit({})
    expect(loadComposerDraft('room-1')?.draft).toBe('@小芝 先给我三行计划。')
    expect(mocks.push).toHaveBeenCalledWith({ name: 'workspace-topic', params: { projectId: 'p1', topicId: 'room-1' } })
  })

  it('a starter taken again leaves what the person already typed in the composer', async () => {
    saveComposerDraft('room-2', { draft: '我自己写的', reply: null, atts: [] })
    mocks.join.mockResolvedValueOnce({
      project: { id: 'p2', root_topic_id: 'room-2', first_request: { teammate: '芝士', text: '先给我三行计划。' } },
    })
    await setup('USER').handleVerifyInfoSubmit({})
    expect(loadComposerDraft('room-2')?.draft).toBe('我自己写的')
    forgetComposerDraft('room-2')
  })

  it('stays on the task when registration fails', async () => {
    mocks.join.mockRejectedValueOnce(new Error('Registration closed'))
    await setup('USER').handleVerifyInfoSubmit({})
    expect(mocks.push).not.toHaveBeenCalled()
  })

  it.each([['USER'], ['TEAM']] as const)(
    'says what the server said when the %s claim is being opened by another request',
    async (submitterType) => {
      // The server's sentence for `claimInProgress`, as the API client hands it on.
      const said = 'The project for this claim is being created. Try again in a moment'
      mocks.join.mockRejectedValueOnce(new ApiError(409, said, 'ClaimInProgressError', undefined, true))
      const flow = setup(submitterType)
      if (submitterType === 'TEAM') mocks.handlers['select-team'](42)
      await flow.handleVerifyInfoSubmit({})
      expect(mocks.emit).toHaveBeenCalledWith('join-state', { busy: false, error: said })
      expect(mocks.push).not.toHaveBeenCalled()
    }
  )
})

describe('which team takes part', () => {
  const eligible = { eligible: true }
  const not = { eligible: false, reasons: [] }
  const press = (teams: { id: number; eligibility: unknown }[]) => {
    useTaskParticipation({
      taskData: ref({
        id: 7,
        submitterType: 'TEAM',
        participationEligibility: { teams: teams.map(({ id, eligibility }) => ({ team: { id }, eligibility })) },
      }),
      loadTaskData: vi.fn(),
    } as unknown as Parameters<typeof useTaskParticipation>[0]).onJoinTaskClicked()
    return mocks.emit.mock.calls
  }

  it('goes straight on with the only team that can take part', () => {
    expect(
      press([
        { id: 4, eligibility: not },
        { id: 5, eligibility: eligible },
      ])
    ).toEqual([['select-team', 5]])
  })

  it.each([
    ['two teams can', [eligible, eligible]],
    ['no team can', [not]],
  ])('asks which one when %s', (_, eligibilities) => {
    expect(press(eligibilities.map((eligibility, i) => ({ id: i + 1, eligibility })))).toEqual([
      ['team-selection-dialog-open', true],
    ])
  })
})
