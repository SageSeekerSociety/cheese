// Closing the account from the security page: nothing is closed until the
// person has read what it stops, typed their own username and confirmed, and
// backing out closes nothing. A list that could not be read closes nothing,
// and a team that holds the closing says where to sort it out.
import { ref } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { cleanup, fireEvent, render, waitFor } from '@testing-library/vue'
import { createPinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import Security from './Security.vue'

import { ApiError } from '@/api/http'
import { UserApi } from '@/api/users'
import { setLocale } from '@/i18n'
import AccountService from '@/services/account'

vi.mock('@/api/users', () => ({
  UserApi: {
    get2FAStatus: vi.fn().mockResolvedValue({ enabled: false }),
    getUserPasskeys: vi.fn().mockResolvedValue({ passkeys: [] }),
    listSessions: vi.fn().mockResolvedValue({ sessions: [] }),
    closeAccount: vi.fn().mockResolvedValue({}),
    getClosePreview: vi.fn(),
  },
}))
vi.mock('@/api', () => ({
  listOAuthConnections: vi.fn().mockResolvedValue({ connections: [] }),
  deleteOAuthConnection: vi.fn(),
}))
vi.mock('@/services/account', () => ({
  currentUserId: ref(7),
  currentUserName: ref('ada'),
  default: { logout: vi.fn() },
}))
vi.mock('@/utils/sudo', () => ({
  SudoCancelledError: class SudoCancelledError extends Error {},
  withSudo: (_purpose: string, run: (ticket: string) => unknown) => run('ticket-1'),
}))
vi.mock('@/plugins/dialog', () => ({
  useDialog: () => ({ confirm: () => ({ wait: async () => true }) }),
}))
vi.mock('vuetify-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

async function renderPage() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/settings', component: Security },
      { path: '/', component: { template: '<div />' } },
    ],
  })
  await router.push('/settings')
  await router.isReady()
  const view = render(Security, {
    global: { plugins: [router, createPinia(), createVuetify({ components, directives })] },
  })
  return { view, router }
}

const NOTHING_HOLDS = { blocking_teams: [], model_connections: [], computers: [] }
const USERNAME_LABEL = 'Type your username ada to confirm'

async function openDialog(view: Awaited<ReturnType<typeof renderPage>>['view']) {
  await fireEvent.click(view.getByRole('button', { name: 'Close account' }))
  return waitFor(() => view.getByLabelText(USERNAME_LABEL))
}

const confirmButton = (view: Awaited<ReturnType<typeof renderPage>>['view']) =>
  view.getByRole('button', { name: 'Close for good' }) as HTMLButtonElement

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(UserApi.getClosePreview).mockResolvedValue(NOTHING_HOLDS)
  setLocale('en')
  vi.stubGlobal('visualViewport', new EventTarget())
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('closing the account', () => {
  it('cannot be confirmed until the username is typed', async () => {
    const { view } = await renderPage()
    const field = await openDialog(view)

    const confirm = () => view.getByRole('button', { name: 'Close for good' }) as HTMLButtonElement
    await fireEvent.update(field, 'someone-else')
    expect(confirm().disabled).toBe(true)
    await fireEvent.submit(field.closest('form')!)
    await fireEvent.update(field, 'ada')

    expect(confirm().disabled).toBe(false)
    expect(UserApi.closeAccount).not.toHaveBeenCalled()
  })

  it('backing out closes nothing', async () => {
    const { view } = await renderPage()
    const field = await openDialog(view)
    await fireEvent.update(field, 'ada')

    await fireEvent.click(view.getByRole('button', { name: 'Cancel' }))

    expect(UserApi.closeAccount).not.toHaveBeenCalled()
    expect(AccountService.logout).not.toHaveBeenCalled()
  })

  it('closes it once confirmed, and signs this tab out', async () => {
    const { view, router } = await renderPage()
    const field = await openDialog(view)
    await fireEvent.update(field, 'ada')

    await fireEvent.submit(field.closest('form')!)

    await waitFor(() => expect(UserApi.closeAccount).toHaveBeenCalledWith('ada', 'ticket-1'))
    await waitFor(() => expect(AccountService.logout).toHaveBeenCalled())
    await waitFor(() => expect(router.currentRoute.value.path).toBe('/'))
  })

  it('keeps a refusal in the dialog and signs nothing out', async () => {
    const refusal = 'This account is the only owner of “Lab”. Transfer ownership to another member before closing it'
    vi.mocked(UserApi.closeAccount).mockRejectedValueOnce(new ApiError(409, refusal, 'ConflictError'))
    const { view, router } = await renderPage()
    const field = await openDialog(view)
    await fireEvent.update(field, 'ada')

    await fireEvent.submit(field.closest('form')!)

    await waitFor(() => expect(view.getByText(refusal)).toBeTruthy())
    expect(view.getByLabelText(USERNAME_LABEL)).toBeTruthy()
    expect(AccountService.logout).not.toHaveBeenCalled()
    expect(router.currentRoute.value.path).toBe('/settings')
  })

  it('cannot be confirmed while what it stops could not be read', async () => {
    vi.mocked(UserApi.getClosePreview).mockRejectedValueOnce(new ApiError(500, 'boom', 'ServerError'))
    const { view } = await renderPage()
    await fireEvent.click(view.getByRole('button', { name: 'Close account' }))
    await waitFor(() => view.getByText("Couldn't read what closing would stop. Try again later"))

    expect(confirmButton(view).disabled).toBe(true)
    await fireEvent.click(confirmButton(view))
    expect(UserApi.closeAccount).not.toHaveBeenCalled()

    await fireEvent.click(view.getByRole('button', { name: 'Try again' }))
    const field = await waitFor(() => view.getByLabelText(USERNAME_LABEL))
    await fireEvent.update(field, 'ada')
    expect(confirmButton(view).disabled).toBe(false)
  })

  it('sends a team with other members to transfer, and an empty one to its invitations and join settings', async () => {
    vi.mocked(UserApi.getClosePreview).mockResolvedValueOnce({
      ...NOTHING_HOLDS,
      blocking_teams: [
        { id: 2, handle: 'data', name: 'Data', has_other_members: true, pending_invitations: 2, open_to_join: true },
        {
          id: 3,
          handle: 'btree',
          name: 'B-tree',
          has_other_members: false,
          pending_invitations: 1,
          open_to_join: true,
        },
      ],
    })
    const { view } = await renderPage()
    await fireEvent.click(view.getByRole('button', { name: 'Close account' }))
    await waitFor(() => view.getByText("Can't close your account yet"))

    const links = (team: number) =>
      [...document.querySelectorAll(`[data-team="${team}"] a`)].map((a) => [
        a.textContent?.trim(),
        a.getAttribute('href'),
      ])
    expect(links(2)).toEqual([['Transfer ownership', '/teams/data/leave']])
    expect(links(3)).toEqual([
      ['Withdraw invitations', '/teams/btree/members?tab=invitations'],
      ['Turn on “Joining needs approval”', '/teams/btree/members?tab=join'],
    ])
    expect(view.queryByLabelText(USERNAME_LABEL)).toBeNull()
    expect(view.queryByRole('button', { name: 'Close for good' })).toBeNull()
  })
})
