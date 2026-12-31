// Shared execution environment state for a project's official files and project-level terminals.
// Mirrors `useTaskEnvironment.ts` and adds one-click `reset` with a `resetGeneration` counter so
// active terminal tabs clear and reconnect cleanly to the fresh container.
import type { TaskEnvironmentState } from './useTaskEnvironment'

import { computed, onBeforeUnmount, reactive, watch } from 'vue'

import { getProjectEnvironmentStatus, prepareProjectEnvironment, resetProjectEnvironment } from '@/api'

export const PROJECT_ENV_POLL_MS = 2000
const IDLE_POLLS = 10

interface Entry {
  state: TaskEnvironmentState
  since: number | null
  detail: string
  users: number
  idlePolls: number
  resetting: boolean
  resetGeneration: number
}

const entries = reactive(new Map<string, Entry>())
const polls = new Map<string, ReturnType<typeof setTimeout>>()
const asking = new Map<string, Promise<void>>()

function entry(pid: string): Entry {
  let found = entries.get(pid)
  if (!found) {
    entries.set(pid, {
      state: 'unknown',
      since: null,
      detail: '',
      users: 0,
      idlePolls: 0,
      resetting: false,
      resetGeneration: 0,
    })
    found = entries.get(pid)!
  }
  return found
}

function stopPolling(pid: string) {
  clearTimeout(polls.get(pid))
  polls.delete(pid)
}

function set(pid: string, state: TaskEnvironmentState, detail = '') {
  const e = entry(pid)
  if (state === 'preparing' && e.state !== 'preparing') e.since = Date.now()
  if (state !== 'preparing') e.since = null
  e.state = state
  e.detail = detail
  if (state === 'preparing') watchBringUp(pid)
  else stopPolling(pid)
}

function watchBringUp(pid: string) {
  const e = entry(pid)
  if (polls.has(pid) || e.users === 0) return
  e.idlePolls = 0
  polls.set(
    pid,
    setTimeout(() => void poll(pid), PROJECT_ENV_POLL_MS)
  )
}

async function poll(pid: string) {
  const e = entries.get(pid)
  polls.delete(pid)
  if (!e || e.users === 0 || e.state !== 'preparing') return
  try {
    const now = await getProjectEnvironmentStatus(pid)
    if (entries.get(pid) !== e || e.state !== 'preparing') return
    if (now.machine === 'ready') return set(pid, 'ready')
    if (now.failed === 'unavailable' || (now.machine === null && ++e.idlePolls > IDLE_POLLS)) {
      return set(pid, 'failed')
    }
  } catch {
    // Retry next poll tick.
  }
  if (e.users > 0 && !polls.has(pid) && e.state === 'preparing') {
    polls.set(
      pid,
      setTimeout(() => void poll(pid), PROJECT_ENV_POLL_MS)
    )
  }
}

async function check(pid: string, fresh = false): Promise<TaskEnvironmentState> {
  const e = entry(pid)
  if (e.state === 'preparing' || (e.state === 'ready' && !fresh)) return e.state
  let pending = asking.get(pid)
  if (!pending) {
    pending = (async () => {
      try {
        const now = await getProjectEnvironmentStatus(pid)
        if (entries.get(pid) !== e) return
        if (now.machine === 'ready') set(pid, 'ready')
        else if (now.machine === 'preparing') set(pid, 'preparing')
        else if (now.failed === 'unavailable') set(pid, 'failed')
        else if (e.state !== 'unanswered' && e.state !== 'failed') set(pid, 'absent')
      } catch {
        // Leave state unchanged for caller to decide.
      } finally {
        asking.delete(pid)
      }
    })()
    asking.set(pid, pending)
  }
  await pending
  return e.state
}

async function bringUp(pid: string): Promise<void> {
  const e = entry(pid)
  if (e.state === 'preparing') return
  set(pid, 'preparing')
  try {
    await prepareProjectEnvironment(pid)
  } catch (error) {
    if (entries.get(pid) === e) set(pid, 'failed', error instanceof Error ? error.message : '')
  }
}

async function reset(pid: string, restart = true): Promise<boolean> {
  const e = entry(pid)
  if (e.resetting) return false
  e.resetting = true
  try {
    const res = await resetProjectEnvironment(pid, restart)
    if (entries.get(pid) !== e) return false
    e.resetGeneration += 1
    if (restart && res.preparing) {
      set(pid, 'preparing')
    } else if (restart) {
      await bringUp(pid)
    } else {
      set(pid, 'absent')
    }
    return true
  } catch (error) {
    if (entries.get(pid) === e) set(pid, 'failed', error instanceof Error ? error.message : '')
    return false
  } finally {
    e.resetting = false
  }
}

function join(pid: string) {
  const e = entry(pid)
  e.users += 1
  if (e.state === 'preparing') watchBringUp(pid)
}

function leave(pid: string) {
  const e = entries.get(pid)
  if (!e || --e.users > 0) return
  stopPolling(pid)
  entries.delete(pid)
}

export function useProjectEnvironment(projectId: () => string | null) {
  let joined: string | null = null
  watch(
    projectId,
    (pid) => {
      if (joined) leave(joined)
      joined = pid
      if (pid) join(pid)
    },
    { immediate: true }
  )
  onBeforeUnmount(() => {
    if (joined) leave(joined)
    joined = null
  })

  const current = computed(() => {
    const pid = projectId()
    return pid ? entries.get(pid) ?? null : null
  })
  const run = <T>(work: (pid: string) => T, otherwise: T): T => {
    const pid = projectId()
    return pid ? work(pid) : otherwise
  }

  return {
    state: computed<TaskEnvironmentState>(() => current.value?.state ?? 'unknown'),
    since: computed(() => current.value?.since ?? null),
    detail: computed(() => current.value?.detail ?? ''),
    resetting: computed(() => current.value?.resetting ?? false),
    resetGeneration: computed(() => current.value?.resetGeneration ?? 0),
    check: (fresh = false) => run((pid) => check(pid, fresh), Promise.resolve<TaskEnvironmentState>('unknown')),
    bringUp: () => run((pid) => bringUp(pid), Promise.resolve()),
    retry: () =>
      run((pid) => {
        set(pid, 'unknown')
        return bringUp(pid)
      }, Promise.resolve()),
    reset: (restart = true) => run((pid) => reset(pid, restart), Promise.resolve(false)),
  }
}
