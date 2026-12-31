import type { Component } from 'vue'

import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { cleanup, fireEvent, render, waitFor, within } from '@testing-library/vue'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

const listPlans = vi.fn()
const listCreditTeams = vi.fn()
const getCreditTeam = vi.fn()
const getCreditTeamHistory = vi.fn()
const setCreditTeamPlan = vi.fn()
const setCreditTeamOverseas = vi.fn()
const grantTeamCredits = vi.fn()
const createPlan = vi.fn()
const updatePlan = vi.fn()
const deletePlan = vi.fn()
const listPlanModels = vi.fn()

const requests = vi.hoisted(() => ({ items: [] as { id: string; team_name: string }[], refusal: '' }))
vi.mock('@/api/creditOffers', () => ({
  getPendingCreditRequests: () => Promise.resolve({ items: [...requests.items] }),
  handleCreditRequest: async (id: string) => {
    if (requests.refusal) throw new Error(requests.refusal)
    requests.items = requests.items.filter((item) => item.id !== id)
  },
}))

vi.mock('@/api/invites', () => ({
  listInviteCodes: () => Promise.resolve({ codes: [] }),
  createInviteCode: vi.fn(),
  deactivateInviteCode: vi.fn(),
}))

vi.mock('@/api/adminCredits', () => ({
  listPlans: (...a: unknown[]) => listPlans(...a),
  listCreditTeams: (...a: unknown[]) => listCreditTeams(...a),
  getCreditTeam: (...a: unknown[]) => getCreditTeam(...a),
  getCreditTeamHistory: (...a: unknown[]) => getCreditTeamHistory(...a),
  setCreditTeamPlan: (...a: unknown[]) => setCreditTeamPlan(...a),
  setCreditTeamOverseas: (...a: unknown[]) => setCreditTeamOverseas(...a),
  grantTeamCredits: (...a: unknown[]) => grantTeamCredits(...a),
  createPlan: (...a: unknown[]) => createPlan(...a),
  updatePlan: (...a: unknown[]) => updatePlan(...a),
  deletePlan: (...a: unknown[]) => deletePlan(...a),
  listPlanModels: (...a: unknown[]) => listPlanModels(...a),
}))

vi.mock('@/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api')>()
  return { ...actual, getGatewayModels: () => Promise.reject(new Error('offline')) }
})

// 键名透传：这一组问的是「调了什么、屏幕上剩下什么」，不是哪一句中文。
vi.mock('vue-i18n', async (importOriginal) => {
  const actual = await importOriginal<typeof import('vue-i18n')>()
  return {
    ...actual,
    useI18n: () => ({
      t: (key: string, params?: { names?: string }) => params?.names ?? key,
      locale: { value: 'zh-CN' },
    }),
  }
})

import AdminCreditsPage from './AdminCreditsPage.vue'

import { endOfDayIso } from '@/lib/adminCredits'
import { toast } from '@/lib/toast'

const FREE = {
  key: 'free',
  name: 'Free',
  audience: 'both',
  credits_per_period: 125,
  period: 'month',
  windows: [],
  model_tiers: ['included'],
  unlimited: false,
  admin_only: false,
  rank: 0,
  team_count: 3,
  is_default: true,
}
const RESERVE = {
  key: 'reserve',
  name: 'Reserve',
  audience: 'team',
  credits_per_period: null,
  period: 'month',
  windows: [],
  model_tiers: null,
  unlimited: true,
  admin_only: true,
  rank: 100,
  team_count: 0,
  is_default: false,
}

const TRIAL = { ...FREE, key: 'trial', name: 'Trial', rank: 10, team_count: 0, is_default: false }

const PERIOD_PACK = {
  id: 'p1',
  source: 'plan_period',
  project_id: null,
  task_id: null,
  credits_total: 125,
  credits_used: 46,
  period_start: '2026-10-01T00:00:00+00:00',
  expires_at: null,
  reason: null,
  created_at: '2026-10-01T00:00:00+00:00',
}

const ROW = {
  id: 7,
  name: '个人',
  handle: 'linzy-personal',
  personal_owner: 'linzy',
  personal_owner_nickname: null,
  member_count: null,
  plan_key: 'free',
  period: { start: '2026-10-01T00:00:00+00:00', credits_total: 125, credits_used: 46 },
  packs: [PERIOD_PACK],
  overseas_approved: false,
}

