<script setup lang="ts">
import type { MyDevice } from '@/types/devices'
import type { DeviceSandbox } from '@/types/deviceSandbox'

import { computed, inject, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import ComputeView from './ComputeView.vue'

import { checkSandbox, listTeamDevices, renameMyDevice, unbindMyDevice } from '@/api'
import { t } from '@/i18n'
import { teamDataInjectionKey } from '@/keys'
import { desktopBridge, deviceFlow, requestConnecting } from '@/lib/desktop'
import { rememberEnrollTeam } from '@/lib/enrollTeam'
import { isForbidden, loadFailureReason } from '@/lib/loadFailure'
import { useDialog } from '@/plugins/dialog'
import { keys } from '@/query/keys'
import { fromSnapshot } from '@/query/snapshot'

const { confirm } = useDialog()
const team = inject(teamDataInjectionKey, ref())
const teamId = computed(() => team.value?.id ?? 0)
const devices = ref<MyDevice[]>([])
const canManage = ref(false)
const loading = ref(false)
const error = ref<string | null>(null)
const loadError = ref<unknown>(null)
const busy = ref<string | null>(null)
const checking = ref<string | null>(null)
const desktop = !!desktopBridge()
const command = computed(
  () =>
    `curl -fsSL ${window.location.origin}/connector/install.sh | sh\ncheesehost --profile team-${teamId.value} link connect ${window.location.origin}/connector`
)
const windowsCommand = computed(
  () =>
    `irm ${window.location.origin}/connector/install.ps1 | iex\ncheesehost --profile team-${teamId.value} link connect ${window.location.origin}/connector`
)

// 能不能给会话沙箱，是电脑连上时自己答的；机主照提示里的命令补上之后，
// 管理员打开这一页时让在线的电脑再答一次，不必等它重连，答完换上新答案。
function keepSandbox(id: string, sandbox: DeviceSandbox | null) {
  devices.value = devices.value.map((device) => (device.device_id === id ? { ...device, sandbox } : device))
}
function recheckSandboxes(list: MyDevice[]) {
  for (const { device_id: id, online } of list) {
    if (online)
      checkSandbox(id)
        .then((sandbox) => keepSandbox(id, sandbox))
        .catch(() => {})
  }
}
// 「重新检查」：等这台电脑答完，在原地换上结果。
async function recheck(device: MyDevice) {
  error.value = null
  checking.value = device.device_id
  try {
    keepSandbox(device.device_id, await checkSandbox(device.device_id))
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : t('teams.compute.sandbox.recheckFailed')
  } finally {
    checking.value = null
  }
}

let loadSeq = 0
async function load(fresh = false) {
  const id = teamId.value
  const seq = ++loadSeq
  if (!id) {
    devices.value = []
    canManage.value = false
    loading.value = false
    loadError.value = null
    return
  }
  loading.value = true
  loadError.value = null
  try {
    const read = () => listTeamDevices(id)
    const result = fresh ? await read() : await fromSnapshot(keys.teamDevices(id), read)
    if (seq !== loadSeq || teamId.value !== id) return
    devices.value = result.devices
    canManage.value = result.can_manage
    if (!fresh && result.can_manage) recheckSandboxes(result.devices)
  } catch (cause) {
    if (seq !== loadSeq || teamId.value !== id) return
    loadError.value = cause
  } finally {
    if (seq === loadSeq && teamId.value === id) loading.value = false
  }
}

// 「接入设备」开着时，人多半在别的终端里跑命令：隔几秒悄悄重读一次，批准了的设备自己出现。
// 读不到就等下一次，不动屏幕上的列表。
const adding = ref(false)
const WATCH_EVERY_MS = 5000
let watchTimer: number | undefined
async function readQuietly() {
  const id = teamId.value
  if (!id || loading.value || document.hidden) return
  const seq = loadSeq
  const result = await listTeamDevices(id).catch(() => null)
  if (!result || seq !== loadSeq || teamId.value !== id) return
  devices.value = result.devices
  canManage.value = result.can_manage
}
watch([adding, teamId], ([open, id]) => {
  window.clearInterval(watchTimer)
  if (!open || !id) return
  rememberEnrollTeam(id)
  watchTimer = window.setInterval(() => void readQuietly(), WATCH_EVERY_MS)
})
onBeforeUnmount(() => window.clearInterval(watchTimer))

async function rename(device: MyDevice, name: string) {
  if (!name.trim() || name.trim() === device.name) return
  // A message left from an earlier action must not stand for this attempt: the dialog closes only on a clean finish.
  error.value = null
  busy.value = device.device_id
  try {
    await renameMyDevice(device.device_id, name.trim())
    await load(true)
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : t('account.devices.renameFailed')
  } finally {
    busy.value = null
  }
}
async function remove(device: MyDevice) {
  if (
    !(await confirm(t('teams.compute.removeConfirm', { name: device.name }), {
      danger: true,
      confirmLabel: t('teams.compute.remove'),
    }).wait())
  )
    return
  busy.value = device.device_id
  try {
    await unbindMyDevice(device.device_id)
    await load(true)
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : t('teams.compute.removeMachineFailed')
  } finally {
    busy.value = null
  }
}
onMounted(() => void load())
watch(teamId, () => void load())
watch(
  () => deviceFlow.stage,
  (stage) => {
    if (stage === 'done') void load(true)
  }
)
</script>

<template>
  <ComputeView
    v-model:error="error"
    v-model:adding="adding"
    :devices="devices"
    :personal="!!team?.personal"
    :can-manage="canManage"
    :loading="loading"
    :load-failed="loadError !== null"
    :reason="loadFailureReason(loadError)"
    :forbidden="isForbidden(loadError)"
    :busy="busy"
    :checking="checking"
    :desktop="desktop"
    :command="command"
    :windows-command="windowsCommand"
    @load="load(true)"
    @rename="rename"
    @remove-machine="remove"
    @recheck="recheck"
    @connect="requestConnecting(teamId)"
  />
</template>
