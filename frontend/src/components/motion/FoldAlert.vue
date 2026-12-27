<script setup lang="ts">
// 表单上方、弹窗底部那条提示（出错、已发送、等待中）。有文案就展开、清空就收起，下面的
// 表单跟着让位而不是被顶一下。调用处只给文案，不写 v-if：条件写在外面，收起就播不出来。
import { ref, watch } from 'vue'

import { useHeldValue } from '@/composables/useHeldValue'

import FoldTransition from '@/components/motion/FoldTransition.vue'

defineOptions({ inheritAttrs: false })

const props = withDefaults(
  defineProps<{
    text: string | null | undefined
    type?: 'error' | 'success' | 'info'
    density?: 'comfortable' | 'compact'
  }>(),
  { type: 'error', density: 'comfortable' }
)

const held = useHeldValue(() => (props.text ? { text: props.text, type: props.type } : null))

// `closable` 时点了叉：这一条收起，换一条文案再出来。
const dismissed = ref(false)
watch(
  () => props.text,
  () => {
    dismissed.value = false
  }
)
</script>

<template>
  <FoldTransition :open="!!text && !dismissed">
    <!-- Attributes land on the alert itself: a margin on the fold would survive the collapse. -->
    <v-alert
      variant="tonal"
      v-bind="$attrs"
      :type="held?.type"
      :density="density"
      :model-value="true"
      @update:model-value="dismissed = true"
    >
      {{ held?.text }}
    </v-alert>
  </FoldTransition>
</template>
