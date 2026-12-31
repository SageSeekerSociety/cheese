/**
 * The approval page after「批准接入」: the machine connects and is asked whether it can give a
 * session a sandbox only after the approval, so the page reads its answer once there is one; a
 * machine that cannot shows why and what to run, and 重新检查 replaces the answer in place.
 */
import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { cleanup, fireEvent, render, waitFor } from '@testing-library/vue'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import ConnectView from './ConnectView.vue'

import { checkSandbox, connectDevice, listMyTeams, readSandbox } from '@/api'
import i18n, { setLocale } from '@/i18n'
import { rememberEnrollTeam } from '@/lib/enrollTeam'

vi.mock('vue-router', () => ({ useRoute: () => ({ query: { code: 'ABCD-1234' } }) }))
vi.mock('../api', () => ({
  authToken: () => 'token',
  listMyTeams: vi.fn(async () => [{ id: 7, handle: 'lab', name: '个人', personal: true }]),
  deviceProposedName: vi.fn(async () => ({ device_name: 'ubuntu-lab' })),
  connectDevice: vi.fn(),
  readSandbox: vi.fn(),
  checkSandbox: vi.fn(),
}))

const refused = {
  isolates: false,
  reason: { key: 'sandboxAppArmor', params: { user: 'alice', profile: 'team-7' } },
  command: 'sudo "$(command -v cheesehost)" --profile team-7 sandbox allow --user alice',
  checked_at: '2026-11-30T08:00:00Z',
}

/** The element whose whole text is `text`, however it is split into spans. */
function wholeText(text: string) {
  return (_: string, element: Element | null) =>
    element?.textContent?.trim() === text && ![...element.children].some((child) => child.textContent?.trim() === text)
}

function mount() {
  return render(ConnectView, {
    global: { plugins: [createVuetify({ components, directives }), i18n], stubs: { RouterLink: true } },
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  setLocale('zh-CN')
  vi.mocked(connectDevice).mockResolvedValue({ device_id: 'dev-1', device_name: 'ubuntu-lab', team_id: 7 })
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

async function approve(view: ReturnType<typeof mount>) {
  await fireEvent.click(await view.findByRole('button', { name: '批准接入' }))
  await view.findByText('设备「ubuntu-lab」已接入团队')
}

it('shows why the machine cannot give a sandbox once it has answered, and 重新检查 replaces the answer', async () => {
  vi.mocked(readSandbox).mockResolvedValueOnce(null).mockResolvedValue(refused)
  vi.mocked(checkSandbox).mockResolvedValue({ ...refused, isolates: true, reason: null, command: null })
  const view = mount()
  await approve(view)
  expect(view.queryByText('无法以沙箱模式使用这台设备')).toBeNull()

  await vi.advanceTimersByTimeAsync(6000)
  await view.findByText('无法以沙箱模式使用这台设备')
  expect(view.getByText(wholeText(refused.command))).toBeTruthy()
  expect(readSandbox).toHaveBeenCalledWith('dev-1')

  await fireEvent.click(view.getByRole('button', { name: '重新检查' }))
  await view.findByText('沙箱模式可用')
  expect(checkSandbox).toHaveBeenCalledWith('dev-1')
  expect(view.queryByText('无法以沙箱模式使用这台设备')).toBeNull()
})

it('stops reading once the page is left, even with a read on its way', async () => {
  let answer: (value: null) => void = () => {}
  vi.mocked(readSandbox).mockImplementation(() => new Promise((resolve) => (answer = resolve)))
  const view = mount()
  await approve(view)
  await vi.advanceTimersByTimeAsync(3500)
  expect(readSandbox).toHaveBeenCalledTimes(1)
  view.unmount()
  answer(null)
  await vi.advanceTimersByTimeAsync(30000)
  expect(readSandbox).toHaveBeenCalledTimes(1)
})

it('adds nothing when the machine can give a sandbox from the start', async () => {
  vi.mocked(readSandbox).mockResolvedValue({ ...refused, isolates: true, reason: null, command: null })
  const view = mount()
  await approve(view)
  await vi.advanceTimersByTimeAsync(4000)
  await waitFor(() => expect(readSandbox).toHaveBeenCalled())
  expect(view.queryByText('无法以沙箱模式使用这台设备')).toBeNull()
  expect(view.queryByText('沙箱模式可用')).toBeNull()
})

// The command is copied from one team's devices page and approved in the browser that opened it.
it('approves for the team whose devices page the command was just taken from', async () => {
  const mine = { id: 7, handle: 'me', name: '个人', personal: true }
  const lab = { id: 9, handle: 'lab', name: '课程小队', personal: false, role: 'OWNER' }
  vi.mocked(listMyTeams).mockResolvedValue([mine, lab] as never)
  rememberEnrollTeam(9)
  const view = mount()
  await waitFor(() => expect(view.getAllByText('课程小队').length).toBeGreaterThan(0))
  await fireEvent.click(await view.findByRole('button', { name: '批准接入' }))
  await waitFor(() => expect(connectDevice).toHaveBeenCalledWith('ABCD-1234', 'ubuntu-lab', 9))
  localStorage.clear()
})
