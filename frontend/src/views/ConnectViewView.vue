<script setup lang="ts">
// The picture for the device approval page: the code, the sign-in hint, the
// name field and the approved card. Approving is not here — the container
// `ConnectView.vue` reads the address, prefills the proposed name and calls the
// backend. This half receives props and emits `approve`.
import type { DeviceApproval } from '@/cx_types'
import type { DeviceSandbox } from '@/types/deviceSandbox'

import { ref, watch } from 'vue'
import { I18nT } from 'vue-i18n'

import BaseButton from '@/components/base/BaseButton.vue'
import DeviceSandboxCallout from '@/components/DeviceSandboxCallout.vue'
import { t } from '@/i18n'

const props = defineProps<{
  code: string
  loggedIn: boolean
  loading: boolean
  error: string | null
  approved: DeviceApproval | null
  /** The name the cli proposed (this machine's hostname), or '' while unknown. */
  teams: import('@/types/devices').MyTeam[]
  proposedName: string
  /** What the approved machine said about giving a session a sandbox; null until it has answered. */
  sandbox?: DeviceSandbox | null
  sandboxChecking?: boolean
  /** It said it can after 重新检查, so the card says so. */
  sandboxFixed?: boolean
}>()

defineEmits<{
  approve: [name: string]
  recheck: []
}>()

const loginLink = { name: 'SignIn' }
const deviceName = ref('')
const teamId = defineModel<number | null>('teamId', { required: true })

// The container prefills the cli-proposed name once the lookup lands; keep the
// field in step with it so the human can just edit a real default.
watch(
  () => props.proposedName,
  (value) => {
    deviceName.value = value
  },
  { immediate: true }
)
</script>

<template>
  <div class="connect-page fill-height overflow-y-auto">
    <v-container class="py-8" style="max-width: 560px">
      <div class="mb-6">
        <!-- On phones the page title is in the top bar; do not repeat it here. -->
        <template v-if="$vuetify.display.mdAndUp">
          <div class="t-eyebrow mb-1">{{ t('project.connect.eyebrow') }}</div>
          <h1 class="t-page-title">{{ t('project.connect.title') }}</h1>
        </template>
        <div class="t-body c-muted mt-1">
          {{ t('project.connect.intro') }}
        </div>
      </div>

      <v-alert v-if="!code" type="warning" density="comfortable" class="mb-4">
        <i18n-t keypath="project.connect.noCode" tag="span" scope="global">
          <template #command><code>cheesehost link connect</code></template>
        </i18n-t>
      </v-alert>

      <v-alert v-else-if="!loggedIn" type="info" density="comfortable" class="mb-4">
        {{ t('project.connect.signInFirst') }}
        <template #append>
          <BaseButton kind="primary" size="sm" :to="loginLink">{{ t('project.connect.signIn') }}</BaseButton>
        </template>
      </v-alert>

      <v-card v-else-if="!approved" class="pa-4">
        <div class="t-caption c-muted mb-1">{{ t('project.connect.code') }}</div>
        <div class="device-code mb-4">{{ code || '—' }}</div>

        <v-select
          v-if="teams.length > 1"
          v-model="teamId"
          autocomplete="off"
          :items="teams"
          item-title="name"
          item-value="id"
          :label="t('project.connect.teamLabel')"
          variant="outlined"
          class="mb-4"
          hide-details
          :disabled="loading"
        />
        <v-text-field
          v-model="deviceName"
          autocomplete="off"
          :label="t('project.connect.nameLabel')"
          :placeholder="t('project.connect.namePlaceholder')"
          variant="outlined"
          density="comfortable"
          hide-details
          class="mb-3"
          :disabled="loading"
          @keyup.enter="$emit('approve', deviceName)"
        />

        <v-alert v-if="error" type="error" density="compact" class="mb-3">
          {{ error }}
        </v-alert>

        <BaseButton
          kind="primary"
          :loading="loading"
          :disabled="!code || teamId === null"
          block
          @click="$emit('approve', deviceName)"
        >
          {{ t('project.connect.approve') }}
        </BaseButton>
      </v-card>

      <v-card v-else class="connect-done">
        <div class="connect-done__head">
          <v-icon class="connect-done__mark" icon="mdi-check-circle-outline" size="24" aria-hidden="true" />
          <div>
            <h2 class="connect-done__title">{{ t('project.connect.bound', { name: approved.device_name }) }}</h2>
            <p class="connect-done__text">
              <i18n-t keypath="project.connect.finishing" tag="span" scope="global">
                <template #command><code>cheesehost link connect</code></template>
              </i18n-t>
            </p>
          </div>
        </div>
        <DeviceSandboxCallout
          v-if="sandbox && !sandbox.isolates"
          class="connect-done__sandbox"
          :sandbox="sandbox"
          :checking="sandboxChecking"
          title
          @recheck="$emit('recheck')"
        />
        <div v-else-if="sandbox && sandboxFixed" class="connect-done__fixed">
          <v-icon class="connect-done__fixed-mark" icon="mdi-check-circle" size="20" aria-hidden="true" />
          <div>
            <div class="connect-done__fixed-title">{{ t('teams.compute.sandbox.ok') }}</div>
            <div class="connect-done__text">{{ t('teams.compute.sandbox.okHint') }}</div>
          </div>
        </div>
        <v-alert v-if="error" type="error" density="compact" class="mt-4">{{ error }}</v-alert>
        <div class="connect-done__foot">
          <BaseButton
            kind="secondary"
            size="sm"
            :to="`/teams/${teams.find((team) => team.id === approved?.team_id)?.handle ?? ''}/compute`"
            >{{ t('project.connect.viewDevices') }}</BaseButton
          >
        </div>
      </v-card>
    </v-container>
  </div>
</template>

<style scoped>
.device-code {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 13px;
  word-break: break-all;
  background: var(--fill);
  padding: 8px 10px;
  border-radius: 6px;
}

.connect-done {
  padding: 20px;
}

.connect-done__head {
  display: flex;
  gap: 12px;
  align-items: flex-start;
}

.connect-done__mark {
  margin-top: 1px;
  color: var(--ok);
}

.connect-done__title {
  font-size: 15px;
  font-weight: 600;
  line-height: var(--lh-15);
  color: var(--ink);
}

.connect-done__text {
  margin-top: 2px;
  font-size: 13px;
  line-height: var(--lh-13);
  color: var(--muted);
}

.connect-done__text code {
  padding: 1px 5px;
  font-size: 13px;
  background: var(--fill);
  border-radius: var(--radius-sm);
}

.connect-done__sandbox {
  margin-top: 16px;
}

.connect-done__fixed {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  margin-top: 20px;
  padding-top: 16px;
  border-top: 1px solid var(--line);
}

.connect-done__fixed-mark {
  color: var(--ok);
}

.connect-done__fixed-title {
  font-size: 14px;
  font-weight: 600;
  line-height: var(--lh-14);
  color: var(--ok-ink);
}

.connect-done__foot {
  display: flex;
  justify-content: flex-end;
  margin-top: 20px;
}

@media (max-width: 767.98px) {
  .connect-done {
    padding: 16px;
  }
}
</style>
