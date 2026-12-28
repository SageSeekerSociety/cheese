<template>
  <SettingsToolbar :title="t('spaces.settings.sections.categories')">
    <BaseButton kind="primary" prepend-icon="mdi-plus" @click="openCreateDialog">
      {{ t('spaces.detail.manageCategories.addCategory') }}
    </BaseButton>
  </SettingsToolbar>
  <div class="settings-card">
    <div v-if="loading" class="pa-4 text-center">
      <v-progress-circular indeterminate color="primary"></v-progress-circular>
    </div>

    <BaseLoadError
      v-else-if="failed"
      :title="t('spaces.detail.manageCategories.loadFailed')"
      :error="errorReason"
      :forbidden="forbidden"
      @retry="emit('retry')"
    />

    <v-list v-else-if="categories.length > 0" class="settings-list" bg-color="transparent">
      <TransitionGroup name="m-list" @before-leave="pinLeaving">
        <v-list-item
          v-for="category in categories"
          :key="category.id"
          :title="
            category.name +
            (defaultCategoryId === category.id ? ' ' + t('spaces.detail.manageCategories.isDefault') : '')
          "
          :subtitle="category.description || undefined"
          @contextmenu="rowMenu.open(category.id, $event)"
        >
          <template #prepend>
            <v-icon size="18" class="c-faint">{{
              category.archivedAt ? 'mdi-archive-outline' : 'mdi-shape-outline'
            }}</v-icon>
          </template>
          <template #append>
            <v-tooltip v-if="!category.archivedAt && defaultCategoryId !== category.id" location="top">
              <template #activator="{ props }">
                <BaseButton
                  v-bind="props"
                  kind="ghost"
                  icon="mdi-star-outline"
                  size="sm"
                  :aria-label="t('spaces.detail.manageCategories.setAsDefault')"
                  @click="emit('setDefault', category.id)"
                />
              </template>
              {{ t('spaces.detail.manageCategories.setAsDefault') }}
            </v-tooltip>

            <BaseButton
              v-if="!category.archivedAt"
              kind="ghost"
              icon="mdi-pencil-outline"
              size="sm"
              :aria-label="t('spaces.detail.manageCategories.updateCategory')"
              @click="openEditDialog(category)"
            />

            <AdaptiveMenu
              v-bind="rowMenu.bind(category.id)"
              :actions="categoryActions(category)"
              :title="category.name"
            >
              <template #activator="{ props }">
                <BaseButton
                  v-bind="props"
                  kind="ghost"
                  icon="mdi-dots-horizontal"
                  size="sm"
                  :aria-label="t('navigation.shell.more')"
                />
              </template>
            </AdaptiveMenu>
          </template>
        </v-list-item>
      </TransitionGroup>
    </v-list>

    <BaseEmptyState
      v-else
      size="inline"
      class="settings-empty"
      :title="t('spaces.detail.manageCategories.noCategories')"
    />

    <!-- Create/edit category form: dialog on desktop, full page on phones (AdaptiveDialog). -->
    <AdaptiveDialog
      v-model="dialogOpen"
      :title="
        editingCategory
          ? t('spaces.detail.manageCategories.updateCategory')
          : t('spaces.detail.manageCategories.createCategory')
      "
      :primary-label="t('spaces.detail.manageCategories.confirm')"
      :primary-loading="saving"
      @primary="submitForm"
    >
      <v-form @submit.prevent="submitForm">
        <!-- eslint-disable vuejs-accessibility/no-autofocus -- the person opened this dialog to fill this in; focus lands in the field they came for -->
        <v-text-field
          v-model="formData.name"
          autocomplete="off"
          :label="t('spaces.detail.manageCategories.name')"
          required
          autofocus
          v-bind="nameProps"
        ></v-text-field>
        <!-- eslint-enable vuejs-accessibility/no-autofocus -->

        <v-textarea
          v-model="formData.description"
          autocomplete="off"
          :label="t('spaces.detail.manageCategories.description')"
          v-bind="descriptionProps"
          rows="3"
          auto-grow
        ></v-textarea>

        <v-text-field
          :model-value="displayOrder"
          :label="t('spaces.detail.manageCategories.displayOrder')"
          type="number"
          min="0"
          :hint="t('spaces.detail.manageCategories.displayOrderHint')"
          v-bind="displayOrderProps"
          @update:model-value="displayOrder = $event === '' ? undefined : Number($event)"
        ></v-text-field>

        <DefaultTeammatePicker
          v-model="defaultRole"
          :raw-value="editingDefaultRole"
          :types="agentTypes"
          :types-failed="agentTypesFailed"
          class="mt-4"
        />
      </v-form>
    </AdaptiveDialog>
  </div>
</template>

<script setup lang="ts">
// 分类管理这一屏的画面：一列分类、每行的 ⋯、新建/编辑那个表单。这里只接 props、只
// 发事件——读分类、增删改、读失败怎么显示，都归容器 `ManageCategories.vue`（场景规则
// 见 docs/manual/dev/scenes.md）。
import type { MenuAction } from '@/components/common/menuAction'
import type { AgentType } from '@/cx_types'
import type { SpaceCategory } from '@/types'

import { reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useForm } from 'vee-validate'
import { z } from 'zod'

