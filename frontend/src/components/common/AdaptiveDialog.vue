<script setup lang="ts">
// 一张表单弹窗：桌面上是居中的对话框，手机上（< 960px）是一整页。
//
//   <AdaptiveDialog v-model="open" title="接入邮箱" primary-label="接入"
//                   :primary-loading="saving" :primary-disabled="!valid" @primary="save">
//     ……表单……
//   </AdaptiveDialog>
//
// 手机上那一页自带页头：左边 ✕ 关上，中间标题，右边主操作（给了 primary-icon 就画
// 图标，否则画字）。页头钉住、正文自己滚，所以键盘弹起来时「保存」不会被压到键盘
// 底下；整页高度和外壳一样扣掉键盘（--app-height − --keyboard-inset）。打开时从底下
// 升上来（--dur-slow / --ease-move），减弱动效时直接出现。
//
// 桌面上是标题、正文、底部一行「取消 + 主操作」。主操作按钮是这一组里唯一的琥珀。
//
// 多出来的次要操作（分步表单的「上一步」）放进 #actions：桌面上排在取消和主操作
// 之间，手机上排在正文最后。
import { computed, ref, watch } from 'vue'
import { useDisplay } from 'vuetify'

import { useFocusReturn } from '@/composables/useFocusReturn'

import BaseButton from '@/components/base/BaseButton.vue'
import { DIALOG_WIDTH, type DialogSize } from '@/components/base/dialogSize'
import { t } from '@/i18n'

const open = defineModel<boolean>({ default: false })

const props = withDefaults(
  defineProps<{
    title: string
    /** 标题前的符号（mdi 名），例如频道的 # 或私密频道的锁。 */
    titleIcon?: string
    /** 主操作的字，例如「保存」。不给就没有主操作，只能关上。 */
    primaryLabel?: string
    /** 手机页头上主操作画成图标时用的 mdi 名；不给就画字。 */
    primaryIcon?: string
    primaryLoading?: boolean
    primaryDisabled?: boolean
    /** 主操作不可撤销（「确认转让」）：按钮用 error 色，不用琥珀。 */
    primaryDanger?: boolean
    /** 桌面上关闭按钮的字，默认「取消」。 */
    cancelLabel?: string
    /** 桌面宽度，三档（docs/design-system.md §3.7）：sm 420（一两个字段）、md 560（默认，
     *  一般表单）、lg 720（并排两列、带预览的表单）。 */
    size?: DialogSize
    /** 旧写法，只留给三档都放不下的少数弹窗；新代码用 size。 */
    maxWidth?: number | string
    /** 点遮罩、按 Esc 一律不关。填过字的弹窗不用写，自己就不关。 */
    persistent?: boolean
    /** 正在提交、关不得：取消和 ✕ 点不动，遮罩和 Esc 也不关。 */
    closeDisabled?: boolean
  }>(),
  {
    primaryLabel: undefined,
    primaryIcon: undefined,
    primaryLoading: false,
    primaryDisabled: false,
    primaryDanger: false,
    cancelLabel: undefined,
    size: 'md',
    maxWidth: undefined,
    persistent: false,
    closeDisabled: false,
  }
)

const emit = defineEmits<{ primary: [] }>()

defineSlots<{
  default?: () => unknown
  actions?: () => unknown
}>()

const { mdAndUp } = useDisplay()
const width = computed(() => props.maxWidth ?? DIALOG_WIDTH[props.size])

// 两个 v-dialog 都没有 activator，Vuetify 因此不会在关掉（Esc / 取消 / ✕）时把焦点
// 还回去——不收这一步，焦点就掉到 body 上，键盘用户下一格 Tab 从页面开头重来。在
// 共享对话框这一层补上，用到它的弹窗都受益：还给打开它的那一颗按钮，那一颗已经随
// 操作一起没了就退到主内容区（App.vue 的 <main id="main-content">）。
useFocusReturn(open, () => document.getElementById('main-content'))

// 填过字以后，点到外面、按 Esc 不关：多半是手滑，写的东西跟着就没了。要走有「取消」和 ✕。
// 找东西的搜索框不算。
const typed = ref(false)
watch(open, (now) => now && (typed.value = false))
function onInput(event: Event) {
  const field = event.target as HTMLInputElement
  if (!['search', 'checkbox', 'radio', 'range', 'file'].includes(field.type)) typed.value = true
}
const held = computed(() => props.persistent || props.closeDisabled || typed.value)

function close() {
  if (props.closeDisabled) return
  open.value = false
}

function primary() {
  if (props.primaryDisabled || props.primaryLoading) return
  emit('primary')
}
</script>

