import { beforeEach, describe, expect, it } from 'vitest'

import { DISMISSED_LIMIT, dismissFailure, loadDismissedFailures } from './dismissedFailures'

beforeEach(() => localStorage.clear())

describe('failures a person closed on the red strip', () => {
  it('nothing closed yet: an empty list', () => {
    expect(loadDismissedFailures('alice')).toEqual([])
  })

  it('a closed failure survives a reload, for that person only', () => {
    dismissFailure('alice', 'f-1', [])
    expect(loadDismissedFailures('alice')).toEqual(['f-1'])
    expect(loadDismissedFailures('bob')).toEqual([])
  })

  it('closing the same failure twice keeps one entry', () => {
    const once = dismissFailure('alice', 'f-1', [])
    expect(dismissFailure('alice', 'f-1', once)).toEqual(['f-1'])
  })

  it('keeps at most the latest DISMISSED_LIMIT, dropping the oldest', () => {
    const many = Array.from({ length: DISMISSED_LIMIT }, (_, i) => `f-${i}`)
    const next = dismissFailure('alice', 'new', many)
    expect(next).toHaveLength(DISMISSED_LIMIT)
    expect(next[0]).toBe('f-1')
    expect(next.at(-1)).toBe('new')
  })

  it('no handle: still returns the list for this session, stores nothing', () => {
    expect(dismissFailure('  ', 'f-1', [])).toEqual(['f-1'])
    expect(localStorage.length).toBe(0)
  })
})
