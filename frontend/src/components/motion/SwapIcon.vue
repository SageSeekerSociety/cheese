<script setup lang="ts">
// 一个会换的图标：复制 → 对勾、播放 → 暂停、眼睛睁开 → 闭上。旧的缩小淡出、新的在同一格
// 里长出来，两个叠着交接，图标的位置和行宽都不动。
withDefaults(defineProps<{ icon: string; size?: number | string }>(), { size: undefined })
</script>

<template>
  <span class="swap-icon">
    <Transition name="swap-icon">
      <v-icon :key="icon" :size="size" :icon="icon" class="swap-icon__glyph" />
    </Transition>
  </span>
</template>

<style scoped>
.swap-icon {
  display: inline-grid;
  flex: none;
  vertical-align: middle;
}
.swap-icon__glyph {
  grid-area: 1 / 1;
}
.swap-icon-enter-active {
  transition:
    transform var(--dur-base) var(--ease-out),
    opacity var(--dur-quick) var(--ease-out);
}
.swap-icon-leave-active {
  transition:
    transform var(--dur-quick) var(--ease-in),
    opacity var(--dur-press) var(--ease-in);
}
.swap-icon-enter-from,
.swap-icon-leave-to {
  opacity: 0;
  transform: scale(0.6);
}
</style>
