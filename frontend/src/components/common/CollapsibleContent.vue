<template>
  <div class="collapse-container">
    <div
      ref="contentDiv"
      v-mutate.attr.sub.child.char.immediate="onContentMutation"
      class="collapse-content"
      :class="{ 'collapse-content--opening': opening }"
      :style="contentDivStyles"
      @transitionend.self="opening = false"
    >
      <slot></slot>
    </div>

    <Transition name="m-fade">
      <div v-if="shouldShowBtn" class="collapse-more">
        <!-- eslint-disable-next-line vuejs-accessibility/click-events-have-key-events, vuejs-accessibility/no-static-element-interactions -- the fade above the button is a bigger target for the pointer; the button inside is the keyboard's way, and its click lands here -->
        <div class="collapse-button-container" @click="show = true">
          <slot name="button">
            <BaseButton kind="ghost" block :ripple="false" prepend-icon="mdi-chevron-down" class="collapse-button">
              {{ t('questions.detail.buttons.showAll') }}
            </BaseButton>
          </slot>
        </div>
      </div>
    </Transition>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, toRefs, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import BaseButton from '@/components/base/BaseButton.vue'

const { t } = useI18n()

const props = defineProps<{
  maxHeight: number
}>()

const { maxHeight } = toRefs(props)

const show = defineModel<boolean>({
  default: false,
})

const contentHeightNotEnough = ref(false)

const contentDiv = ref<HTMLElement | null>(null)
const contentHeight = ref(0)
const onContentMutation = () => {
  if (!contentDiv.value) return
  contentHeight.value = contentDiv.value.scrollHeight
  contentHeightNotEnough.value = contentHeight.value <= maxHeight.value
}

const shouldShowBtn = computed(() => !show.value && !contentHeightNotEnough.value)

// 展开时从收着的高度长到内容的高度，到位就不再限高：里面的图片后来才读出来也不会被截住。
// 内容比一屏半还高时直接到位（和 FoldTransition 同一条规则）。
const opening = ref(false)
watch(
  show,
  (now) => {
    // 图片后来才读出来、窗口变窄都会改它的高度：点开的这一刻重新量。
    if (now) onContentMutation()
    opening.value = now && !contentHeightNotEnough.value && contentHeight.value <= window.innerHeight * 1.5
  },
  { flush: 'sync' }
)

const contentDivStyles = computed(() => {
  if (!show.value && !contentHeightNotEnough.value) return { maxHeight: `${maxHeight.value}px` }
  return opening.value ? { maxHeight: `${contentHeight.value}px` } : undefined
})
</script>

<style lang="scss" scoped>
.collapse-container {
  position: relative;

  .collapse-content {
    overflow: hidden;
    position: relative;

    &--opening {
      transition: max-height var(--dur-base) var(--ease-out);
    }
  }

  .collapse-more {
    position: absolute;
    bottom: 0;
    left: 0;
    width: 100%;
  }

  .collapse-button-container {
    padding-top: 64px;
    background: linear-gradient(rgba(var(--v-theme-background), 0), rgba(var(--v-theme-background), 1));
    opacity: 0.75;
    transition: opacity var(--dur-quick) var(--ease-standard);
    cursor: pointer;
    text-align: center;

    &:hover {
      opacity: 1;
    }
  }
}
</style>