import { vuetifyConfig } from '@/utils/form'
import { pinLeaving } from '@/utils/motion'

import { useRowMenu } from '@/composables/useRowMenu'

import BaseButton from '@/components/base/BaseButton.vue'
import BaseEmptyState from '@/components/base/BaseEmptyState.vue'
import BaseLoadError from '@/components/base/BaseLoadError.vue'
import AdaptiveDialog from '@/components/common/AdaptiveDialog.vue'
import AdaptiveMenu from '@/components/common/AdaptiveMenu.vue'
import DefaultTeammatePicker from '@/components/common/DefaultTeammatePicker.vue'
import SettingsToolbar from '@/components/spaces/SettingsToolbar.vue'
import { defaultRolePayload } from '@/lib/teaching'
import { toTypedSchema } from '@/lib/zodTypedSchema'
import { useDialog } from '@/plugins/dialog'

export interface CategoryFormValues {
  name: string
  description?: string | null
  displayOrder?: number
}

defineProps<{
  categories: SpaceCategory[]
  defaultCategoryId: number | null
  loading: boolean
  saving: boolean
  failed: boolean
  errorReason: string | null
  forbidden: boolean
  /** 「默认队友」那一格的候选预设：容器取好传进来（这一屏不碰 API 层）。 */
  agentTypes: AgentType[]
  agentTypesFailed: boolean
}>()

const emit = defineEmits<{
  retry: []
  submit: [payload: { id: number | null; values: CategoryFormValues; defaultRole?: string }]
  delete: [id: number]
  archive: [id: number]
  unarchive: [id: number]
  setDefault: [id: number]
}>()

const dialogOpen = defineModel<boolean>('open', { required: true })

const { t } = useI18n()
const { confirm } = useDialog()
const rowMenu = useRowMenu<number>()

const editingCategory = ref<SpaceCategory | null>(null)

/** 这个分类的默认队友（#944）：`''` = 这一层不单独指定；`raw` 是它原始的覆盖值。 */
const defaultRole = ref('')
const editingDefaultRole = ref<string | null>(null)

/** 一个分类那一行的 ⋯：归档了的只剩「恢复」和「删除」。 */
function categoryActions(category: SpaceCategory): MenuAction[] {
  return [
    ...(category.archivedAt
      ? [
          {
            key: 'unarchive',
            label: t('spaces.detail.manageCategories.unarchiveCategory'),
            icon: 'mdi-archive-arrow-up-outline',
            onSelect: () => emit('unarchive', category.id),
          },
        ]
      : [
          {
            key: 'archive',
            label: t('spaces.detail.manageCategories.archiveCategory'),
            icon: 'mdi-archive-arrow-down-outline',
            onSelect: () => emit('archive', category.id),
          },
        ]),
    {
      key: 'delete',
      label: t('spaces.detail.manageCategories.deleteCategory'),
      icon: 'mdi-delete-outline',
      danger: true,
      onSelect: () => void deleteCategory(category.id),
    },
  ]
}

// 表单校验
const { handleSubmit, defineField, resetForm } = useForm({
  validationSchema: toTypedSchema(
    z.object({
      name: z
        .string()
        .min(1, { message: 'spaces.detail.manageCategories.categoryNameRequired' })
        .max(32, { message: 'spaces.detail.manageCategories.categoryNameMaxLength' }),
      description: z
        .string()
        .max(255, { message: 'spaces.detail.manageCategories.descriptionMaxLength' })
        .nullable()
        .optional(),
      displayOrder: z.number().int().nonnegative().optional(),
    })
  ),
})

const [name, nameProps] = defineField('name', vuetifyConfig)
const [description, descriptionProps] = defineField('description', vuetifyConfig)
const [displayOrder, displayOrderProps] = defineField('displayOrder', vuetifyConfig)

const formData = reactive({
  name,
  description,
})

const openCreateDialog = () => {
  resetForm({
    values: {
      name: '',
      description: '',
      displayOrder: 0,
    },
  })
  editingCategory.value = null
  defaultRole.value = ''
  editingDefaultRole.value = null
  dialogOpen.value = true
}

const openEditDialog = (category: SpaceCategory) => {
  resetForm({
    values: {
      name: category.name,
      description: category.description,
      displayOrder: category.displayOrder,
    },
  })
  editingCategory.value = category
  defaultRole.value = category.defaultRole ?? ''
  editingDefaultRole.value = category.defaultRole ?? null
  dialogOpen.value = true
}

const submitForm = handleSubmit((values) => {
  emit('submit', {
    id: editingCategory.value?.id ?? null,
    values: values as CategoryFormValues,
    // 默认队友（#944）：本来没写、又选回「继承」→ 不带这个键（不动空间那份）；
    // 本来写过、又选回「继承」→ 带空串，明确清掉这一格的覆盖。
    defaultRole: defaultRolePayload(defaultRole.value, editingDefaultRole.value),
  })
})

const deleteCategory = async (categoryId: number) => {
  const confirmed = await confirm(t('spaces.detail.manageCategories.confirmDelete'), {
    confirmLabel: t('spaces.detail.manageCategories.deleteCategory'),
    danger: true,
  }).wait()
  if (!confirmed) return

  emit('delete', categoryId)
}
</script>

<style scoped src="@/styles/settings-card.css"></style>
