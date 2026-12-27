<script setup lang="ts">
// 表格里点开的那一行明细：<tr> 自己没有能过渡的高度，所以折叠放在它唯一的一格里
// （FoldTransition），行跟着被撑开、合上。没打开过没有这一行，收完整行拿掉。
//
// 行高和内边距写成内联：表格壳给每一行钉了最小高度、给每一格留了边距，那两样会让收到底的
// 行仍占着一截。要留的边距写在传进来的 class 上，它落在被折叠的那一层里。
import { getCurrentInstance, nextTick, ref, watch } from 'vue'

import FoldTransition from './FoldTransition.vue'

defineOptions({ inheritAttrs: false })

const props = defineProps<{ open: boolean; colspan: number }>()

// 调用方的 scoped 标记只到得了 <tr>，页面给单元格写的字号、颜色和落在
// 折叠内层的 class 都够不着：这两处一并补上（同 FoldTransition）。
const scopeId = getCurrentInstance()?.vnode.scopeId
const scope = scopeId ? { [scopeId]: '' } : {}

const mounted = ref(props.open)
const shown = ref(props.open)

watch(
  () => props.open,
  async (open) => {
    if (open && !mounted.value) {
      mounted.value = true
      // 先以合着的样子进表格，下一拍再展开，才有一段高度可走。
      await nextTick()
    }
    shown.value = props.open
  }
)

function onClosed(): void {
  if (!props.open) mounted.value = false
}
</script>

<template>
  <tr v-if="mounted" style="height: 0">
    <td v-bind="scope" :colspan="colspan" style="padding: 0">
      <FoldTransition v-bind="{ ...scope, ...$attrs }" :open="shown" @closed="onClosed">
        <slot />
      </FoldTransition>
    </td>
  </tr>
</template>
