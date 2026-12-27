<!--
  The rendering half of Mine.vue, split out by `pnpm run scene:split`: props in,
  events out. The page keeps the route, the requests and the stores.
-->

<script setup lang="ts">
import type { Team } from '@/types'

import { getAvatarUrl } from '@/utils/materials'

import BaseButton from '@/components/base/BaseButton.vue'
import UserAvatar from '@/components/common/UserAvatar.vue'
import { t } from '@/i18n'

defineProps<{
  isLoadingMyTeams: boolean
  loadMyTeamsError: boolean
  myTeams: Team[]
}>()
const emit = defineEmits<{
  'fetch-my-teams': []
}>()
</script>

<template>
  <v-container class="teams-container" fluid>
    <v-row>
      <v-col cols="12">
        <v-card flat class="my-teams-card" :title="t('teams.mine.title')">
          <template #text>
            <Transition name="m-reveal">
              <div v-if="isLoadingMyTeams" class="d-flex flex-column align-center py-5">
                <v-progress-circular
                  indeterminate
                  color="primary"
                  :size="40"
                  :width="3"
                  class="mb-3"
                ></v-progress-circular>
                <p class="text-body-2 text-medium-emphasis text-center">{{ t('teams.mine.loading') }}</p>
              </div>

              <div v-else-if="loadMyTeamsError" class="d-flex flex-column align-center py-5">
                <v-avatar size="50" class="mb-3 bg-error-lighten-5">
                  <v-icon icon="mdi-alert-circle" size="large" color="error"></v-icon>
                </v-avatar>
                <p class="text-subtitle-1 font-weight-medium text-center mb-1">{{ t('teams.mine.loadFailed') }}</p>
                <p class="text-body-2 text-center text-medium-emphasis mb-3">{{ t('teams.mine.loadFailedHint') }}</p>
                <BaseButton kind="secondary" size="sm" prepend-icon="mdi-refresh" @click="emit('fetch-my-teams')">
                  {{ t('teams.mine.reload') }}
                </BaseButton>
              </div>

              <div v-else-if="!myTeams.length" class="d-flex flex-column align-center py-5">
                <v-avatar size="50" class="mb-3 bg-surface-light">
                  <v-icon icon="mdi-account-group" size="large" color="on-surface-variant"></v-icon>
                </v-avatar>
                <p class="text-subtitle-1 font-weight-medium text-center mb-1">{{ t('teams.mine.emptyTitle') }}</p>
                <p class="text-body-2 text-center text-medium-emphasis">{{ t('teams.mine.emptyHint') }}</p>
              </div>

              <v-list v-else class="my-teams-list pa-0">
                <v-list-item
                  v-for="team in myTeams"
                  :key="team.id"
                  :title="team.name"
                  :subtitle="team.intro"
                  data-user-content
                  :to="{ name: 'TeamsDetailDefault', params: { handle: team.handle } }"
                  rounded="md"
                  class="my-team-item mb-2"
                >
                  <template #prepend>
                    <UserAvatar
                      kind="org"
                      :avatar="getAvatarUrl(team.avatarId)"
                      :name="team.name"
                      size="40"
                      class="mr-3"
                    />
                  </template>
                  <template #append>
                    <v-icon icon="mdi-chevron-right" color="on-surface-variant"></v-icon>
                  </template>
                </v-list-item>
              </v-list>
            </Transition>
          </template>
        </v-card>
      </v-col>
    </v-row>
  </v-container>
</template>

<style scoped>
.my-teams-card {
  overflow: hidden;
}

.border {
  border: 1px solid rgba(var(--v-theme-on-surface), 0.08);
}

.my-team-item {
  transition:
    background-color var(--dur-quick) var(--ease-standard),
    border-color var(--dur-quick) var(--ease-standard);
  border: 1px solid transparent;
}

.my-team-item:hover {
  background-color: rgba(var(--v-theme-primary), 0.04);
  border-color: rgba(var(--v-theme-primary), 0.1);
}

.bg-error-lighten-5 {
  background-color: rgba(var(--v-theme-error), 0.1);
}
</style>