function detail(packs: Record<string, unknown>[] = [PERIOD_PACK]) {
  return { ...ROW, plan: FREE, packs }
}

function mountPage() {
  const vuetify = createVuetify({ components, directives })
  const Wrapper = { components: { AdminCreditsPage }, template: '<v-app><AdminCreditsPage /></v-app>' }
  return render(Wrapper as unknown as Component, { global: { plugins: [vuetify] } })
}

beforeAll(() => {
  vi.stubGlobal('devicePixelRatio', 1)
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  )
  vi.stubGlobal('visualViewport', {
    width: 1280,
    height: 800,
    offsetLeft: 0,
    offsetTop: 0,
    pageLeft: 0,
    pageTop: 0,
    scale: 1,
    addEventListener() {},
    removeEventListener() {},
  })
})

beforeEach(() => {
  listPlanModels.mockReset().mockResolvedValue({
    models: [
      { id: 'standard', label: 'Standard Model', tier: 'included' },
      { id: 'sonnet', label: 'Claude Sonnet', tier: 'premium' },
      { id: 'premium', label: 'Premium Model', tier: 'premium' },
      { id: 'fable', label: 'Claude Fable', tier: 'frontier' },
    ],
  })
  listPlans.mockReset().mockResolvedValue({ plans: [FREE, RESERVE] })
  listCreditTeams.mockReset().mockResolvedValue({ items: [ROW], total: 1, page: 1, page_size: 20 })
  getCreditTeam.mockReset().mockResolvedValue(detail())
  getCreditTeamHistory.mockReset().mockResolvedValue({ items: [] })
  setCreditTeamPlan.mockReset()
  setCreditTeamOverseas.mockReset()
  grantTeamCredits.mockReset()
  updatePlan.mockReset().mockResolvedValue(FREE)
  deletePlan.mockReset().mockResolvedValue({ key: 'trial' })
})
afterEach(cleanup)

async function openTeam(page: ReturnType<typeof mountPage>) {
  await fireEvent.click(await page.findByRole('button', { name: /linzy/ }))
  await waitFor(() => expect(getCreditTeam).toHaveBeenCalledWith(7))
  await page.findByRole('button', { name: 'credits.panel.grant' })
}

async function editPlan(page: ReturnType<typeof mountPage>, name: string) {
  const plans = within(await page.findByRole('table', { name: 'credits.plans.label' }))
  const row = (await plans.findByText(name)).closest('tr') as HTMLElement
  await fireEvent.click(within(row).getByRole('button', { name: 'credits.plans.edit' }))
  return within(document.body)
}

