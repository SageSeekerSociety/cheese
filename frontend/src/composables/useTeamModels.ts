import type { AccountConnectionInput } from '@/types/modelConnections'
import type { AccountConnection, ModelConnection } from '@/types/modelConnections'

import { computed, inject, onMounted, ref, watch } from 'vue'

import { useSaveState } from '@/composables/useSaveState'

import {
  addAccountConnection,
  checkAccountConnection,
  checkModelConnection,
  listModelConnections,
  type PersonalConnectionChoice,
  personalConnectionChoices,
  putPersonalResource,
  removeAccountConnection,
  removePersonalResource,
  renameAccountConnection,
  renameModelConnection,
  revokeModelConnection,
  setConnectionModels,
  startTeamClaudeLogin,
} from '@/api/modelConnections'
import { t } from '@/i18n'
import { teamDataInjectionKey } from '@/keys'
import { desktopBridge } from '@/lib/desktop'
import { toast } from '@/lib/toast'

export function useTeamModels() {
  const team = inject(teamDataInjectionKey, ref())
  const teamId = computed(() => team.value?.id ?? 0)
  const connections = ref<ModelConnection[]>([])
  const held = ref<AccountConnection[]>([])
  const personalChoices = ref<PersonalConnectionChoice[]>([])
  const platformModels = ref<{ id: string; label: string }[]>([])
  const canManage = ref(false)
  const loading = ref(false)
  const error = ref<string | null>(null)
  const busy = ref('')
  const saved = ref(0)
  const loginCommand = ref<string | null>(null)
  const bridge = desktopBridge()
  let generation = 0

  async function load() {
    const id = teamId.value
    const read = ++generation
    if (!id) return
    loading.value = true
    error.value = null
    try {
      const [models, personal] = await Promise.all([listModelConnections(id), personalConnectionChoices(id)])
      if (read !== generation) return
      connections.value = models.connections
      held.value = models.account_connections
      platformModels.value = models.platform_models
      canManage.value = models.can_manage
      personalChoices.value = personal.connections
    } catch (cause) {
      if (read === generation)
        error.value = cause instanceof Error ? cause.message : t('account.modelConnections.loadFailed')
    } finally {
      if (read === generation) loading.value = false
    }
  }

  async function act(key: string, action: () => Promise<unknown>) {
    busy.value = key
    try {
      await action()
      saved.value += 1
    } catch (cause) {
      toast.error(cause instanceof Error ? cause.message : t('account.modelConnections.actionFailed'))
    } finally {
      busy.value = ''
      await load()
    }
  }

  // 「保存模型」就在那份连接旁边说存好了没有。它不算表单，开着的表单不跟着关。
  const modelsSave = useSaveState()
  const modelsFor = ref('')
  async function setModels(id: string, models: string[], onDevice: boolean) {
    if (modelsSave.saving.value) return
    modelsSave.reset()
    modelsFor.value = id
    await modelsSave.run(() => setConnectionModels(teamId.value, id, models, onDevice))
    await load()
  }

  async function login() {
    await act('login', async () => {
      const result = await startTeamClaudeLogin(teamId.value)
      loginCommand.value = null
      if (bridge?.modelCredentialLogin) {
        const profiles = await bridge.enrollmentProfiles()
        const profile = Object.values(profiles)[0] ?? 'default'
        await bridge.claudeLogin(null, () => {}, profile, result)
      } else {
        loginCommand.value = result.command
      }
    })
  }

  onMounted(load)
  watch(teamId, () => {
    connections.value = []
    held.value = []
    personalChoices.value = []
    loginCommand.value = null
    void load()
  })

  return {
    refresh: load,
    teamId,
    connections,
    held,
    personalChoices,
    addPersonal: (id: string) => act('personal', () => putPersonalResource(teamId.value, id)),
    removePersonal: (id: string) => act(`${id}:remove`, () => removePersonalResource(teamId.value, id)),
    platformModels,
    canManage,
    loading,
    error,
    busy,
    saved,
    loginCommand,
    login,
    recheck: (id: string) =>
      act(`${id}:check`, async () => {
        const before = connections.value.find((c) => c.id === id)?.checked_at
        const after = await checkModelConnection(teamId.value, id)
        // 电脑没答上来时，服务端回的是它上次说的那份：检查时间没动，就不算检查过。
        if (after && !after.logged_in) toast.error(t('account.modelConnections.checkSignedOut'))
        else if (!after || after.checked_at === before) toast.error(t('account.modelConnections.checkNoAnswer'))
        else toast.success(t('account.modelConnections.checked'))
      }),
    revoke: (id: string) =>
      act(`${id}:revoke`, async () => {
        await revokeModelConnection(teamId.value, id)
        toast.success(t('account.modelConnections.removed'))
      }),
    addHeld: (input: AccountConnectionInput) => act('add', () => addAccountConnection(teamId.value, input)),
    checkHeld: (id: string) =>
      act(`${id}:check`, async () => {
        const after = await checkAccountConnection(teamId.value, id)
        if (after.check_error) toast.error(t('account.modelConnections.checkFailed', { reason: after.check_error }))
        else toast.success(t('account.modelConnections.checked'))
      }),
    renameHeld: (id: string, name: string) =>
      act(`${id}:rename`, async () => {
        await renameAccountConnection(teamId.value, id, name)
        toast.success(t('account.modelConnections.renamed'))
      }),
    renameDevice: (id: string, name: string) =>
      act(`${id}:rename`, async () => {
        await renameModelConnection(teamId.value, id, name)
        toast.success(t('account.modelConnections.renamed'))
      }),
    removeHeld: (id: string) => act(`${id}:revoke`, () => removeAccountConnection(teamId.value, id)),
    setModels,
    modelsSave: computed(() => ({
      id: modelsFor.value,
      saving: modelsSave.saving.value,
      saved: modelsSave.saved.value,
      error: modelsSave.error.value,
    })),
  }
}
