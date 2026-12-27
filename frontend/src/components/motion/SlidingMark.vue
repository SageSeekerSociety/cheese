<script setup lang="ts">
// 一排里挑一个的那条选中标记：换了选项，标记从旧的那格滑到新的那格（§9.2），而不是这边
// 灭、那边亮。放进那一排的容器里就行，哪一格选中从 aria 上读（页签 aria-selected、单选
// aria-checked、链接 aria-current），所以读屏听到的和画出来的永远是同一格。
//
// 容器要有定位（position: relative）。`line` 是底边的一条线，`pill` 是整格的一块底；
// 颜色和圆角由使用方按类名给。只有换选项才滑：第一次出现、窗口变宽、文字变长都直接到位。
import { onBeforeUnmount, onMounted, ref } from 'vue'

withDefaults(defineProps<{ kind?: 'line' | 'pill' }>(), { kind: 'line' })

const SELECTED =
  '[aria-selected="true"], [aria-checked="true"], [aria-current]:not([aria-current="false"]), [aria-pressed="true"]'

const el = ref<HTMLElement | null>(null)
let current: Element | null = null
let sizes: ResizeObserver | null = null
let marks: MutationObserver | null = null

function place(): void {
  const mark = el.value
  const row = mark?.parentElement
  if (!mark || !row) return
  const target = row.querySelector<HTMLElement>(SELECTED)
  if (!target) {
    mark.style.opacity = '0'
    current = null
    return
  }
  const slides = current !== null && current !== target
  // 换选项的那一下之外，量到的变化都是布局变了：直接跟过去。正在滑的那 220ms 里不打断。
  if (!slides && current === target && mark.getAnimations?.().length) return
  current = target
  if (!slides) mark.style.transition = 'none'
  // offset* 不受祖先 transform 影响：放在菜单、对话框里时，外壳正在放大也量得对。
  mark.style.opacity = '1'
  mark.style.width = `${target.offsetWidth}px`
  mark.style.height = `${target.offsetHeight}px`
  mark.style.transform = `translate(${target.offsetLeft}px, ${target.offsetTop}px)`
  if (!slides) {
    void mark.offsetWidth
    mark.style.transition = ''
  }
}

function watchSizes(): void {
  const row = el.value?.parentElement
  if (!row || !sizes) return
  sizes.disconnect()
  sizes.observe(row)
  for (const child of row.children) if (child !== el.value) sizes.observe(child)
}

onMounted(() => {
  const row = el.value?.parentElement
  if (!row) return
  place()
  if (typeof ResizeObserver === 'function') {
    sizes = new ResizeObserver(() => place())
    watchSizes()
  }
  marks = new MutationObserver((changes) => {
    if (changes.some((c) => c.type === 'childList')) watchSizes()
    place()
  })
  marks.observe(row, {
    subtree: true,
    childList: true,
    attributes: true,
    attributeFilter: ['aria-selected', 'aria-checked', 'aria-current', 'aria-pressed'],
  })
})

onBeforeUnmount(() => {
  sizes?.disconnect()
  marks?.disconnect()
})
</script>

<template>
  <span ref="el" class="sliding-mark" :class="`sliding-mark--${kind}`" aria-hidden="true" @transitionend.self="place" />
</template>

<style scoped>
.sliding-mark {
  position: absolute;
  top: 0;
  left: 0;
  opacity: 0;
  pointer-events: none;
  transition:
    transform var(--dur-base) var(--ease-move),
    width var(--dur-base) var(--ease-move),
    height var(--dur-base) var(--ease-move);
}
.sliding-mark--line::after {
  position: absolute;
  inset: auto 0 0;
  height: 2px;
  content: '';
  background: var(--ink);
}
.sliding-mark--pill {
  background: var(--surface);
  border-radius: var(--radius-sm);
}
</style>
