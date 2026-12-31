import { defineComponent, h, nextTick, ref } from 'vue'
import { cleanup, render } from '@testing-library/vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const getDocEditPolicy = vi.fn()
const setDocEditPolicy = vi.fn()

vi.mock('@/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api')>()
  return {
    ...actual,
    getDocEditPolicy: (...a: unknown[]) => getDocEditPolicy(...a),
    setDocEditPolicy: (...a: unknown[]) => setDocEditPolicy(...a),
  }
})

import { useProjectDocEditPolicySettings } from './useProjectDocEditPolicySettings'

const stateOf = (mode = 'suggest_human_edited') => ({ mode })
const tick = () => new Promise<void>((r) => setTimeout(r, 0))

function host(projectId: () => string = () => 'p', options?: Parameters<typeof useProjectDocEditPolicySettings>[1]) {
  let state!: ReturnType<typeof useProjectDocEditPolicySettings>
  const view = render(
    defineComponent({
      setup() {
        state = useProjectDocEditPolicySettings(projectId, options)
        return () => h('div')
      },
    })
  )
  return { view, state }
}

beforeEach(() => {
  getDocEditPolicy.mockReset().mockResolvedValue(stateOf())
  setDocEditPolicy.mockReset().mockImplementation(async (_p: string, mode: string) => stateOf(mode))
})
afterEach(cleanup)

describe('useProjectDocEditPolicySettings', () => {
  it('reads once on mount and stores the mode', async () => {
    const { state } = host()
    expect(getDocEditPolicy).toHaveBeenCalledTimes(1)
    expect(getDocEditPolicy).toHaveBeenCalledWith('p')
    await tick()
    expect(state.state.value).toEqual(stateOf())
  })

  it('saves a newly chosen mode and ignores clicking the active mode', async () => {
    const { state } = host()
    await tick()
    await state.choose('suggest_human_edited')
    expect(setDocEditPolicy).not.toHaveBeenCalled()

    await state.choose('always_suggest')
    expect(setDocEditPolicy).toHaveBeenCalledWith('p', 'always_suggest')
    expect(state.state.value).toEqual(stateOf('always_suggest'))
  })

  it('stores the error message when reading fails', async () => {
    getDocEditPolicy.mockRejectedValue(new Error('down'))
    const { state } = host()
    await tick()
    expect(state.error.value).toBe('down')
  })

  it('waits until enabled turns true before reading', async () => {
    const on = ref(false)
    host(() => 'p', { enabled: () => on.value })
    await tick()
    expect(getDocEditPolicy).not.toHaveBeenCalled()

    on.value = true
    await nextTick()
    await tick()
    expect(getDocEditPolicy).toHaveBeenCalledTimes(1)
  })
})
