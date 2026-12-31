<script setup lang="ts">
// Approve a device enrollment for one team; the team controls its compute.
import type { DeviceSandbox } from '@/types/deviceSandbox'
import type { DeviceApproval } from '../cx_types'

import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'

import { authToken, checkSandbox, connectDevice, deviceProposedName, listMyTeams, readSandbox } from '../api'
import { t } from '../i18n'
import { recentEnrollTeam } from '../lib/enrollTeam'

import ConnectViewView from './ConnectViewView.vue'

const route = useRoute()
const code = computed(() => String(route.query.code ?? ''))
// Approving binds the machine to a real account, so a token is required. If the
// human landed here from the cli link without a live session, send them to log
// in; the router brings them straight back here afterwards.
const loggedIn = computed(() => !!authToken())

const loading = ref(false)
const error = ref<string | null>(null)
const approved = ref<DeviceApproval | null>(null)
// The compute-node name, prefilled with the name the cli proposed (this machine's
// hostname) so the human sees a real default and can just edit it — never "unnamed".
const deviceName = ref('')
const teams = ref<import('@/types/devices').MyTeam[]>([])
const teamId = ref<number | null>(null)

// Prefill from the cli-proposed name (the device's hostname). Best-effort: if the
// lookup fails the field stays blank and the server still falls back to a real name.
onMounted(async () => {
  if (!code.value) return
  try {
    teams.value = (await listMyTeams()).filter(
      (team) => team.personal || team.role === 'OWNER' || team.role === 'ADMIN'
    )
    const from = recentEnrollTeam()
    const pick = teams.value.find((team) => team.id === from) ?? teams.value.find((team) => team.personal)
    teamId.value = (pick ?? teams.value[0])?.id ?? null
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : t('project.connect.failed')
  }
  try {
    const r = await deviceProposedName(code.value)
    if (r.device_name) deviceName.value = r.device_name
  } catch {
    // leave blank; approval still names the node from the server-side default
  }
})

async function approve(name: string) {
  if (!code.value) {
    error.value = t('project.connect.missingCode')
    return
  }
  loading.value = true
  error.value = null
  try {
    approved.value = await connectDevice(code.value, name.trim() || undefined, teamId.value ?? undefined)
    awaitSandbox(approved.value.device_id)
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('project.connect.failed')
  } finally {
    loading.value = false
  }
}

// Whether the machine can give a session a sandbox. It is asked as it connects,
// which `cheesehost link connect` does after this approval, so the page reads
// until the answer is there; one that has not come within a few minutes is
// left to the devices page.
const sandbox = ref<DeviceSandbox | null>(null)
const checking = ref(false)
// The machine said it can after 重新检查: the card says so, where a machine
// that could from the start gets nothing extra.
const sandboxFixed = ref(false)
const SANDBOX_READ_EVERY_MS = 3000
const SANDBOX_READS = 60
let sandboxTimer: number | undefined
let left = false
function awaitSandbox(deviceId: string, reads = SANDBOX_READS) {
  sandboxTimer = window.setTimeout(async () => {
    const answer = await readSandbox(deviceId).catch(() => null)
    // A read still on its way when the page was left starts no further one.
    if (left) return
    if (answer) sandbox.value = answer
    else if (reads > 1) awaitSandbox(deviceId, reads - 1)
  }, SANDBOX_READ_EVERY_MS)
}
onBeforeUnmount(() => {
  left = true
  window.clearTimeout(sandboxTimer)
})

async function recheck() {
  if (!approved.value) return
  error.value = null
  checking.value = true
  try {
    const answer = await checkSandbox(approved.value.device_id)
    if (answer) {
      sandboxFixed.value = answer.isolates
      sandbox.value = answer
    }
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('teams.compute.sandbox.recheckFailed')
  } finally {
    checking.value = false
  }
}
</script>

<template>
  <ConnectViewView
    v-model:team-id="teamId"
    :teams="teams"
    :code="code"
    :logged-in="loggedIn"
    :loading="loading"
    :error="error"
    :approved="approved"
    :proposed-name="deviceName"
    :sandbox="sandbox"
    :sandbox-checking="checking"
    :sandbox-fixed="sandboxFixed"
    @approve="approve"
    @recheck="recheck"
  />
</template>
