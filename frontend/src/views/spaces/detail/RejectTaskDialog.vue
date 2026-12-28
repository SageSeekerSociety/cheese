<script setup lang="ts">
// 驳回一道题：写一句理由再驳回。理由是作者改题的唯一依据，所以空着交不了；没交上去时
// 框留着、写好的理由也留着，原因写在框里。
import type { Task } from '@/types'

import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import AdaptiveDialog from '@/components/common/AdaptiveDialog.vue'

const props = defineProps<{
  /** 正在驳回的那一道；没有就是框关着。 */
  task: Task | null
  saving: boolean
  error: string
}>()
const emit = defineEmits<{ close: []; submit: [reason: string] }>()

const { t } = useI18n()

const reason = ref('')
// 框关上还有一段收起的动画，标题留到收完。
const name = ref('')
watch(
  () => props.task,
  (task) => {
    if (!task) return
    reason.value = ''
    name.value = task.name
  },
  { immediate: true }
)

// 框一打开就能直接写。
const field = ref<{ focus: () => void } | null>(null)
watch(field, (el) => el?.focus())
</script>

<template>
  <AdaptiveDialog
    :model-value="!!task"
    :title="t('spaces.detail.auditTasks.rejectTitle', { name })"
    :primary-label="t('spaces.detail.auditTasks.reject')"
    primary-danger
    :primary-loading="saving"
    :primary-disabled="!reason.trim()"
    :close-disabled="saving"
    @update:model-value="!$event && emit('close')"
    @primary="emit('submit', reason.trim())"
  >
    <v-textarea
      ref="field"
      v-model="reason"
      autocomplete="off"
      :label="t('spaces.detail.auditTasks.rejectReason')"
      :disabled="saving"
      :error-messages="error || undefined"
      rows="3"
      variant="outlined"
      hide-details="auto"
    />
  </AdaptiveDialog>
</template>
