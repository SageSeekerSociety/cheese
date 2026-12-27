<script setup lang="ts">
// 折叠的箭头：同一个箭头转过去，不是换成另一个图标。`closed` 是收着时指向哪边：
// 树和分组指右（打开指下），正文里的「展开」指下（打开指上），往上展开的托盘指上。
withDefaults(defineProps<{ open: boolean; closed?: 'right' | 'down' | 'up'; size?: number | string }>(), {
  closed: 'right',
  size: 16,
})
</script>

<template>
  <v-icon
    :size="size"
    :icon="`mdi-chevron-${closed}`"
    class="fold-chevron"
    :class="{ 'fold-chevron--open': open, 'fold-chevron--flip': closed !== 'right' }"
    aria-hidden="true"
  />
</template>

<style scoped>
.fold-chevron {
  transition: transform var(--dur-base) var(--ease-move);
}
.fold-chevron--open {
  transform: rotate(90deg);
}
.fold-chevron--open.fold-chevron--flip {
  transform: rotate(180deg);
}
</style>
