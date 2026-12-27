<script setup lang="ts">
// 角标里的那个数：99 以内滚着变，再多写成 99+，不再滚。
import RollingNumber from '@/components/motion/RollingNumber.vue'
import { countLabel } from '@/lib/topicTree'

defineProps<{ value: number }>()
</script>

<template>
  <RollingNumber v-if="value <= 99" :value="value" />
  <template v-else>{{ countLabel(value) }}</template>
</template>
