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

  async function load() {
    settled.value = false
    const current = ++generation
    const revision = saveRevision
    error.value = ''
    try {
      const result = await getDocEditPolicy(projectId())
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
    const current = ++actionGeneration
    busy.value = true
    error.value = ''
    try {
      const result = await setDocEditPolicy(projectId(), mode)
      if (current !== actionGeneration) return
      saveRevision++
      state.value = result
    } catch (e) {
      if (current === actionGeneration)
        error.value = e instanceof Error ? e.message : t('work.projectSettings.docEditPolicy.saveFailed')
    } finally {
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