<template>
  <v-dialog v-if="mdAndUp" v-model="open" :max-width="width" :persistent="held" scrollable>
    <v-card rounded="lg" @input="onInput">
      <v-card-title class="t-dialog-title">
        <v-icon v-if="props.titleIcon" size="20" class="adaptive-dialog__title-icon">{{ props.titleIcon }}</v-icon
        >{{ props.title }}
      </v-card-title>
      <v-card-text class="adaptive-dialog__desktop-body"><slot /></v-card-text>
      <v-card-actions class="px-4 pb-3">
        <v-spacer />
        <BaseButton kind="ghost" :disabled="props.closeDisabled" @click="close">{{
          props.cancelLabel ?? t('global.cancel')
        }}</BaseButton>
        <slot name="actions" />
        <BaseButton
          v-if="props.primaryLabel"
          :kind="props.primaryDanger ? 'danger' : 'primary'"
          :solid="props.primaryDanger"
          :loading="props.primaryLoading"
          :disabled="props.primaryDisabled"
          @click="primary"
        >
          {{ props.primaryLabel }}
        </BaseButton>
      </v-card-actions>
    </v-card>
  </v-dialog>

  <v-dialog
    v-else
    v-model="open"
    fullscreen
    :persistent="held"
    transition="adaptive-dialog-page"
    content-class="adaptive-dialog__page-content"
  >
    <div class="adaptive-dialog__page" role="document" @input="onInput">
      <header class="adaptive-dialog__head">
        <!-- eslint-disable-next-line vue/no-restricted-syntax -- phone full-page dialog header action (design-system §3.6 exception) -->
        <v-btn
          icon
          variant="text"
          color="on-surface-variant"
          size="44"
          :aria-label="t('navigation.shell.close')"
          :title="t('navigation.shell.close')"
          :disabled="props.closeDisabled"
          @click="close"
        >
          <v-icon size="22">mdi-close</v-icon>
        </v-btn>
        <h2 class="adaptive-dialog__title t-title">
          <v-icon v-if="props.titleIcon" size="18" class="adaptive-dialog__title-icon">{{ props.titleIcon }}</v-icon
          >{{ props.title }}
        </h2>
        <template v-if="props.primaryLabel">
          <!-- eslint-disable-next-line vue/no-restricted-syntax -- phone full-page dialog header action (design-system §3.6 exception) -->
          <v-btn
            v-if="props.primaryIcon"
            icon
            variant="text"
            :color="props.primaryDanger ? 'error' : 'primary'"
            size="44"
            :loading="props.primaryLoading"
            :disabled="props.primaryDisabled"
            :aria-label="props.primaryLabel"
            :title="props.primaryLabel"
            @click="primary"
          >
            <v-icon size="22">{{ props.primaryIcon }}</v-icon>
          </v-btn>
          <!-- 手机整页的页头动作和左边的 ✕ 是一套顶栏写法（44px、文字色），
               不是 BaseButton 的四种角色之一，先保持 v-btn。 -->
          <!-- eslint-disable-next-line vue/no-restricted-syntax -- phone full-page dialog header action (design-system §3.6 exception) -->
          <v-btn
            v-else
            variant="text"
            :color="props.primaryDanger ? 'error' : 'primary'"
            class="adaptive-dialog__primary"
            :loading="props.primaryLoading"
            :disabled="props.primaryDisabled"
            @click="primary"
          >
            {{ props.primaryLabel }}
          </v-btn>
        </template>
      </header>
      <div class="adaptive-dialog__body">
        <slot />
        <div v-if="$slots.actions" class="adaptive-dialog__more"><slot name="actions" /></div>
      </div>
    </div>
  </v-dialog>
</template>

<style scoped>
/* 第一个字段的浮动标签探出自己的盒子一半（frontend.md「A field's label sits OUTSIDE
   its box」），滚动容器的上沿要留出它。 */
.adaptive-dialog__desktop-body {
  padding-top: 12px;
}
.adaptive-dialog__page {
  display: flex;
  flex-direction: column;
  height: calc(var(--app-height, 100dvh) - var(--keyboard-inset, 0px));
  background: var(--surface);
}
.adaptive-dialog__head {
  display: flex;
  flex: none;
  align-items: center;
  gap: 4px;
  height: 56px;
  padding: 0 4px;
  padding-top: env(safe-area-inset-top);
  box-sizing: content-box;
  border-bottom: 1px solid var(--line);
}
.adaptive-dialog__title-icon {
  margin-right: 4px;
  vertical-align: -2px;
}
.adaptive-dialog__title {
  flex: 1 1 auto;
  min-width: 0;
  margin: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.adaptive-dialog__primary {
  min-height: 44px;
  font-size: 15px;
  font-weight: 600;
}
.adaptive-dialog__more {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 16px;
}
.adaptive-dialog__body {
  flex: 1 1 auto;
  min-height: 0;
  padding: 16px 16px calc(24px + env(safe-area-inset-bottom));
  overflow-y: auto;
  overscroll-behavior: contain;
}
</style>

<style>
/* 整页从底下升上来。v-dialog 把内容传送到 body 下，这几条写不进 scoped。 */
.adaptive-dialog__page-content.adaptive-dialog-page-enter-active {
  transition: transform var(--dur-slow) var(--ease-move);
}
.adaptive-dialog__page-content.adaptive-dialog-page-leave-active {
  transition: transform var(--dur-quick) var(--ease-in);
}
.adaptive-dialog__page-content.adaptive-dialog-page-enter-from,
.adaptive-dialog__page-content.adaptive-dialog-page-leave-to {
  transform: translateY(100%);
}
@media (prefers-reduced-motion: reduce) {
  .adaptive-dialog__page-content.adaptive-dialog-page-enter-active,
  .adaptive-dialog__page-content.adaptive-dialog-page-leave-active {
    transition: none;
  }
}
</style>
