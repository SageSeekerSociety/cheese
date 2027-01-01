// The current user's isolated PTY terminal tabs in a project's shared environment.
import type { TerminalName } from './useTaskTerminals'

import { ref, watch } from 'vue'

import { closeProjectTerminal, listProjectTerminals } from '@/api'

function newId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(8))
  return 'p' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
}

export function useProjectTerminals(projectId: () => string | null, enabled: () => boolean) {
  const ids = ref<string[]>([])
  const names = ref<Record<string, TerminalName>>({})
  let asked: string | null = null

  async function load(pid: string) {
    asked = pid
    try {
      const found = await listProjectTerminals(pid)
      if (asked !== pid) return
      const listed = found.terminals.map((shell) => shell.id)
      for (const shell of found.terminals) named(shell.id, { number: shell.number, program: shell.program })
      const merged = [...listed, ...ids.value.filter((id) => !listed.includes(id))]
      ids.value = merged.length ? merged : [newId()]
    } catch {
      if (!ids.value.length) ids.value = [newId()]
    }
  }

  watch(
    () => (enabled() ? projectId() : null),
    (pid) => {
      ids.value = []
      names.value = {}
      asked = null
      if (pid) void load(pid)
    },
    { immediate: true }
  )

  function named(id: string, name: Partial<TerminalName>) {
    const before = names.value[id] ?? { program: null }
    names.value = { ...names.value, [id]: { ...before, ...name, number: name.number ?? before.number } }
  }

  function add(): string {
    const id = newId()
    ids.value = [...ids.value, id]
    return id
  }

  function close(id: string) {
    ids.value = ids.value.filter((known) => known !== id)
    const pid = projectId()
    if (pid) void closeProjectTerminal(pid, id).catch(() => undefined)
  }

  /** Replace existing tab list with a single fresh shell after an environment reset. */
  function resetTabs(): string {
    names.value = {}
    const fresh = newId()
    ids.value = [fresh]
    return fresh
  }

  return { ids, names, named, add, close, resetTabs }
}
