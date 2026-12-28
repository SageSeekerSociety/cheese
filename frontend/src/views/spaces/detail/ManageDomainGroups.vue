<template>
  <ManageDomainGroupsView
    v-model:open="dialogOpen"
    :domain-groups="domainGroups"
    :loading="loading"
    :saving="saving"
    :failed="failed"
    :error-reason="errorReason"
    :forbidden="forbidden"
    @retry="fetchDomainGroups"
    @submit="submitGroup"
    @delete="deleteGroup"
  />
</template>

<script setup lang="ts">
// 域名组管理这一页的容器：按空间读列表、增删改、失败时重读。画面在
// `ManageDomainGroupsView.vue`（场景规则见 docs/manual/dev/scenes.md）。
import type { DomainGroupValues } from './ManageDomainGroupsView.vue'

import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import { storeToRefs } from 'pinia'

import { useSpaceData } from '@/composables/useSpaceData'

import ManageDomainGroupsView from './ManageDomainGroupsView.vue'

import { axiosErrorMessage } from '@/api/axiosHttp'
import { SpacesApi } from '@/api/spaces'
import { isForbidden, loadFailureReason } from '@/lib/loadFailure'
import { toast } from '@/lib/toast'
import { useSpaceStore } from '@/stores/space'

const { t } = useI18n()
const route = useRoute()

const spaceId = Number(route.params.spaceId)

const spaceStore = useSpaceStore()
const spaceData = useSpaceData()
const { domainGroups } = storeToRefs(spaceStore)

const loading = ref(false)
const saving = ref(false)
const dialogOpen = ref(false)

// 一组都没读到才整块换成读失败；手上有东西可显示时不动它（同 `ManageCategories.vue`）。
const readError = ref<unknown>(null)
const failed = computed(() => readError.value !== null && domainGroups.value.length === 0)
const errorReason = computed(() => loadFailureReason(readError.value))
const forbidden = computed(() => isForbidden(readError.value))

async function fetchDomainGroups() {
  loading.value = true
  readError.value = await spaceData.fetchDomainGroups(spaceId)
  loading.value = false
}

const submitGroup = async (payload: { id: number | null; values: DomainGroupValues }) => {
  saving.value = true
  try {
    const body = {
      name: payload.values.name,
      description: payload.values.description || null,
      domains: payload.values.domains.filter((d) => d.trim() !== ''),
    }

    if (payload.id !== null) {
      await SpacesApi.updateDomainGroup(spaceId, payload.id, body)
    } else {
      await SpacesApi.createDomainGroup(spaceId, body)
    }
    dialogOpen.value = false
    await fetchDomainGroups()
  } catch (error) {
    toast.error(axiosErrorMessage(error, t('spaces.domainGroups.saveFailed')))
  } finally {
    saving.value = false
  }
}

async function deleteGroup(groupId: number) {
  try {
    await SpacesApi.deleteDomainGroup(spaceId, groupId)
    await fetchDomainGroups()
  } catch (error) {
    toast.error(axiosErrorMessage(error, t('spaces.domainGroups.deleteFailed')))
  }
}

onMounted(() => {
  fetchDomainGroups()
})
</script>
