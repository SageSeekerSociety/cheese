import { beforeEach, describe, expect, it } from 'vitest'

import { forgetLegacyDismissed, legacyDismissedFailures } from './dismissedFailures'

const KEY = 'cheesex.dismissedFailures.v1:alice'

beforeEach(() => localStorage.clear())

describe('failures closed in this browser before closing moved to the server', () => {
  it('reads what the first version kept, for that person only', () => {
    localStorage.setItem(KEY, JSON.stringify(['f-1', 'f-2']))
    expect(legacyDismissedFailures('alice')).toEqual(['f-1', 'f-2'])
    expect(legacyDismissedFailures('bob')).toEqual([])
  })

  it('forgets the ones moved to the server, and the whole key once none is left', () => {
    localStorage.setItem(KEY, JSON.stringify(['f-1', 'f-2']))
    forgetLegacyDismissed('alice', ['f-1'])
    expect(legacyDismissedFailures('alice')).toEqual(['f-2'])
    forgetLegacyDismissed('alice', ['f-2'])
    expect(localStorage.getItem(KEY)).toBeNull()
  })

  it('moving nothing touches nothing', () => {
    localStorage.setItem(KEY, JSON.stringify(['f-1']))
    forgetLegacyDismissed('alice', [])
    expect(legacyDismissedFailures('alice')).toEqual(['f-1'])
  })
})
