<script setup lang="ts">
// 展开、收起的一块内容：高度从 0 长到自己的高度，旁边的东西跟着让位，不跳（§9.2）。
//
// 中途改主意从当前位置接着走：收到一半又点开，用的还是同一个元素（v-show），高度从那一刻
// 往回走。`<Transition>` 里直接写 v-if 做不到——Vue 会先把正在离开的那个元素整个拿掉，
// 再从 0 开始演一遍。内容仍然只在打开时才存在：没打开过不渲染，收完就卸载。
//
// 高度每一帧都要排版。内容比一屏半还高时（长 diff、长日志）人本来就看不到它长到哪，
// 那时直接到位，只做淡入淡出。
import { getCurrentInstance, nextTick, ref, watch } from 'vue'

defineOptions({ inheritAttrs: false })

const props = defineProps<{ open: boolean }>()
/** 收完、内容已经卸载。 */
const emit = defineEmits<{ closed: [] }>()

// class 落在最里层，而 Vue 只把调用方的 scoped 标记打在组件的根上：这里补给它，调用方
// 写在 <FoldTransition class="x"> 上的 scoped 样式才选得中。
const scopeId = getCurrentInstance()?.vnode.scopeId
const scope = scopeId ? { [scopeId]: '' } : {}

const mounted = ref(props.open)
const plain = ref(false)
let leaving = false

watch(
  () => props.open,
  async (open) => {
    if (open) {
      mounted.value = true
      return
    }
    leaving = false
    await nextTick()
    // 没有过渡可演（测试里的 Transition 是个空壳）：直接卸载。
    if (!leaving) onClosed()
  }
)

function measure(el: Element): void {
  plain.value = el.scrollHeight > window.innerHeight * 1.5
}

function onEnter(el: Element): void {
  measure(el.firstElementChild ?? el)
}

function onBeforeLeave(el: Element): void {
  leaving = true
  measure(el.firstElementChild ?? el)
}

function onClosed(): void {
  if (props.open) return
  mounted.value = false
  emit('closed')
}
</script>

<template>
  <Transition name="m-fold" persisted @enter="onEnter" @before-leave="onBeforeLeave" @after-leave="onClosed">
    <div v-if="mounted" v-show="open" class="m-fold" :class="{ 'm-fold--plain': plain }">
      <!-- 裁切和内容分两层：内边距写在裁切那一层上收不到 0，收到底还剩一截，卸载时跳掉。 -->
      <div class="m-fold__inner">
        <div v-bind="{ ...scope, ...$attrs }"><slot /></div>
      </div>
    </div>
  </Transition>
</template>
