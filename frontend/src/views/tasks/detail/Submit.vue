<template>
  <div>
    <v-card flat rounded="lg" class="mb-6">
      <v-card-item>
        <template #prepend>
          <div class="me-3">
            <v-icon color="primary" size="28">mdi-upload</v-icon>
          </div>
        </template>
        <v-card-title class="text-h6 ps-0">{{ t('tasks.submit.formTitle') }}</v-card-title>
        <template #append>
          <CountdownTimer v-if="userDeadline" :deadline="userDeadline" :label="t('tasks.submit.timeLeft')" />
        </template>
      </v-card-item>

      <v-divider class="mx-4"></v-divider>

      <v-card-text class="py-6">
        <!-- A staged task is handed in stage by stage: pick which stage this version is for. -->
        <TaskStageTimeline
          v-if="stages.length"
          class="mb-6"
          :stages="stages"
          :statuses="progress?.mine?.stages"
          selectable
          :current="stage"
          @select="pickedStage = $event"
        />

        <v-alert v-if="!taskData?.submittable" type="warning" class="mb-6" variant="tonal">
          {{ t('tasks.submit.notSubmittable') }}
        </v-alert>

        <v-alert v-else-if="!hasValidIdentity" type="warning" class="mb-6" variant="tonal">
          <template #title>{{ t('tasks.submit.noIdentityTitle') }}</template>
          <template #text>
            <p>{{ t('tasks.submit.noIdentityText') }}</p>
          </template>
        </v-alert>

        <v-alert v-else-if="stagePastDue" type="warning" class="mb-6" variant="tonal">
          {{ t('tasks.submit.stagePastDue', { name: stages[stage]?.name ?? '' }) }}
        </v-alert>

        <v-alert v-else-if="reachedSubmissionLimit" type="warning" class="mb-6" variant="tonal">
          <template #title>{{ t('tasks.submit.limitTitle') }}</template>
          <template #text>
            <p>{{ t('tasks.submit.limitText') }}</p>
            <div class="mt-2">
              <BaseButton
                kind="secondary"
                :to="{
                  name: routeNames.submissions,
                  params: { spaceId: taskData.space?.id, taskId: taskData.id },
                  query: listQuery,
                }"
                >{{ t('tasks.submit.viewMine') }}</BaseButton
              >
            </div>
          </template>
        </v-alert>

        <template v-else-if="submissionIdentities.length > 1">
          <!-- 如果有多个可提交身份，显示选择器 -->
          <v-card class="mb-6" variant="outlined">
            <v-card-text>
              <div class="text-subtitle-1 font-weight-medium mb-3">{{ t('tasks.submit.chooseIdentity') }}</div>
              <v-radio-group v-model="selectedIdentityId" class="mt-2">
                <v-radio
                  v-for="identity in submissionIdentities"
                  :key="identity.id"
                  :value="identity.id"
                  :label="
                    identity.type === 'TEAM'
                      ? t('tasks.submissions.teamIdentity', {
                          name: identity.teamName || t('tasks.submissions.unnamedTeam'),
                        })
                      : t('tasks.submit.individualIdentity')
                  "
                ></v-radio>
              </v-radio-group>
            </v-card-text>
          </v-card>
        </template>

        <!-- 出题人开了自测的输入/输出用例：交之前拿现在的代码只跑样例。过了截止照样显示，
             只是点不了 —— 学生要知道为什么不能再自测。 -->
        <TaskSelfTestCard
          v-if="selfTestOn && currentIdentity"
          class="mb-6"
          :view="selfTest.view.value"
          :starting="selfTest.starting.value"
          :error="selfTest.error.value"
          :closed="selfTestClosed"
          :samples="stageSuite?.cases ?? []"
          :suite-revision="stageSuite?.revision ?? null"
          @run="selfTest.run"
        />

        <v-form v-if="canSubmit" ref="formRef" @submit.prevent="submitTask">
          <div class="form-container">
            <!-- 这个阶段挂了测试点：交的那一刻平台记下项目默认分支的这一版去评测。 -->
            <TaskCodeVersionCard
              v-if="stageSuite"
              class="mb-6"
              :version="codeVersion"
              :loading="codeVersionLoading"
              :suite="stageSuite"
              :line-name="stageTestsLine?.item ?? null"
              :line-points="stageTestsLine?.points ?? null"
              @refresh="loadCodeVersion"
            />
            <template v-for="(entry, index) in submissionSchema" :key="index">
              <div class="submission-entry pb-4 mb-4" :class="{ 'border-bottom': index < submissionSchema.length - 1 }">
                <div class="d-flex align-center mb-3">
                  <div class="me-auto">
                    <div class="text-subtitle-1 font-weight-medium">{{ entry.prompt }}</div>
                  </div>
                  <v-chip size="small" :color="getTypeColor(entry.type)" variant="flat">{{
                    getTypeText(entry.type)
                  }}</v-chip>
                </div>

                <div>
                  <template v-if="entry.type === 'TEXT'">
                    <v-textarea
                      v-model="submissionContent[index].contentText"
                      autocomplete="off"
                      :label="entry.prompt"
                      :placeholder="t('tasks.submit.enterPlaceholder', { prompt: entry.prompt })"
                      variant="outlined"
                      :rules="[(v) => !!v || t('tasks.submit.required')]"
                      hide-details="auto"
                      @update:model-value="writeDraft(answerKey(index), $event ?? '')"
                    ></v-textarea>
                  </template>

                  <template v-else-if="entry.type === 'FILE'">
                    <v-file-input
                      v-model="submissionContent[index].contentAttachment"
                      :label="entry.prompt"
                      :placeholder="t('tasks.submit.uploadPlaceholder', { prompt: entry.prompt })"
                      variant="outlined"
                      :rules="[(v) => !!v || t('tasks.submit.required')]"
                      hide-details="auto"
                      prepend-icon=""
                    >
                      <template #prepend>
                        <v-icon color="primary" class="mr-2">mdi-paperclip</v-icon>
                      </template>
                      <template #selection="{ fileNames }">
                        <v-chip color="primary" variant="outlined" label class="mt-1">
                          <v-icon start>mdi-file</v-icon>
                          {{ fileNames[0] }}
                        </v-chip>
                      </template>
                    </v-file-input>
                  </template>
                </div>
              </div>
            </template>

            <div class="d-flex justify-end mt-4">
              <BaseButton
                type="submit"
                kind="primary"
                size="lg"
                prepend-icon="mdi-check"
                :loading="submitting"
                :disabled="submitting || !canSubmit"
              >
                {{ t('tasks.submit.submit') }}
              </BaseButton>
            </div>
          </div>
        </v-form>
      </v-card-text>
    </v-card>

    <v-card flat rounded="lg" class="mt-6">
      <v-card-item>
        <template #prepend>
          <div class="me-3">
            <v-icon color="info" size="28">mdi-information-outline</v-icon>
          </div>
        </template>
        <v-card-title class="text-h6 ps-0">{{ t('tasks.submit.guideTitle') }}</v-card-title>
      </v-card-item>

      <v-card-text>
        <v-list>
          <v-list-item prepend-icon="mdi-check-circle-outline" class="ps-2">
            <v-list-item-title>{{ t('tasks.submit.guideRequirements') }}</v-list-item-title>
          </v-list-item>
          <!-- 上限是上传那一步真拦的那个数（`GET /attachments/limits`）；问不到就不写这一行，不猜一个数。 -->
          <v-list-item v-if="maxFileBytes" prepend-icon="mdi-file-upload-outline" class="ps-2">
            <v-list-item-title>{{
              t('tasks.submit.guideFileSize', { size: fmtFileSize(maxFileBytes) })
            }}</v-list-item-title>
          </v-list-item>
          <v-list-item v-if="taskData?.resubmittable" prepend-icon="mdi-refresh" class="ps-2">
            <v-list-item-title>{{ t('tasks.submit.guideMultiple') }}</v-list-item-title>
          </v-list-item>
          <v-list-item v-else prepend-icon="mdi-alert-circle-outline" class="ps-2">
            <v-list-item-title class="text-warning">{{ t('tasks.submit.guideOnce') }}</v-list-item-title>
          </v-list-item>
        </v-list>
      </v-card-text>
    </v-card>

    <!-- 上传进度对话框 -->
    <v-dialog v-model="progressDialog" persistent :max-width="DIALOG_WIDTH.md" class="upload-progress-dialog">
      <v-card rounded="lg" class="pa-6">
        <v-card-title class="text-h6 d-flex align-center pb-3">
          <v-icon color="primary" class="mr-3">mdi-cloud-upload</v-icon>
          {{ t('tasks.submit.uploadingTitle') }}
        </v-card-title>

        <v-card-text class="pt-3">
          <div class="mb-6">
            <div class="d-flex align-center justify-space-between mb-2">
              <div class="text-body-1 text-medium-emphasis">
                {{ currentFileName }}
              </div>
              <div
                class="text-body-2 font-weight-medium"
                :class="uploadProgress === 100 ? 'text-success' : 'text-primary'"
              >
                {{ uploadProgress }}%
              </div>
            </div>

            <v-progress-linear
              :model-value="uploadProgress"
              height="8"
              color="primary"
              rounded
              :stream="uploadProgress < 100"
            ></v-progress-linear>

            <div class="d-flex align-center justify-space-between mt-3 text-body-2 text-medium-emphasis">
              <div class="d-flex align-center">
                <v-icon size="small" class="mr-1">mdi-speedometer</v-icon>
                {{ uploadSpeed }}
              </div>
              <div class="d-flex align-center">
                <v-icon size="small" class="mr-1">mdi-clock-outline</v-icon>
                {{ t('tasks.submit.remaining', { time: timeRemaining }) }}
              </div>
            </div>
          </div>

          <div class="text-body-2 text-medium-emphasis text-center">{{ t('tasks.submit.uploadNext') }}</div>
        </v-card-text>
      </v-card>
    </v-dialog>
  </div>