describe('plans and credits', () => {
  it('the editor describes subscription and gateway models under their tiers without changing plan permissions', async () => {
    const dialog = await editPlan(mountPage(), 'Free')
    expect(await dialog.findByRole('checkbox', { name: /credits.tier.included.*Standard Model/ })).toBeTruthy()
    expect(dialog.getByRole('checkbox', { name: /credits.tier.premium.*Claude Sonnet、Premium Model/ })).toBeTruthy()
    expect(dialog.getByRole('checkbox', { name: /credits.tier.frontier.*Claude Fable/ })).toBeTruthy()
    expect(dialog.queryByText('credits.planDialog.tierModelsNone')).toBeNull()
    await fireEvent.click(dialog.getByRole('button', { name: 'credits.planDialog.save' }))
    await waitFor(() =>
      expect(updatePlan).toHaveBeenCalledWith('free', expect.objectContaining({ model_tiers: ['included'] }))
    )
  })

  it('a catalog read failure is not reported as empty model tiers', async () => {
    listPlanModels.mockRejectedValue(new Error('offline'))
    const dialog = await editPlan(mountPage(), 'Free')
    await dialog.findByRole('checkbox', { name: 'credits.tier.premium' })
    expect(dialog.queryByText('credits.planDialog.tierModelsNone')).toBeNull()
  })

  it('a successfully read empty tier is reported as having no models', async () => {
    listPlanModels.mockResolvedValue({ models: [{ id: 'sonnet', label: 'Claude Sonnet', tier: 'premium' }] })
    const dialog = await editPlan(mountPage(), 'Free')
    expect(await dialog.findByRole('checkbox', { name: /credits.tier.premium.*Claude Sonnet/ })).toBeTruthy()
    expect(
      dialog.getByRole('checkbox', { name: /credits.tier.included.*credits.planDialog.tierModelsNone/ })
    ).toBeTruthy()
    expect(
      dialog.getByRole('checkbox', { name: /credits.tier.frontier.*credits.planDialog.tierModelsNone/ })
    ).toBeTruthy()
  })

  it('a plan switched to time windows is saved without a monthly amount', async () => {
    const dialog = await editPlan(mountPage(), 'Free')

    await fireEvent.click(await dialog.findByRole('button', { name: 'credits.planDialog.billingWindows' }))
    await fireEvent.update(dialog.getByLabelText('credits.planDialog.windowHours'), '5')
    await fireEvent.update(dialog.getByLabelText('credits.planDialog.windowCredits'), '20')
    await fireEvent.click(dialog.getByRole('button', { name: 'credits.planDialog.save' }))

    await waitFor(() =>
      expect(updatePlan).toHaveBeenCalledWith(
        'free',
        expect.objectContaining({ credits_per_period: null, windows: [{ hours: 5, credits: 20 }] })
      )
    )
  })

  it('a plan is deleted only once the deletion is confirmed', async () => {
    listPlans.mockResolvedValue({ plans: [FREE, TRIAL, RESERVE] })
    const dialog = await editPlan(mountPage(), 'Trial')

    await fireEvent.click(await dialog.findByRole('button', { name: 'credits.planDialog.delete' }))
    await fireEvent.click(dialog.getByRole('button', { name: 'credits.planDialog.keep' }))
    expect(deletePlan).not.toHaveBeenCalled()

    await fireEvent.click(dialog.getByRole('button', { name: 'credits.planDialog.delete' }))
    await fireEvent.click(dialog.getByRole('button', { name: 'credits.planDialog.confirmDelete' }))
    await waitFor(() => expect(deletePlan).toHaveBeenCalledWith('trial'))
  })

  it('the plan new teams start on offers no deletion', async () => {
    const dialog = await editPlan(mountPage(), 'Free')

    await dialog.findByRole('button', { name: 'credits.planDialog.save' })
    expect(dialog.queryByRole('button', { name: 'credits.planDialog.delete' })).toBeNull()
  })

  it('issues credits with the entered amount, expiry and reason, and the panel shows the new pack', async () => {
    const granted = {
      ...PERIOD_PACK,
      id: 'g1',
      source: 'admin_grant',
      credits_total: 300,
      credits_used: 0,
      period_start: null,
      expires_at: endOfDayIso('2026-12-31'),
      reason: 'Midterm demo',
    }
    grantTeamCredits.mockResolvedValue(granted)
    const page = mountPage()
    await openTeam(page)
    getCreditTeam.mockResolvedValue(detail([PERIOD_PACK, granted]))

    await fireEvent.click(page.getByRole('button', { name: 'credits.panel.grant' }))
    const dialog = within(document.body)
    await fireEvent.update(await dialog.findByLabelText('credits.grantDialog.amount'), '300')
    // happy-dom 的 click 不派发 input，而单选框认的是 input：照浏览器的顺序补上。
    const onDate = dialog.getByRole('radio', { name: 'credits.grantDialog.onDate' }) as HTMLInputElement
    onDate.checked = true
    await fireEvent.input(onDate)
    await fireEvent.update(await dialog.findByLabelText('credits.grantDialog.date'), '2026-12-31')
    await fireEvent.update(dialog.getByLabelText('credits.grantDialog.reason'), 'Midterm demo')
    await fireEvent.click(dialog.getByRole('button', { name: 'credits.grantDialog.submit' }))

    await waitFor(() =>
      expect(grantTeamCredits).toHaveBeenCalledWith(7, {
        credits: 300,
        expires_at: endOfDayIso('2026-12-31'),
        reason: 'Midterm demo',
      })
    )
    expect(await dialog.findByText(/Midterm demo/)).toBeTruthy()
  })

  it('a grant without an expiry date is sent as never expiring', async () => {
    grantTeamCredits.mockResolvedValue({ ...PERIOD_PACK, id: 'g2', source: 'admin_grant' })
    const page = mountPage()
    await openTeam(page)

    await fireEvent.click(page.getByRole('button', { name: 'credits.panel.grant' }))
    const dialog = within(document.body)
    await fireEvent.update(await dialog.findByLabelText('credits.grantDialog.amount'), '50')
    await fireEvent.click(dialog.getByRole('button', { name: 'credits.grantDialog.submit' }))

    await waitFor(() =>
      expect(grantTeamCredits).toHaveBeenCalledWith(7, { credits: 50, expires_at: null, reason: null })
    )
  })

  it('a plan change the server rejects shows its reason and keeps the old plan', async () => {
    setCreditTeamPlan.mockRejectedValue(new Error('方案「Reserve」只给团队'))
    const page = mountPage()
    await openTeam(page)

    const body = within(document.body)
    const select = body.getAllByRole('combobox').find((el) => el.closest('.v-navigation-drawer'))
    await fireEvent.mouseDown(select as HTMLElement)
    const menu = await body.findByRole('listbox')
    await fireEvent.click(within(menu).getByText('Reserve'))

    await waitFor(() => expect(setCreditTeamPlan).toHaveBeenCalledWith(7, 'reserve'))
    expect(await body.findByText('方案「Reserve」只给团队')).toBeTruthy()
    const drawer = document.body.querySelector('.v-navigation-drawer') as HTMLElement
    expect(within(drawer).getByText('Free')).toBeTruthy()
    expect(within(drawer).queryByText('Reserve')).toBeNull()
  })

  it('approving a team for models that need approval saves it and the team then reads as approved', async () => {
    setCreditTeamOverseas.mockResolvedValue({ team_id: 7, overseas_approved: true })
    const page = mountPage()
    await openTeam(page)
    const body = within(document.body)
    const toggle = body.getByRole('checkbox', { name: 'credits.panel.overseas' }) as HTMLInputElement
    expect(toggle.checked).toBe(false)
    getCreditTeam.mockResolvedValue({ ...detail(), overseas_approved: true })
    listCreditTeams.mockResolvedValue({
      items: [{ ...ROW, overseas_approved: true }],
      total: 1,
      page: 1,
      page_size: 20,
    })

    // happy-dom 的 click 不派发 input，而开关认的是 input：照浏览器的顺序补上。
    toggle.checked = true
    await fireEvent.input(toggle)

    await waitFor(() => expect(setCreditTeamOverseas).toHaveBeenCalledWith(7, true))
    await waitFor(() =>
      expect((body.getByRole('checkbox', { name: 'credits.panel.overseas' }) as HTMLInputElement).checked).toBe(true)
    )
    const teams = page.getByRole('table', { name: 'credits.teams.label' })
    expect(await within(teams).findByText('credits.teams.overseas')).toBeTruthy()
  })

  it('an approval the server rejects shows its reason and leaves the team unapproved', async () => {
    setCreditTeamOverseas.mockRejectedValue(new Error('团队不存在'))
    const page = mountPage()
    await openTeam(page)
    const body = within(document.body)
    const toggle = body.getByRole('checkbox', { name: 'credits.panel.overseas' }) as HTMLInputElement

    toggle.checked = true
    await fireEvent.input(toggle)

    await waitFor(() => expect(setCreditTeamOverseas).toHaveBeenCalledWith(7, true))
    expect(await body.findByText('团队不存在')).toBeTruthy()
    await waitFor(() =>
      expect((body.getByRole('checkbox', { name: 'credits.panel.overseas' }) as HTMLInputElement).checked).toBe(false)
    )
  })

  it('searching asks the server for the first page of matching teams', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const page = mountPage()
      await page.findByRole('button', { name: /linzy/ })
      await fireEvent.update(page.getByLabelText('credits.teams.search'), 'lin')
      await vi.advanceTimersByTimeAsync(400)
      await waitFor(() => expect(listCreditTeams).toHaveBeenLastCalledWith({ q: 'lin', page: 1, pageSize: 20 }))
    } finally {
      vi.useRealTimers()
    }
  })

  it('filtering by plan asks the server for the first page of teams on that plan', async () => {
    const page = mountPage()
    await page.findByRole('button', { name: /linzy/ })

    const body = within(document.body)
    const [planFilter] = body.getAllByRole('combobox')
    await fireEvent.mouseDown(planFilter)
    const menu = await body.findByRole('listbox')
    await fireEvent.click(within(menu).getByText('Reserve'))

    await waitFor(() =>
      expect(listCreditTeams).toHaveBeenLastCalledWith(expect.objectContaining({ plan: 'reserve', page: 1 }))
    )
  })

  it("a team whose month's plan credits are not issued yet can spend the plan's monthly amount", async () => {
    listCreditTeams.mockResolvedValue({
      items: [{ ...ROW, period: { ...ROW.period, credits_total: null, credits_used: 0 }, packs: [] }],
      total: 1,
      page: 1,
      page_size: 20,
    })
    const page = mountPage()
    await page.findByRole('button', { name: /linzy/ })

    const teams = page.getByRole('table', { name: 'credits.teams.label' })
    const row = within(teams).getByRole('button', { name: /linzy/ }).closest('tr') as HTMLElement
    expect(within(row).getByText('125')).toBeTruthy()
  })

  it("a team on a time-window plan can spend only what it holds besides the plan's monthly credits", async () => {
    const windowed = { ...FREE, credits_per_period: null, windows: [{ hours: 5, credits: 20 }] }
    listPlans.mockResolvedValue({ plans: [windowed, RESERVE] })
    const bought = { ...PERIOD_PACK, id: 'b1', source: 'purchase', credits_total: 40, credits_used: 0 }
    listCreditTeams.mockResolvedValue({
      items: [
        { ...ROW, period: { ...ROW.period, credits_total: null, credits_used: 0 }, packs: [PERIOD_PACK, bought] },
      ],
      total: 1,
      page: 1,
      page_size: 20,
    })
    const page = mountPage()
    await page.findByRole('button', { name: /linzy/ })

    const teams = page.getByRole('table', { name: 'credits.teams.label' })
    const row = within(teams).getByRole('button', { name: /linzy/ }).closest('tr') as HTMLElement
    expect(within(row).getByText('40')).toBeTruthy()
    expect(within(row).queryByText('credits.teams.notIssued')).toBeNull()
  })

  describe('方案与充值申请', () => {
    const request = (id: string, team_name: string) => ({
      id,
      team_id: 3,
      team_name,
      kind: 'top_up',
      credits: 1000,
      status: 'pending',
      requester_handle: 'alice',
      created_at: '2026-10-18T00:00:00Z',
    })
    afterEach(() => Object.assign(requests, { items: [], refusal: '' }))

    async function decline(view: ReturnType<typeof mountPage>, team: string) {
      const row = within((await view.findByText(team)).closest('article') as HTMLElement)
      await fireEvent.click(row.getByRole('button', { name: 'usage.offers.decline' }))
      return within(await view.findByRole('alertdialog'))
    }

    it('拒绝先问一句；确认之后只有这一条离开', async () => {
      requests.items = [request('r1', '甲团队'), request('r2', '乙团队')]
      const view = mountPage()
      const confirm = await decline(view, '甲团队')
      expect(requests.items).toHaveLength(2)

      await fireEvent.click(confirm.getByRole('button', { name: 'usage.offers.decline' }))

      await waitFor(() => expect(view.queryByText('甲团队')).toBeNull())
      expect(view.getByText('乙团队')).toBeTruthy()
      expect(requests.items.map((item) => item.id)).toEqual(['r2'])
    })

    it('没处理成时说出原因，申请都还在', async () => {
      requests.items = [request('r1', '甲团队'), request('r2', '乙团队')]
      requests.refusal = '这条申请已经处理过了'
      const said = vi.spyOn(toast, 'error')
      const view = mountPage()
      const confirm = await decline(view, '甲团队')
      await fireEvent.click(confirm.getByRole('button', { name: 'usage.offers.decline' }))

      await waitFor(() => expect(said.mock.calls.at(-1)?.[0]).toBe('这条申请已经处理过了'))
      expect(view.getByText('甲团队')).toBeTruthy()
      expect(view.getByText('乙团队')).toBeTruthy()
    })
  })
})
