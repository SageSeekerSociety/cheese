import type { DocEditPolicyMode, DocEditPolicyState } from '@/api'

import { onMounted, ref, watch } from 'vue'

import { holdRevealUntil } from '@/composables/useRevealGate'

import { getDocEditPolicy, setDocEditPolicy } from '@/api'
import { t } from '@/i18n'

export interface UseProjectDocEditPolicySettingsOptions {
  /** Only load while this section is active; omit to load on mount. */
  enabled?: () => boolean
  revealGate?: { hold: () => () => void }
}

export function useProjectDocEditPolicySettings(
  projectId: () => string,
  options: UseProjectDocEditPolicySettingsOptions = {}
) {
  const enabled = options.enabled ?? (() => true)
  const state = ref<DocEditPolicyState | null>(null)
  const error = ref('')
  const busy = ref(false)
  const settled = ref(false)
  let generation = 0
  let actionGeneration = 0
  let saveRevision = 0
  let inFlightSave: { projectId: string; promise: Promise<void> } | null = null

  async function load() {
    settled.value = false
    const current = ++generation
    const pid = projectId()
    error.value = ''
    try {
      // If a save for this project is still in flight (e.g. user left this
      // section and came right back before PUT resolved), wait for it so GET
      // observes the saved value rather than a stale snapshot.
      while (inFlightSave && inFlightSave.projectId === pid) {
        await inFlightSave.promise
        if (current !== generation) return
      }
      const revision = saveRevision
      const result = await getDocEditPolicy(pid)
      if (current === generation && revision === saveRevision) state.value = result
    } catch (e) {
      if (current === generation)
        error.value = e instanceof Error ? e.message : t('work.projectSettings.docEditPolicy.loadFailed')
    } finally {
      if (current === generation) settled.value = true
    }
  }

  async function choose(mode: DocEditPolicyMode) {
    if (!state.value || busy.value || mode === state.value.mode) return
    const pid = projectId()
    const current = ++actionGeneration
    busy.value = true
    error.value = ''
    let resolveSave!: () => void
    const done = new Promise<void>((resolve) => {
      resolveSave = resolve
    })
    const token = { projectId: pid, promise: done }
    inFlightSave = token
    try {
      const result = await setDocEditPolicy(pid, mode)
      if (current !== actionGeneration) return
      saveRevision++
      state.value = result
    } catch (e) {
      if (current === actionGeneration)
        error.value = e instanceof Error ? e.message : t('work.projectSettings.docEditPolicy.saveFailed')
    } finally {
      if (inFlightSave === token) inFlightSave = null
      resolveSave()
      if (current === actionGeneration) busy.value = false
    }
  }

  holdRevealUntil(() => settled.value, enabled, options.revealGate)
  onMounted(() => {
    if (enabled()) void load()
  })
  watch(enabled, (on) => {
    if (on) void load()
    else {
      generation++
      actionGeneration++
      settled.value = false
      state.value = null
      error.value = ''
      busy.value = false
    }
  })
  watch(projectId, () => {
    generation++
    actionGeneration++
    settled.value = false
    state.value = null
    error.value = ''
    busy.value = false
    if (enabled()) void load()
  })

  return { state, error, busy, load, choose }
}