</template>

<script setup lang="ts">
import type { Task, TaskCodeVersion, TaskProgress } from '@/types'
import type { TaskParticipationIdentity, TaskParticipationInfo } from '@/types/taskBoard'
import type { ListQuery } from '@/views/spaces/detail/taskListFilters'

import { computed, defineAsyncComponent, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { throttle } from 'lodash-es'

import { useUnsavedChanges } from '@/composables/useUnsavedChanges'

import { AttachmentsApi } from '@/api/attachments'
import { TaskBoardApi } from '@/api/taskBoard'
import BaseButton from '@/components/base/BaseButton.vue'
import { DIALOG_WIDTH } from '@/components/base/dialogSize'
import TaskCodeVersionCard from '@/components/tasks/TaskCodeVersionCard.vue'
import TaskSelfTestCard from '@/components/tasks/TaskSelfTestCard.vue'
import TaskStageTimeline from '@/components/tasks/TaskStageTimeline.vue'
import { readDraft, writeDraft } from '@/lib/keptDrafts'
import { TASK_ROUTE_NAMES } from '@/lib/spaceRouteNames'
import { settledStage } from '@/lib/taskStages'
import { toast } from '@/lib/toast'
import { fmtFileSize } from '@/lib/usageFormat'
import { readCodeVersion, useSelfTest } from '@/views/tasks/composables/useTaskJudge'
import { useEvents } from '@/views/tasks/events'

const { t } = useI18n()

const CountdownTimer = defineAsyncComponent(() => import('@/components/common/CountdownTimer.vue'))

const routeNames = TASK_ROUTE_NAMES
const events = useEvents()

const props = defineProps<{
  taskData: Task | null
  participationInfo?: TaskParticipationInfo
  /** 每个阶段上的进度，题目页取的那一份。 */
  progress?: TaskProgress | null
  /** 从题目列表带过来的筛选（路由给的），去别的页接着带。 */
  listQuery?: ListQuery
}>()

// 分了阶段的题：这一版交的是哪个阶段。默认第一个还没通过、也还没截止的阶段。
const stages = computed(() => props.taskData?.stages ?? [])
/** 自己在时间轴上点的那个阶段。题目和进度会在背后重读，重读不能把人挪走。 */
const pickedStage = ref<number | null>(null)
const isPastDue = (index: number) => {
  const due = stages.value[index]?.dueAt
  return due != null && due < Date.now()
}
const stage = computed(() => {
  if (pickedStage.value !== null && pickedStage.value < stages.value.length) return pickedStage.value
  const mine = props.progress?.mine?.stages
  const open = stages.value.findIndex((_, i) => mine?.[i] !== 'PASSED' && !isPastDue(i))
  return open >= 0 ? open : 0
})
/** 这个阶段过了截止：不再收新的一版（服务端也这样拒）。 */
const stagePastDue = computed(() => stages.value.length > 0 && isPastDue(stage.value))

// 这个阶段挂的测试点和计分的那一行（学生在评分要点不公开时读不到那一行，就只说用例数）。
const stageId = computed(() => stages.value[stage.value]?.id ?? null)
const stageSuite = computed(
  () => props.taskData?.testSuite?.find((suite) => settledStage(stages.value, suite.stage) === stageId.value) ?? null
)
const stageTestsLine = computed(
  () =>
    props.taskData?.rubric?.find(
      (line) => line.kind === 'tests' && settledStage(stages.value, line.stage) === stageId.value
    ) ?? null
)

const router = useRouter()
const formRef = ref(null)
const submitting = ref(false)
const progressDialog = ref(false)
const uploadProgress = ref(0)
const currentFileName = ref('')
const uploadSpeed = ref('0 KB/s')
const timeRemaining = ref('')
const selectedIdentityId = ref<number | null>(null)
/** 单个文件的上限：服务端上传时拦的那个数。`null` = 还没问到。 */
const maxFileBytes = ref<number | null>(null)

// 计算有效的提交身份（已通过审核且可提交的）
const submissionIdentities = computed(() => {
  if (!props.participationInfo?.identities) return []
  return props.participationInfo.identities.filter((id) => id.approved === 'APPROVED' && id.canSubmit)
})

// 是否有有效的提交身份
const hasValidIdentity = computed(() => {
  return submissionIdentities.value.length > 0
})

// 当前选中的身份
const currentIdentity = computed(() => {
  if (!selectedIdentityId.value || !submissionIdentities.value.length) {
    return submissionIdentities.value[0] || null
  }
  return submissionIdentities.value.find((id) => id.id === selectedIdentityId.value) || submissionIdentities.value[0]
})

// 是否可以提交
/** 将要评测的那一版代码；读不到是 null（照常交，这一版不自动评测）。 */
const codeVersion = ref<TaskCodeVersion | null>(null)
const codeVersionLoading = ref(false)
async function loadCodeVersion() {
  const identity = currentIdentity.value
  if (!props.taskData || !identity || !stageSuite.value) return
  codeVersionLoading.value = true
  codeVersion.value = await readCodeVersion(props.taskData.id, identity.id)
  codeVersionLoading.value = false
}
watch(
  () => [props.taskData?.id, currentIdentity.value?.id, !!stageSuite.value] as const,
  () => void loadCodeVersion(),
  { immediate: true }
)

// 自测样例：这一阶段是开了自测的输入/输出用例才有。换了阶段、换了身份重新读。
const selfTestOn = computed(() => stageSuite.value?.kind === 'IO' && !!stageSuite.value.selfTestDaily)
const selfTest = useSelfTest({
  taskId: () => props.taskData?.id ?? 0,
  participantId: () => currentIdentity.value?.id ?? 0,
  stage: () => stageId.value,
})
watch(
  () => [props.taskData?.id, currentIdentity.value?.id, stageId.value, selfTestOn.value] as const,
  () => {
    if (selfTestOn.value && currentIdentity.value) selfTest.load()
    else selfTest.stop()
  },
  { immediate: true }
)
/** 过了这一阶段或这份领题的截止、题目不再收：不能自测（服务端也这样拒）。 */
const selfTestClosed = computed(
  () =>
    !props.taskData?.submittable ||
    stagePastDue.value ||
    (userDeadline.value != null && userDeadline.value < Date.now())
)

const canSubmit = computed(() => {
  return props.taskData?.submittable && hasValidIdentity.value && !reachedSubmissionLimit.value && !stagePastDue.value
})

// 提交数据：这个阶段的那几项（不分阶段时就是全部）。写的字按题目、阶段、哪一项留着，离开、
// 刷新都还在；选的文件浏览器不让留，离开前问一句。
const submissionSchema = computed(() =>
  (props.taskData?.submissionSchema || []).filter(
    (entry) => settledStage(stages.value, entry.stage) === (stages.value[stage.value]?.id ?? null)
  )
)
const submissionContent = ref<{ contentText?: string; contentAttachment?: File }[]>([])
const answerKey = (index: number) =>
  ['task-answer', props.taskData?.id, stageId.value ?? '', index, submissionSchema.value[index]?.prompt].join(':')
// 题目重读一次会换一份新的对象；要交的几项没变，填了的就不动。
watch(
  () => JSON.stringify([props.taskData?.id, stageId.value, submissionSchema.value]),
  () => {
    submissionContent.value = submissionSchema.value.map((entry, index) => ({
      contentText: entry.type === 'TEXT' ? readDraft(answerKey(index)) : '',
      contentAttachment: undefined,
    }))
  },
  { immediate: true }
)
const handedIn = ref(false)
const hasFiles = computed(() => submissionContent.value.some((item) => item.contentAttachment))
useUnsavedChanges(() => hasFiles.value && !handedIn.value)

// 用户截止时间
const userDeadline = computed(() => currentIdentity.value?.deadline ?? null)

// 是否已达到提交次数上限（对于不可重复提交的任务）：这个身份已经交过一版。
// 可重复提交的题不查；查不到（网络、权限）就当没交过 —— 真交第二次时服务端会拒。
const alreadySubmitted = ref(false)
const reachedSubmissionLimit = computed(() =>
  Boolean(props.taskData && !props.taskData.resubmittable && alreadySubmitted.value)
)

watch(
  () =>
    [
      props.taskData?.id,
      props.taskData?.resubmittable,
      currentIdentity.value?.id,
      stages.value[stage.value]?.id ?? undefined,
    ] as const,
  async ([taskId, resubmittable, identityId, stageId]) => {
    alreadySubmitted.value = false
    if (!taskId || resubmittable || !identityId) return
    try {
      const data = await TaskBoardApi.listSubmissions(taskId, identityId, {
        pageSize: 1,
        sort_by: 'createdAt',
        sort_order: 'desc',
        stage: stageId,
      })
      alreadySubmitted.value = data.submissions.length > 0
    } catch {
      alreadySubmitted.value = false
    }
  },
  { immediate: true }
)

// 节流的进度更新函数
const updateProgress = throttle((progressEvent: any) => {
  const { loaded, total } = progressEvent
  uploadProgress.value = Math.round((loaded / total) * 100)

  // 计算上传速度
  const speed = progressEvent.rate || 0
  if (speed < 1024) {
    uploadSpeed.value = `${speed.toFixed(1)} B/s`
  } else if (speed < 1024 * 1024) {
    uploadSpeed.value = `${(speed / 1024).toFixed(1)} KB/s`
  } else {
    uploadSpeed.value = `${(speed / (1024 * 1024)).toFixed(1)} MB/s`
  }

  // 计算剩余时间
  const remaining = (total - loaded) / speed
  if (remaining < 60) {
    timeRemaining.value = t('tasks.submit.seconds', { n: Math.ceil(remaining) })
  } else if (remaining < 3600) {
    timeRemaining.value = t('tasks.submit.minutes', { n: Math.ceil(remaining / 60) })
  } else {
    timeRemaining.value = t('tasks.submit.hoursMinutes', {
      h: Math.floor(remaining / 3600),
      m: Math.ceil((remaining % 3600) / 60),
    })
  }
}, 200)

// 「提交须知」里那句上限：问不到就少说一句，上传照旧，不弹错。
onMounted(async () => {
  try {
    const { maxFileBytes: bytes } = await AttachmentsApi.limits()
    maxFileBytes.value = bytes
  } catch {
    maxFileBytes.value = null
  }
})

// 初始化提交内容
onMounted(() => {
  if (props.taskData) {
    // 如果有有效的提交身份，初始化选择第一个
    if (submissionIdentities.value.length > 0) {
      selectedIdentityId.value = submissionIdentities.value[0].id
    }
  }
})

// 监听身份变化
watch(
  () => props.participationInfo,
  (newVal) => {
    if (submissionIdentities.value.some((id) => id.id === selectedIdentityId.value)) return
    if (newVal?.identities && newVal.identities.length > 0) {
      // 尝试查找有效的提交身份
      const validIdentity = newVal.identities.find((id) => id.approved === 'APPROVED' && id.canSubmit)
      if (validIdentity) {
        selectedIdentityId.value = validIdentity.id
      } else if (newVal.identities.length > 0) {
        selectedIdentityId.value = newVal.identities[0].id
      }
    }
  },
  { immediate: true }
)

// 获取类型展示文本
const getTypeText = (type: string) => {
  switch (type) {
    case 'TEXT':
      return t('tasks.submit.typeText')
    case 'FILE':
      return t('tasks.submit.typeFile')
    default:
      return type
  }
}

// 获取类型对应的颜色
const getTypeColor = (type: string) => {
  switch (type) {
    case 'TEXT':
      return 'primary'
    case 'FILE':
      return 'success'
    default:
      return 'grey'
  }
}

// 提交任务
const submitTask = async () => {
  if (!props.taskData || !currentIdentity.value) return

  // 检查表单是否填写完整
  const isFormValid = submissionContent.value.every((item, index) => {
    const schema = submissionSchema.value[index]
    if (schema.type === 'TEXT') {
      return !!item.contentText
    } else if (schema.type === 'FILE') {
      return !!item.contentAttachment
    }
    return true
  })

  if (!isFormValid) {
    toast.error(t('tasks.submit.fillRequired'))
    return
  }

  submitting.value = true
  progressDialog.value = hasFiles.value
  uploadProgress.value = 0

  try {
    // 处理文件上传
    let uploadedFiles = 0

    const finalSubmissionContent = submissionContent.value.map((item) => {
      if (item.contentAttachment) {
        return {} as { text?: string; attachmentId?: number }
      }
      return {
        text: item.contentText,
      } as { text?: string; attachmentId?: number }
    })

    // 上传文件
    for (const [index, entry] of submissionContent.value.entries()) {
      if (entry.contentAttachment) {
        try {
          currentFileName.value = entry.contentAttachment.name
          uploadProgress.value = 0
          uploadSpeed.value = '0 KB/s'
          timeRemaining.value = t('tasks.submit.calculating')

          const data = await AttachmentsApi.upload(
            {
              type: 'file',
              file: entry.contentAttachment,
            },
            updateProgress
          )

          finalSubmissionContent[index].attachmentId = data.id
          uploadedFiles++
        } catch (error) {
          toast.error(
            t('tasks.submit.uploadFailed', {
              error: error instanceof Error ? error.message : t('tasks.submit.unknownError'),
            })
          )
          progressDialog.value = false
          submitting.value = false
          return
        }
      }
    }

    // 使用参与者ID而不是成员ID进行提交
    // 挂了测试点时带上页面上那一版代码：默认分支已经挪走，后端会拒，让他看清交的是哪一版。
    const stageRef = stages.value[stage.value]?.id ?? null
    const codeSha = stageSuite.value ? codeVersion.value?.sha ?? null : null
    if (codeSha) {
      await TaskBoardApi.createSubmission(
        props.taskData.id,
        currentIdentity.value.id,
        finalSubmissionContent,
        stageRef,
        codeSha
      )
    } else {
      await TaskBoardApi.createSubmission(props.taskData.id, currentIdentity.value.id, finalSubmissionContent, stageRef)
    }
    handedIn.value = true
    submissionSchema.value.forEach((_, index) => writeDraft(answerKey(index), ''))
    toast.success(t('tasks.submit.submitted'))
    // 题目页外框只在打开时读一次我的最新一版；不说一声，「我的进度」和「我的提交」上的数要等刷新才变。
    events.emit('participation-changed')

    // 跳转到提交记录页面
    router.push({
      name: routeNames.submissions,
      params: { spaceId: props.taskData.space?.id, taskId: props.taskData.id },
      query: props.listQuery,
    })
  } catch (error) {
    toast.error(
      t('tasks.submit.submitFailed', { error: error instanceof Error ? error.message : t('tasks.submit.unknownError') })
    )
    // 页面上那一版已经不是默认分支现在的样子（又推送过）：重读一次，让他看清交的是哪一版。
    if (stageSuite.value) void loadCodeVersion()
  } finally {
    progressDialog.value = false
    submitting.value = false
  }
}
</script>

<style scoped>
.border-bottom {
  border-bottom: 1px solid rgba(var(--v-border-opacity), var(--v-border-opacity-variant));
}

.form-container {
  max-width: 900px;
  margin: 0 auto;
}

.upload-progress-dialog :deep(.v-card) {
  overflow: hidden;
}
</style>
