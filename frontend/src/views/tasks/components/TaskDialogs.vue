<template>
  <!-- Real-name verification dialog -->
  <AdaptiveDialog
    :model-value="verifyInfoDialogOpen"
    :title="startsDirectly ? t('tasks.verifyDialog.titleStart') : t('tasks.verifyDialog.titleApply')"
    :primary-label="startsDirectly ? t('tasks.verifyDialog.confirmStart') : t('tasks.verifyDialog.confirmApply')"
    :primary-loading="joinBusy"
    :primary-disabled="joinBusy"
    :close-disabled="joinBusy"
    persistent
    @update:model-value="handleCloseVerify"
    @primary="submitVerifyForm"
  >
    <p v-if="teamName" class="text-body-1 mb-2" data-user-content>
      {{ t('tasks.verifyDialog.asTeam', { name: teamName }) }}
    </p>
    <div class="text-body-1 mb-4">
      <template v-if="taskData?.requireRealName">
        {{ t('tasks.verifyDialog.introRealName') }}
      </template>
      <template v-else>{{ t('tasks.verifyDialog.intro') }}</template>
    </div>

    <!-- Info card - shown only when real name is required -->
    <v-card
      v-if="taskData?.requireRealName"
      class="mb-4 info-alert-card"
      variant="flat"
      rounded="lg"
      color="surface-light"
    >
      <v-card-text class="pa-3">
        <div class="d-flex align-start">
          <v-avatar size="36" color="info" class="mr-3 info-avatar">
            <!-- 状态色底上的反白图标一律用 surface：这些底色深色下会提亮，白色会糊住 -->
            <v-icon icon="mdi-account-details" color="surface" size="20"></v-icon>
          </v-avatar>
          <div>
            <div class="text-subtitle-2 font-weight-medium mb-1">
              {{ t('tasks.verifyDialog.realNameConfirmTitle') }}
            </div>
            <p class="text-body-2 mb-0">
              {{ t('tasks.verifyDialog.realNameConfirmBody') }}
            </p>
          </div>
        </div>
      </v-card-text>
    </v-card>

    <v-tooltip v-if="taskData?.teamLockingPolicy === 'LOCK_ON_APPROVAL'" location="top">
      <template #activator="{ props }">
        <v-card
          class="mb-4 info-alert-card cursor-pointer"
          variant="flat"
          rounded="lg"
          color="surface-light"
          v-bind="props"
        >
          <v-card-text class="pa-3">
            <div class="d-flex align-center">
              <v-avatar size="36" color="warning" class="mr-3 warning-avatar">
                <v-icon icon="mdi-lock-check" color="surface" size="18"></v-icon>
              </v-avatar>
              <div class="flex-grow-1">
                <span class="text-body-2">{{ t(said.lockNotice) }}</span>
              </div>
              <v-icon size="small" color="info">mdi-information-outline</v-icon>
            </div>
          </v-card-text>
        </v-card>
      </template>
      <div class="pa-2">
        <div class="text-subtitle-2 font-weight-medium mb-1">{{ t('tasks.verifyDialog.lockTitle') }}</div>
        <p class="text-body-2 mb-0">
          •
          <i18n-t scope="global" :keypath="said.lockLine1" tag="span">
            <template #locked>
              <strong>{{ t('tasks.verifyDialog.locked') }}</strong>
            </template>
          </i18n-t>
          <br />
          • {{ t('tasks.verifyDialog.lockLine2') }}<br />
          • {{ t(said.lockLine3) }}
        </p>
      </div>
    </v-tooltip>

    <v-tooltip v-else-if="taskData?.submitterType === 'TEAM'" location="top">
      <template #activator="{ props }">
        <v-card
          class="mb-4 info-alert-card cursor-pointer"
          variant="flat"
          rounded="lg"
          color="surface-light"
          v-bind="props"
        >
          <v-card-text class="pa-3">
            <div class="d-flex align-center">
              <v-avatar size="36" color="info" class="mr-3 info-avatar">
                <v-icon icon="mdi-account-group" color="surface" size="18"></v-icon>
              </v-avatar>
              <span class="text-body-2">{{ t(said.rosterRecorded) }}</span>
              <v-icon size="small" color="info" class="ms-auto">mdi-information-outline</v-icon>
            </div>
          </v-card-text>
        </v-card>
      </template>
      <div class="pa-2">
        <div class="text-subtitle-2 font-weight-medium mb-1">{{ t('tasks.verifyDialog.rosterTitle') }}</div>
        <p class="text-body-2 mb-0">
          • {{ t(said.rosterLine1) }}<br />
          • {{ t(said.rosterLine2) }}
        </p>
      </div>
    </v-tooltip>

    <VerifyInfoFormComponent
      ref="verifyInfoFormRef"
      data-role="verify-info-form"
      :require-real-name="taskData?.requireRealName ?? false"
      :ask-reason="!startsDirectly"
      :account-email="AccountService.user?.email"
      @submit="handleSubmitVerify"
    />
    <div class="privacy-consent">
      <v-checkbox
        v-if="taskData?.requireRealName"
        v-model="privacyAgreedProxy"
        color="primary"
        hide-details
        class="privacy-checkbox"
        density="compact"
      >
        <template #label>
          <div class="d-flex align-center">
            <i18n-t scope="global" keypath="tasks.verifyDialog.consent" tag="span">
              <template #statement>
                <!-- A button, so Tab and Enter open the statement; .stop.prevent keeps the checkbox from toggling. -->
                <button
                  type="button"
                  class="text-primary font-weight-medium privacy-link"
                  @click.stop.prevent="directShowPrivacy"
                >
                  {{ t('tasks.verifyDialog.privacyStatement') }}
                </button>
              </template>
            </i18n-t>
            <v-tooltip location="end" max-width="300">
              <template #activator="{ props }">
                <v-icon size="small" color="primary" class="ms-1" v-bind="props"> mdi-information-outline </v-icon>
              </template>
              <span>{{ t('tasks.verifyDialog.privacyTip') }}</span>
            </v-tooltip>
          </div>
        </template>
      </v-checkbox>
    </div>

    <!-- The task's mentors join the project starting makes (#3830): asked when
         starting, which on a task applied for is after approval, not here. -->
    <TaskMentorNotice v-if="startsDirectly && taskData?.mentors?.length" :names="mentorNames" class="mb-4" />

    <!-- Before confirming, lay out what will be inherited (#944): the resource
         pack, the composed guidance (and which layer it came from), and the
         materials that will be carried. This is the page to see before deciding. -->
    <TaskInheritance :inheritance="inheritance" :loading="inheritanceLoading" />
    <p v-if="joinError" role="alert" class="t-body c-danger join-error">{{ joinError }}</p>
  </AdaptiveDialog>

  <!-- Starting an approved application: this makes the project, so the mentors are asked here. -->
  <AdaptiveDialog
    :model-value="startDialogOpen"
    :title="t('tasks.verifyDialog.titleStart')"
    :primary-label="t('tasks.verifyDialog.confirmStart')"
    :primary-loading="joinBusy"
    :primary-disabled="joinBusy"
    :close-disabled="joinBusy"
    @update:model-value="startDialogOpen = $event"
    @primary="confirmStart"
  >
    <p class="text-body-1 mb-4">{{ t('tasks.verifyDialog.startIntro') }}</p>
    <TaskMentorNotice v-if="taskData?.mentors?.length" :names="mentorNames" class="mb-4" />
    <TaskInheritance :inheritance="inheritance" :loading="inheritanceLoading" />
    <p v-if="joinError" role="alert" class="t-body c-danger join-error">{{ joinError }}</p>
  </AdaptiveDialog>

  <!-- 隐私声明对话框 -->
  <v-dialog
    v-if="taskData?.requireRealName"
    :model-value="privacyDialogOpen"
    max-width="560"
    scrollable
    @update:model-value="handleCancelPrivacy"
  >
    <v-card rounded="lg">
      <v-card-title class="d-flex align-center px-4 pt-4 pb-2">
        <v-icon color="primary" class="mr-3" size="28">mdi-shield-check</v-icon>
        <span class="text-h5 font-weight-medium">{{ t('tasks.verifyDialog.privacyTitle') }}</span>
      </v-card-title>

      <v-card-text class="px-4 pb-2">
        <p class="text-subtitle-2 font-weight-medium mb-4">{{ t('tasks.verifyDialog.privacyIntro') }}</p>

        <!-- 隐私信息保护区域 -->
        <PrivacyProtectionInfo />
      </v-card-text>

      <v-card-actions class="pa-4 pt-2">
        <v-spacer></v-spacer>
        <BaseButton v-if="!fromSubmit" kind="ghost" @click="handleCancelPrivacy">{{
          t('tasks.verifyDialog.understood')
        }}</BaseButton>
        <template v-else>
          <BaseButton kind="ghost" @click="handleCancelPrivacy">{{ t('tasks.verifyDialog.notNow') }}</BaseButton>
          <BaseButton kind="primary" @click="confirmPrivacy">{{ t('tasks.verifyDialog.agreeAndJoin') }}</BaseButton>
        </template>
      </v-card-actions>
    </v-card>
  </v-dialog>

  <!-- 新增队伍选择对话框 -->
  <TeamSelectionDialog
    :open="teamSelectionDialogOpen"
    :task-data="taskData"
    :available-teams="availableTeams"
    :loading="loadingTeams"
    @close="handleCloseTeamSelection"
    @select="handleSelectTeam"
  />

  <!-- 退出小队对话框 -->
  <LeaveTeamDialog
    :open="leaveTeamDialogOpen"
    :task-data="taskData"
    :loading="loadingTeams"
    :joined-teams="joinedTeams"
    :selected-team-id="selectedLeaveTeamId"
    @close="handleCancelLeaveTeam"
    @select="handleSelectLeaveTeam"
    @confirm="handleConfirmLeaveTeam"
  />
</template>

<script setup lang="ts">
import type { Task, Team, TeamTaskEligibility } from '@/types'

import { computed, defineAsyncComponent, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { useTaskInheritance } from '../composables/useTaskInheritance'
import { useEvents } from '../events'

import TaskInheritance from './TaskInheritance.vue'

import BaseButton from '@/components/base/BaseButton.vue'
import AdaptiveDialog from '@/components/common/AdaptiveDialog.vue'
import TaskMentorNotice from '@/components/tasks/TaskMentorNotice.vue'
import { userName } from '@/lib/agentNames'
import AccountService from '@/services/account'

const { t } = useI18n()

// 组件
const VerifyInfoFormComponent = defineAsyncComponent(() => import('@/components/tasks/VerifyInfoForm.vue'))
const PrivacyProtectionInfo = defineAsyncComponent(() => import('./PrivacyProtectionInfo.vue'))
const TeamSelectionDialog = defineAsyncComponent(() => import('./TeamSelectionDialog.vue'))
const LeaveTeamDialog = defineAsyncComponent(() => import('./LeaveTeamDialog.vue'))

// 只保留必要的props
const props = defineProps<{
  taskData: Task | null
  availableTeams: TeamTaskEligibility[]
  loadingTeams: boolean
  joinedTeams: Team[]
  selectedLeaveTeamId: number | null
  participationInfo: any
}>()

// 使用事件总线
const events = useEvents()

// 领取确认框里那份「会继承什么」(#944)。`taskData` 先是 null（详情还没回来），
// 到位后 watch 自己会去取。
const { inheritance, loading: inheritanceLoading } = useTaskInheritance(() => props.taskData?.id)

// 各种对话框的状态
// 这道题点名的导师，按昵称连成一句（#3830）。
/** 直接开始的题没有申请：不问申请理由，队伍在开始做的那一刻锁定、记名单。 */
const startsDirectly = computed(() => props.taskData?.startMode === 'DIRECT')
/** 每一句按开始方式取：直接开始的题说「开始做这道题后」，申请制的题说「申请通过后」。 */
const said = computed(() =>
  startsDirectly.value
    ? {
        lockNotice: 'tasks.verifyDialog.lockNoticeStart',
        lockLine1: 'tasks.verifyDialog.lockLine1Start',
        lockLine3: 'tasks.verifyDialog.lockLine3Start',
        rosterRecorded: 'tasks.verifyDialog.rosterRecordedStart',
        rosterLine1: 'tasks.verifyDialog.rosterLine1Start',
        rosterLine2: 'tasks.verifyDialog.rosterLine2Start',
      }
    : {
        lockNotice: 'tasks.verifyDialog.lockNotice',
        lockLine1: 'tasks.verifyDialog.lockLine1',
        lockLine3: 'tasks.verifyDialog.lockLine3',
        rosterRecorded: 'tasks.verifyDialog.rosterRecorded',
        rosterLine1: 'tasks.verifyDialog.rosterLine1',
        rosterLine2: 'tasks.verifyDialog.rosterLine2',
      }
)

const mentorNames = computed(() => (props.taskData?.mentors ?? []).map((m) => userName(m) || m.handle).join('、'))
/** 以哪个团队参与：只有一个能选时直接到确认这一步，这里写明是哪个。 */
const teamId = ref<number | null>(null)
const teamName = computed(() =>
  props.taskData?.submitterType === 'TEAM'
    ? props.availableTeams.find(({ team }) => team.id === teamId.value)?.team.name
    : undefined
)
const verifyInfoDialogOpen = ref(false)
const startDialogOpen = ref(false)
const privacyDialogOpen = ref(false)
const teamSelectionDialogOpen = ref(false)
const leaveTeamDialogOpen = ref(false)
const privacyAgreed = ref(false)
const fromSubmit = ref(false)
/** 领取、申请、开始做的请求在路上；没成时的原因。成了由发请求的一方关框（`useTaskParticipation`）。 */
const joinBusy = ref(false)
const joinError = ref('')

// 组件引用
const verifyInfoFormRef = ref<InstanceType<typeof VerifyInfoFormComponent> | null>(null)

// 监听对话框状态变化
onMounted(() => {
  events.on('verify-dialog-open', (value) => {
    verifyInfoDialogOpen.value = value
    if (value) joinError.value = ''
  })

  events.on('select-team', (id) => {
    teamId.value = id
  })

  events.on('start-dialog-open', (value) => {
    startDialogOpen.value = value
    if (value) joinError.value = ''
  })

  events.on('join-state', ({ busy, error }) => {
    joinBusy.value = busy
    joinError.value = error
  })

  events.on('privacy-dialog-open', (value) => {
    privacyDialogOpen.value = value
  })

  events.on('team-selection-dialog-open', (value) => {
    teamSelectionDialogOpen.value = value
  })

  events.on('leave-team-dialog-open', (value) => {
    leaveTeamDialogOpen.value = value
  })

  events.on('show-privacy', () => {
    privacyDialogOpen.value = true
  })

  events.on('privacy-agreed-change', (value) => {
    privacyAgreed.value = value
  })

  events.on('set-from-submit', (value) => {
    fromSubmit.value = value
  })
})

const privacyAgreedProxy = computed({
  get: () => privacyAgreed.value,
  set: (value) => {
    if (privacyAgreed.value !== value) {
      privacyAgreed.value = value
      events.emit('privacy-agreed-change', value)
    }
  },
})

// 提交表单
const submitVerifyForm = async () => {
  // 如果需要实名并且没有同意隐私协议，先弹出隐私协议
  if (props.taskData?.requireRealName && !privacyAgreedProxy.value) {
    events.emit('show-privacy', undefined)
    events.emit('set-from-submit', true)
    fromSubmit.value = true
    return
  }

  // 已同意隐私协议或不需要实名，直接提交
  if (verifyInfoFormRef.value) {
    verifyInfoFormRef.value.submit()
  } else {
    console.error('找不到有效的表单引用')
  }
}

// 处理表单提交：框等请求回来，成了由那一边关，没成留着、写上原因。
const handleSubmitVerify = (data: any) => {
  if (joinBusy.value) return
  events.emit('submit-verify', data)
}

// 开始做：确认框里列出了导师，按下「开始做」就是同意他们加入项目。框同样等请求回来。
const confirmStart = () => {
  if (joinBusy.value) return
  events.emit('start-confirmed', undefined)
}

// 确认隐私协议
const confirmPrivacy = () => {
  events.emit('confirm-privacy', { fromSubmit: fromSubmit.value })
  privacyAgreed.value = true
  privacyDialogOpen.value = false

  // 如果是从提交按钮触发的，在隐私对话框关闭后继续提交表单
  if (fromSubmit.value) {
    setTimeout(() => {
      if (verifyInfoFormRef.value) {
        verifyInfoFormRef.value.submit()
      }
    }, 300)
  }
}

const handleCloseVerify = () => {
  verifyInfoDialogOpen.value = false
  events.emit('verify-dialog-open', false)
}

const handleCancelPrivacy = () => {
  privacyDialogOpen.value = false
  fromSubmit.value = false
  events.emit('cancel-privacy', undefined)
}

const handleCloseTeamSelection = () => {
  teamSelectionDialogOpen.value = false
  events.emit('team-selection-dialog-open', false)
}

const handleCancelLeaveTeam = () => {
  leaveTeamDialogOpen.value = false
  events.emit('leave-team-dialog-open', false)
}

const handleSelectTeam = (teamId: number) => {
  events.emit('select-team', teamId)
}

const handleSelectLeaveTeam = (teamId: number) => {
  events.emit('select-leave-team', teamId)
}

const handleConfirmLeaveTeam = () => {
  events.emit('confirm-leave-team', undefined)
  leaveTeamDialogOpen.value = false
}

// 直接显示隐私声明
const directShowPrivacy = () => {
  events.emit('show-privacy', undefined)
  privacyDialogOpen.value = true
}
</script>

<style scoped>
.info-alert-card {
  border: 1px solid rgba(var(--v-border-color), 0.12);
  transition: border-color var(--dur-quick) var(--ease-standard);
}

.info-avatar {
  background: linear-gradient(135deg, rgb(var(--v-theme-info)), rgb(var(--v-theme-info)));
}

.warning-avatar {
  background: linear-gradient(135deg, rgb(var(--v-theme-warning)), rgb(var(--v-theme-warning)));
}

.privacy-link {
  cursor: pointer;
  transition: color var(--dur-quick) var(--ease-standard);
  border-bottom: 1px dashed rgba(var(--v-theme-primary), 0.5);
}

.privacy-link:hover {
  border-bottom-color: rgb(var(--v-theme-primary));
  opacity: 0.9;
}

.privacy-checkbox :deep(.v-label) {
  opacity: 1;
}

.cursor-pointer {
  cursor: pointer;
}

.join-error {
  margin: 12px 0 0;
}
</style>
