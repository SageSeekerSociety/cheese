import { ref } from 'vue'
import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/vue'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import Compute from './Compute.vue'

import { checkSandbox, listTeamDevices, renameMyDevice, unbindMyDevice } from '@/api'
import i18n, { setLocale } from '@/i18n'
import { teamDataInjectionKey } from '@/keys'

const { confirm } = vi.hoisted(() => ({ confirm: vi.fn() }))
vi.mock('@/api', () => ({
  checkSandbox: vi.fn(),
  listTeamDevices: vi.fn(),
  renameMyDevice: vi.fn(),
  unbindMyDevice: vi.fn(),
}))
vi.mock('@/lib/desktop', () => ({
  desktopBridge: () => null,
  requestConnecting: vi.fn(),
  deviceFlow: { stage: 'ask' },
}))
vi.mock('@/plugins/dialog', () => ({ useDialog: () => ({ confirm }) }))
const device = { device_id: 'team-computer', name: 'Lab computer', online: true, team_id: 7, screens: [] }
function mount() {
  return render(Compute, {
    global: {
      plugins: [createVuetify({ components, directives }), i18n],
      provide: { [teamDataInjectionKey as symbol]: ref({ id: 7, personal: false }) },
    },
  })
}
beforeEach(() => {
  // The rename dialog is a VOverlay, and happy-dom has no visualViewport to place it with.
  vi.stubGlobal('visualViewport', {
    width: 1024,
    height: 768,
    offsetLeft: 0,
    offsetTop: 0,
    addEventListener() {},
    removeEventListener() {},
  })
  vi.clearAllMocks()
  setLocale('zh-CN')
  vi.mocked(listTeamDevices).mockResolvedValue({ devices: [device], can_manage: true })
  confirm.mockReturnValue({ wait: async () => true })
  vi.mocked(checkSandbox).mockResolvedValue(null)
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('lets an admin rename a team device enrolled by any member', async () => {
  const view = mount()
  await fireEvent.click(await view.findByRole('button', { name: '重命名' }))
  const input = await screen.findByRole('textbox', { name: '设备名称' })
  await fireEvent.update(input, 'Team computer')
  await fireEvent.click(screen.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(renameMyDevice).toHaveBeenCalledWith('team-computer', 'Team computer'))
})

it('a failed rename says why in the dialog, and a retry that succeeds closes it', async () => {
  vi.mocked(renameMyDevice)
    .mockRejectedValueOnce(new Error('Name taken'))
    .mockResolvedValueOnce(undefined as never)
  const view = mount()
  await fireEvent.click(await view.findByRole('button', { name: '重命名' }))
  await fireEvent.update(await screen.findByRole('textbox', { name: '设备名称' }), 'Team computer')
  await fireEvent.click(screen.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(screen.getAllByText('Name taken').length).toBeGreaterThan(0))
  const dialog = screen.getByRole('textbox', { name: '设备名称' }).closest('.v-overlay__content')
  expect(dialog?.textContent).toContain('Name taken')
  await fireEvent.click(screen.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(screen.queryByRole('textbox', { name: '设备名称' })).toBeNull())
  expect(renameMyDevice).toHaveBeenCalledTimes(2)
})

it('a rename dialog opened after an earlier failure does not show that old error', async () => {
  vi.mocked(unbindMyDevice).mockRejectedValueOnce(new Error('Remove failed'))
  const view = mount()
  await fireEvent.click(await view.findByRole('button', { name: '移除' }))
  await waitFor(() => expect(view.getByText('Remove failed')).toBeTruthy())
  await fireEvent.click(view.getByRole('button', { name: '重命名' }))
  const dialog = (await screen.findByRole('textbox', { name: '设备名称' })).closest('.v-overlay__content')
  expect(dialog?.textContent).not.toContain('Remove failed')
})

it('closing the rename dialog without saving keeps the device name', async () => {
  const view = mount()
  await fireEvent.click(await view.findByRole('button', { name: '重命名' }))
  await fireEvent.update(await screen.findByRole('textbox', { name: '设备名称' }), 'Team computer')
  await fireEvent.click(screen.getByRole('button', { name: '取消' }))
  expect(renameMyDevice).not.toHaveBeenCalled()
})

it('cancelling removal leaves the enrollment working', async () => {
  confirm.mockReturnValue({ wait: async () => false })
  const view = mount()
  await fireEvent.click(await view.findByRole('button', { name: '移除' }))
  expect(confirm).toHaveBeenCalled()
  expect(unbindMyDevice).not.toHaveBeenCalled()
})

it('removes a device only after confirmation', async () => {
  const view = mount()
  await fireEvent.click(await view.findByRole('button', { name: '移除' }))
  await waitFor(() => expect(unbindMyDevice).toHaveBeenCalledWith('team-computer'))
})

it('members can see the team device but cannot change its enrollment', async () => {
  vi.mocked(listTeamDevices).mockResolvedValue({ devices: [device], can_manage: false })
  const view = mount()
  await view.findByText('Lab computer')
  expect(view.queryByRole('textbox')).toBeNull()
  expect(view.queryByRole('button', { name: '重命名' })).toBeNull()
  expect(view.queryByRole('button', { name: '移除' })).toBeNull()
  expect(view.queryByRole('button', { name: '添加设备' })).toBeNull()
})

// A machine says whether it can give a session a sandbox as it connects. After its owner runs
// `cheesehost sandbox allow`, opening the devices page has the server ask it again, as the
// command tells them, instead of the old answer standing until the connector reconnects (#5472).
it('opening the devices page has each online machine asked again whether it can give a sandbox', async () => {
  const away = { ...device, device_id: 'away-computer', name: 'Away computer', online: false }
  vi.mocked(listTeamDevices).mockResolvedValue({ devices: [device, away], can_manage: true })
  const view = mount()
  await view.findByText('Lab computer')
  await waitFor(() => expect(checkSandbox).toHaveBeenCalledWith('team-computer'))
  expect(checkSandbox).not.toHaveBeenCalledWith('away-computer')
})

it('a member who cannot manage the devices does not ask the machines', async () => {
  vi.mocked(listTeamDevices).mockResolvedValue({ devices: [device], can_manage: false })
  const view = mount()
  await view.findByText('Lab computer')
  expect(checkSandbox).not.toHaveBeenCalled()
})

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

it('a machine that cannot give a sandbox says why and what to run, and 重新检查 replaces the answer in place', async () => {
  vi.mocked(listTeamDevices).mockResolvedValue({ devices: [{ ...device, sandbox: refused }], can_manage: true })
  vi.mocked(checkSandbox)
    .mockResolvedValueOnce(refused)
    .mockResolvedValueOnce({ ...refused, isolates: true, reason: null, command: null })
  const view = mount()
  await view.findByText('沙箱不可用')
  expect(view.getByText(wholeText(refused.command))).toBeTruthy()
  expect(view.getByText(/系统的 AppArmor 策略阻止了启用沙箱模式/)).toBeTruthy()
  await waitFor(() => expect(checkSandbox).toHaveBeenCalledTimes(1))
  await fireEvent.click(view.getByRole('button', { name: '重新检查' }))
  await waitFor(() => expect(view.queryByText('沙箱不可用')).toBeNull())
  expect(view.queryByText(wholeText(refused.command))).toBeNull()
})

it('a Windows machine is told why, with no command to copy', async () => {
  const windows = { ...refused, reason: { key: 'sandboxNoneOnWindows', params: { system: 'win32' } }, command: null }
  vi.mocked(listTeamDevices).mockResolvedValue({ devices: [{ ...device, sandbox: windows }], can_manage: true })
  vi.mocked(checkSandbox).mockResolvedValue(windows)
  const view = mount()
  await view.findByText(/Windows 还不支持沙箱模式/)
  expect(view.queryByRole('button', { name: /复制命令/ })).toBeNull()
  expect(view.queryByRole('button', { name: '重新检查' })).toBeNull()
})

// The command runs in another terminal while this page waits: the machine it enrolls shows up here by itself.
it('with 接入设备 open, a machine enrolled elsewhere appears without a reload', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  const view = mount()
  await fireEvent.click(await view.findByRole('button', { name: '接入设备' }))
  vi.mocked(listTeamDevices).mockResolvedValue({
    devices: [device, { ...device, device_id: 'new', name: 'New laptop' }],
    can_manage: true,
  })
  await vi.advanceTimersByTimeAsync(6000)
  await view.findByText('New laptop')

  await fireEvent.click(view.getByRole('button', { name: '接入设备' }))
  vi.mocked(listTeamDevices).mockClear()
  await vi.advanceTimersByTimeAsync(30_000)
  expect(listTeamDevices).not.toHaveBeenCalled()
  vi.useRealTimers()
})
