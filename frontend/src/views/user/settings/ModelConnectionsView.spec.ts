// 「模型连接」上人说得出的几条：每份连接收起时只是一行，点开才有它的操作，再点收起；
// 解除要先确认，取消了就什么也没发生，确认解除的是点开的那一份；电脑关着的那一份写明要哪台
// 电脑开机，照样能解除；检查没通过的那一份收起时就看得出，点开看得到原因；两类连接各自空着时各说各的；
// 自定义模型服务填齐了才交出去，交出去的就是选的设备和填的三样。
import type { AccountConnection, ModelConnection } from '@/types/modelConnections'

import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import ModelConnectionsView from '../../teams/detail/ModelsView.vue'

import { setLocale, t } from '@/i18n'

beforeEach(() => {
  setLocale('zh-CN')
  vi.stubGlobal('visualViewport', new EventTarget())
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

function connection(deviceId: string, extra: Partial<ModelConnection> = {}): ModelConnection {
  return {
    id: deviceId,
    can_manage: true,
    can_remove: false,
    owner_user_id: null,
    owner_name: null,
    allowed_models: ['sonnet', 'opus'],
    local_id: 'default',
    device_id: deviceId,
    device_name: deviceId,
    online: true,
    installed: true,
    logged_in: true,
    auth_method: 'claude.ai',
    subscription_type: 'max',
    name: null,
    checked_at: new Date().toISOString(),
    last_used_at: null,
    ...extra,
  }
}

function heldKey(id: string): AccountConnection {
  return {
    id,
    can_manage: true,
    can_remove: false,
    owner_user_id: null,
    owner_name: null,
    allowed_models: ['sonnet'],
    kind: 'api_key',
    name: null,
    key_last4: 'Q7zK',
    service_host: null,
    model: null,
    checked_at: new Date().toISOString(),
    check_error: null,
    created_at: new Date().toISOString(),
  }
}

function mount(connections: ModelConnection[], held: AccountConnection[] = []) {
  return render(ModelConnectionsView, {
    props: { loading: false, error: null, connections, held, busy: '', saved: 0 },
    global: { plugins: [createVuetify({ components, directives })] },
  })
}

function row(id: string): HTMLElement {
  return document.querySelector(`[data-connection="${id}"]`) as HTMLElement
}

/** 那一行的摘要：整行是一颗开合的按钮。 */
function summary(id: string): HTMLElement {
  return within(row(id)).getAllByRole('button')[0]
}

async function expand(id: string) {
  await fireEvent.click(summary(id))
}

const REMOVE = () => ({ name: t('account.modelConnections.remove') })

describe('ModelConnectionsView', () => {
  it('shows a connection as one line until it is opened, and closes it again', async () => {
    mount([connection('desk')])

    expect(summary('desk').getAttribute('aria-expanded')).toBe('false')
    expect(within(row('desk')).queryByRole('button', REMOVE())).toBeNull()

    await expand('desk')
    expect(summary('desk').getAttribute('aria-expanded')).toBe('true')
    for (const name of ['recheck', 'rename', 'remove']) {
      expect(within(row('desk')).getByRole('button', { name: t(`account.modelConnections.${name}`) })).toBeTruthy()
    }

    await expand('desk')
    expect(summary('desk').getAttribute('aria-expanded')).toBe('false')
    await waitFor(() => expect(within(row('desk')).queryByRole('button', REMOVE())).toBeNull())
  })

  it('names a subscription whose plan is not known without empty brackets (#5473)', () => {
    mount([connection('desk', { subscription_type: null }), connection('laptop', { subscription_type: 'max' })])
    expect(row('desk').textContent).toContain('Claude 订阅')
    expect(row('desk').textContent).not.toContain('（')
    expect(row('laptop').textContent).toContain('Claude 订阅（Max）')
  })

  it('opens only the line that was clicked', async () => {
    mount([connection('desk'), connection('laptop')])
    await expand('laptop')
    expect(within(row('laptop')).getByRole('button', REMOVE())).toBeTruthy()
    expect(within(row('desk')).queryByRole('button', REMOVE())).toBeNull()
  })

  it('removes only the selected login when two logins share a computer', async () => {
    const view = mount([connection('login-a', { device_id: 'desk' }), connection('login-b', { device_id: 'desk' })])
    await expand('login-a')
    await fireEvent.click(within(row('login-a')).getByRole('button', REMOVE()))
    const dialog = await screen.findByRole('alertdialog')
    await fireEvent.click(within(dialog).getByRole('button', REMOVE()))
    expect(view.emitted('revoke')).toEqual([['login-a']])
    await expand('login-b')
    expect(within(row('login-b')).getByRole('button', REMOVE())).toBeTruthy()
  })

  it('tells two logins on one computer apart by the Claude account each one is', async () => {
    mount([
      connection('login-a', { device_id: 'desk', account_email: 'alice@example.com' }),
      connection('login-b', { device_id: 'desk', account_email: 'alice@work.example', account_org: 'Work Inc' }),
    ])
    expect(summary('login-a').textContent).toContain('alice@example.com')
    expect(summary('login-b').textContent).toContain('alice@work.example')
    expect(summary('login-a').textContent).not.toContain('alice@work.example')

    await expand('login-b')
    const detail = document.getElementById(summary('login-b').getAttribute('aria-controls')!)!
    expect(detail.textContent).toContain('alice@work.example')
    expect(detail.textContent).toContain('Work Inc')
  })

  it('removes only after confirming, and only the connection asked for', async () => {
    const view = mount([connection('desk'), connection('laptop')])
    await expand('laptop')

    await fireEvent.click(within(row('laptop')).getByRole('button', REMOVE()))
    await fireEvent.click(await screen.findByRole('button', { name: t('global.cancel') }))
    expect(view.emitted('revoke')).toBeUndefined()

    await fireEvent.click(within(row('laptop')).getByRole('button', REMOVE()))
    const dialog = await screen.findByRole('alertdialog')
    await fireEvent.click(within(dialog).getByRole('button', REMOVE()))
    expect(view.emitted('revoke')).toEqual([['laptop']])
  })

  it('says which computer an offline subscription needs on, and removes it all the same', async () => {
    const view = mount([connection('lab', { online: false, device_name: '林一的 MacBook' })])
    await expand('lab')

    expect(row('lab').textContent).toContain(t('account.modelConnections.needsOnline', { computer: '林一的 MacBook' }))
    const recheck = within(row('lab')).getByRole('button', {
      name: t('account.modelConnections.recheck'),
    }) as HTMLButtonElement
    expect(recheck.disabled).toBe(true)

    await fireEvent.click(within(row('lab')).getByRole('button', REMOVE()))
    const dialog = await screen.findByRole('alertdialog')
    await fireEvent.click(within(dialog).getByRole('button', REMOVE()))
    expect(view.emitted('revoke')).toEqual([['lab']])
  })

  it('does not call a subscription ready while the computer holding it is offline', () => {
    mount([connection('desk'), connection('lab', { online: false })])

    expect(summary('desk').textContent).toContain(t('account.modelConnections.ready'))
    expect(summary('lab').textContent).not.toContain(t('account.modelConnections.ready'))
    expect(summary('lab').textContent).toContain(t('account.devices.offline'))
  })

  it('says a key failed its check while closed, and why once opened', async () => {
    mount([], [{ ...heldKey('bad'), check_error: 'HTTP 401 invalid x-api-key' }, heldKey('good')])

    expect(summary('bad').textContent).toContain(t('account.modelConnections.checkFailedState'))
    expect(summary('good').textContent).not.toContain(t('account.modelConnections.checkFailedState'))
    expect(row('bad').textContent).not.toContain('HTTP 401 invalid x-api-key')

    await expand('bad')
    expect(row('bad').textContent).toContain('HTTP 401 invalid x-api-key')
  })

  it('says which kind of connection is missing, and still offers each way to add one', () => {
    mount([], [heldKey('one')])

    const devices = screen.getByRole('region', { name: t('account.modelConnections.devicesTitle') })
    const account = screen.getByRole('region', { name: t('account.modelConnections.heldTitle') })
    expect(devices.textContent).toContain(t('account.modelConnections.devicesEmpty'))
    expect(account.textContent).not.toContain(t('account.modelConnections.heldEmpty'))
    expect(within(devices).getByRole('button', { name: t('account.modelConnections.addSubscription') })).toBeTruthy()
    expect(within(account).getByRole('button', { name: t('account.modelConnections.addApiKey') })).toBeTruthy()
    expect(within(account).getByRole('button', { name: t('account.modelConnections.addAccountService') })).toBeTruthy()

    cleanup()
    mount([connection('desk')])
    expect(screen.getByRole('region', { name: t('account.modelConnections.heldTitle') }).textContent).toContain(
      t('account.modelConnections.heldEmpty')
    )
    expect(screen.getByRole('region', { name: t('account.modelConnections.devicesTitle') }).textContent).not.toContain(
      t('account.modelConnections.devicesEmpty')
    )
  })

  it('starts a subscription on this computer without selecting a team device', async () => {
    const view = mount([])
    await fireEvent.click(screen.getByRole('button', { name: t('account.modelConnections.addSubscription') }))
    expect(view.emitted('login')).toEqual([[]])
    expect(screen.queryByRole('combobox')).toBeNull()
  })

  it('lets a member add their existing credential and keeps another member’s credential read-only', async () => {
    const view = render(ModelConnectionsView, {
      props: {
        loading: false,
        error: null,
        busy: '',
        saved: 0,
        canManage: false,
        held: [],
        connections: [connection('personal', { owner_name: 'Carol', can_manage: false, can_remove: true })],
        personalChoices: [
          { id: 'mine', name: 'My connection', kind: 'api_key', allowed_models: ['sonnet'], added: false },
        ],
      },
      global: { plugins: [createVuetify({ components, directives })] },
    })
    await expand('personal')
    expect(within(row('personal')).queryByRole('button', REMOVE())).toBeNull()
    await fireEvent.click(
      within(row('personal')).getByRole('button', { name: t('account.modelConnections.removePersonal') })
    )
    expect(view.emitted('removePersonal')).toEqual([['personal']])
    // The button that opens this dialog is in the team page's header (Models.vue).
    await view.rerender({ addingPersonal: true })
    await fireEvent.mouseDown(
      await screen.findByLabelText(t('account.modelConnections.connection'), { selector: 'input' })
    )
    await fireEvent.click(await screen.findByRole('option', { name: 'My connection' }))
    const dialog = screen.getByRole('dialog')
    await fireEvent.click(within(dialog).getByRole('button', { name: t('account.modelConnections.addPersonal') }))
    expect(view.emitted('addPersonal')).toEqual([['mine']])
  })

  it('does not offer adding a connection of mine when there is none left to add', () => {
    mount([])
    expect(screen.queryByRole('button', { name: t('account.modelConnections.addPersonal') })).toBeNull()
  })

  it('the only connection of mine comes chosen', async () => {
    const view = mount([])
    await view.rerender({
      personalChoices: [{ id: 'mine', name: 'Mine', kind: 'api_key', allowed_models: ['sonnet'], added: false }],
    })
    await fireEvent.click(screen.getByRole('button', { name: t('account.modelConnections.addPersonal') }))
    const dialog = await screen.findByRole('dialog')
    await fireEvent.click(within(dialog).getByRole('button', { name: t('account.modelConnections.addPersonal') }))
    expect(view.emitted('addPersonal')).toEqual([['mine']])
  })

  it('models typed and not saved yet stay when the list is read again', async () => {
    const view = mount([connection('lab')])
    await expand('lab')
    const field = within(row('lab')).getByLabelText(t('account.modelConnections.models'), { selector: 'input' })
    await fireEvent.update(field, 'fable')
    await fireEvent.keyDown(field, { key: 'Enter' })
    await view.rerender({ connections: [connection('lab')] })
    await fireEvent.click(within(row('lab')).getByRole('button', { name: t('account.modelConnections.saveModels') }))
    expect(view.emitted('setModels')).toEqual([['lab', ['sonnet', 'opus', 'fable'], true]])
  })

  it('keeps an API key on the account only once one is typed, exactly as typed', async () => {
    const view = mount([])
    await fireEvent.click(screen.getByRole('button', { name: t('account.modelConnections.addApiKey') }))
    const save = await screen.findByRole('button', { name: t('global.save') })

    await fireEvent.click(save)
    expect(view.emitted('addHeld')).toBeUndefined()

    await fireEvent.update(screen.getByLabelText(t('account.modelConnections.apiKeyLabel')), ' sk-ant-1 ')
    await fireEvent.click(save)
    expect(view.emitted('addHeld')).toEqual([
      [
        {
          kind: 'api_key',
          key: 'sk-ant-1',
          name: '',
          baseUrl: '',
          model: '',
          allowedModels: ['opus', 'sonnet', 'haiku'],
        },
      ],
    ])
  })

  it('keeps a model service on the account only with an https address and a model', async () => {
    const view = mount([])
    await fireEvent.click(screen.getByRole('button', { name: t('account.modelConnections.addAccountService') }))
    const save = await screen.findByRole('button', { name: t('global.save') })

    await fireEvent.update(screen.getByLabelText(t('account.thisDevice.modelServiceUrl')), 'http://kimi.test')
    await fireEvent.update(screen.getByLabelText(t('account.thisDevice.modelServiceModel')), 'k2')
    await fireEvent.update(screen.getByLabelText(t('account.thisDevice.modelServiceToken')), 'sk-1')
    await fireEvent.click(save)
    expect(view.emitted('addHeld')).toBeUndefined()

    await fireEvent.update(screen.getByLabelText(t('account.thisDevice.modelServiceUrl')), 'https://kimi.test')
    await fireEvent.click(save)
    expect(view.emitted('addHeld')).toEqual([
      [
        {
          kind: 'model_service',
          key: 'sk-1',
          name: '',
          baseUrl: 'https://kimi.test',
          model: 'k2',
          allowedModels: ['k2'],
        },
      ],
    ])
  })

  it('removes a key on the account only after confirming, and only that one', async () => {
    const view = mount([], [heldKey('one'), heldKey('two')])
    await expand('two')

    await fireEvent.click(within(row('two')).getByRole('button', REMOVE()))
    await fireEvent.click(await screen.findByRole('button', { name: t('global.cancel') }))
    expect(view.emitted('removeHeld')).toBeUndefined()

    await fireEvent.click(within(row('two')).getByRole('button', REMOVE()))
    const dialog = await screen.findByRole('alertdialog')
    await fireEvent.click(within(dialog).getByRole('button', REMOVE()))
    expect(view.emitted('removeHeld')).toEqual([['two']])
  })

  it('names the login on the device whose row was asked, and nothing on the account', async () => {
    const view = mount([connection('desk'), connection('laptop')], [heldKey('one')])
    await expand('laptop')

    await fireEvent.click(within(row('laptop')).getByRole('button', { name: t('account.modelConnections.rename') }))
    const field = await screen.findByLabelText(t('account.modelConnections.name'))
    await fireEvent.update(field, '  Lab Max  ')
    await fireEvent.click(screen.getByRole('button', { name: t('global.save') }))

    expect(view.emitted('renameDevice')).toEqual([['laptop', 'Lab Max']])
    expect(view.emitted('renameHeld')).toBeUndefined()
  })
})
