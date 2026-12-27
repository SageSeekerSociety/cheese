<script setup lang="ts">
// 面板里「看这张图」那一行：缩放档位、旋转、翻转、裁剪、调色、还原。
//
// 「在图上说」那一行是 `DesignSketchToolbar`，两行分开：上行的东西只改读者看到的样子，
// 原图不动；下行的东西会把一张新图交给房间里。摆成一行会让人分不清哪颗按钮会改动文件。
import type { ImageAdjust } from '@/lib/imageEdit'

import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useResizeObserver } from '@vueuse/core'

import { t } from '@/i18n'
import { usePreviewNarrow } from '@/lib/previewNarrow'

const props = defineProps<{
  scale: number
  /** 当前是哪一档：适应视口 / 适应宽度 / 实际像素 / 自定义。 */
  mode: 'fitv' | 'fitw' | 'actual' | 'custom'
  adjust: ImageAdjust
  edited: boolean
  cropping: boolean
  /** 亮度、饱和度那半行摊开着没有。开着与否由上面拿着，按钮只照着画。 */
  toneOpen: boolean
  /** 这张图有没有定高可适应：没有就不摆「适应视口」（见 DesignImage 的 `fitsHeight`）。 */
  fitsHeight: boolean
}>()
const emit = defineEmits<{
  zoom: [factor: number]
  mode: ['fitv' | 'fitw' | 'actual']
  rotate: []
  flip: []
  crop: []
  tone: [open: boolean]
  restore: []
}>()

/** 调过色时按钮一直亮着，摊开着也亮——「改过」和「开着」是两件事，亮的是前面那件。 */
const toneLit = computed(() => props.toneOpen || props.adjust.brightness !== 100 || props.adjust.saturation !== 100)

// 窄面板（手机、拖窄的右栏）里旋转、翻转这几颗只留图标，名字放进悬停提示和读屏名。
// 还放不下的部分照旧横滚；滚得动的那一头淡出，读者看得出后面还有按钮。
const root = ref<HTMLElement | null>(null)
const scroller = ref<HTMLElement | null>(null)
const { narrow } = usePreviewNarrow(root)
const moreStart = ref(false)
const moreEnd = ref(false)
function measureScroll() {
  const el = scroller.value
  if (!el) return
  moreStart.value = el.scrollLeft > 1
  moreEnd.value = el.scrollLeft + el.clientWidth < el.scrollWidth - 1
}
useResizeObserver(scroller, measureScroll)
// 收成图标、放回文字会让里面变宽变窄，而滚动那一段自己的宽跟着父级走、不变：补量一次。
watch(narrow, () => void nextTick(measureScroll))
onMounted(measureScroll)

const zoomModes = computed(() =>
  props.fitsHeight ? (['fitv', 'fitw', 'actual'] as const) : (['fitw', 'actual'] as const)
)
</script>

<template>
  <div ref="root" class="design-view-tools" role="group" :aria-label="t('design.viewTools')">
    <div
      ref="scroller"
      class="design-view-tools__scroll"
      :class="{ 'is-more-start': moreStart, 'is-more-end': moreEnd }"
      @scroll.passive="measureScroll"
    >
      <button
        type="button"
        class="dt-btn pressable"
        :aria-label="t('design.zoomOut')"
        :disabled="scale <= 0.1"
        @click="emit('zoom', 1 / 1.25)"
      >
        −
      </button>
      <select
        class="dt-select"
        :value="mode"
        :aria-label="t('design.zoomMode')"
        @change="emit('mode', ($event.target as HTMLSelectElement).value as 'fitv' | 'fitw' | 'actual')"
      >
        <option v-for="value in zoomModes" :key="value" :value="value">
          {{ t(`design.zoomModeOption.${value}`) }}
        </option>
        <option v-if="mode === 'custom'" value="custom">{{ t('design.zoomModeOption.custom') }}</option>
      </select>
      <button
        type="button"
        class="dt-btn pressable"
        :aria-label="t('design.zoomIn')"
        :disabled="scale >= 3"
        @click="emit('zoom', 1.25)"
      >
        ＋
      </button>
      <output class="dt-pct" :aria-label="t('design.scale')">{{ Math.round(scale * 100) }}%</output>
      <span class="dt-sep" />
      <button
        type="button"
        class="dt-btn dt-btn--text pressable"
        :aria-label="narrow ? t('design.rotate') : undefined"
        :title="t('design.rotateHint')"
        @click="emit('rotate')"
      >
        <i class="mdi mdi-rotate-right" aria-hidden="true" /><span v-if="!narrow">{{ t('design.rotate') }}</span>
      </button>
      <button
        type="button"
        class="dt-btn dt-btn--text pressable"
        :aria-label="narrow ? t('design.flip') : undefined"
        :class="{ 'is-on': adjust.flip }"
        :aria-pressed="adjust.flip"
        :title="t('design.flipHint')"
        @click="emit('flip')"
      >
        <i class="mdi mdi-flip-horizontal" aria-hidden="true" /><span v-if="!narrow">{{ t('design.flip') }}</span>
      </button>
      <button
        type="button"
        class="dt-btn dt-btn--text pressable"
        :aria-label="narrow ? t('design.crop') : undefined"
        :class="{ 'is-on': cropping }"
        :aria-pressed="cropping"
        :title="t('design.cropHint')"
        @click="emit('crop')"
      >
        <i class="mdi mdi-crop" aria-hidden="true" /><span v-if="!narrow">{{ t('design.crop') }}</span>
      </button>
      <button
        type="button"
        class="dt-btn dt-btn--text pressable"
        :aria-label="narrow ? t('design.toneLabel') : undefined"
        :class="{ 'is-on': toneLit }"
        :aria-expanded="toneOpen"
        :title="t('design.toneHint')"
        @click="emit('tone', !toneOpen)"
      >
        <i class="mdi mdi-tune-variant" aria-hidden="true" /><span v-if="!narrow">{{ t('design.toneLabel') }}</span>
      </button>
      <button
        type="button"
        class="dt-btn dt-btn--text pressable"
        :aria-label="narrow ? t('design.restore') : undefined"
        :disabled="!edited"
        :title="t('design.restoreHint')"
        @click="emit('restore')"
      >
        <i class="mdi mdi-backup-restore" aria-hidden="true" /><span v-if="!narrow">{{ t('design.restore') }}</span>
      </button>
    </div>
    <div class="design-view-tools__actions"><slot name="actions" /></div>
  </div>
</template>

<style scoped>
.design-view-tools {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 4px 8px;
  border-bottom: 1px solid var(--line);
}
/* 这一行的落点（在新窗口打开）按自己的宽摆：不给它定宽，窄面板里横滚那一段把它挤到
   一个字宽，字就一个一个竖着排下去，这一行被撑到一百多像素高，图没地方了。 */
.design-view-tools__actions {
  display: flex;
  flex: none;
  align-items: center;
  white-space: nowrap;
}
/* 只让这一行横滚；右边那几样（在新窗口打开）是这一行的落点，滚出去就按不到了。 */
.design-view-tools__scroll {
  display: flex;
  flex: 1 1 auto;
  min-width: 0;
  align-items: center;
  gap: 4px;
  overflow-x: auto;
  scrollbar-width: none;
}
.design-view-tools__scroll.is-more-end {
  mask-image: linear-gradient(to right, var(--text) calc(100% - 28px), transparent);
}
.design-view-tools__scroll.is-more-start {
  mask-image: linear-gradient(to right, transparent, var(--text) 28px);
}
.design-view-tools__scroll.is-more-start.is-more-end {
  mask-image: linear-gradient(to right, transparent, var(--text) 28px, var(--text) calc(100% - 28px), transparent);
}
.design-view-tools__scroll::-webkit-scrollbar {
  display: none;
}
.dt-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 28px;
  padding: 0 8px;
  color: var(--text);
  font-size: 13px;
  line-height: var(--lh-13);
  white-space: nowrap;
  background: none;
  border: 0;
  border-radius: var(--radius-sm);
  cursor: pointer;
  flex: none;
}
.dt-btn:hover:not(:disabled) {
  background: var(--fill-2);
}
.dt-btn:disabled {
  color: var(--faint);
  opacity: 0.45;
  cursor: default;
}
.dt-btn:focus-visible {
  outline: 2px solid var(--accent);
}
.dt-btn.is-on {
  color: var(--accent);
  background: var(--fill-2);
}
.dt-btn .mdi {
  font-size: 16px;
  line-height: 1;
}
.dt-select {
  height: 28px;
  padding: 0 6px;
  color: var(--text);
  font-size: 13px;
  background: none;
  border: 0;
  border-radius: var(--radius-sm);
  cursor: pointer;
}
.dt-select:hover {
  background: var(--fill-2);
}
.dt-pct {
  min-width: 42px;
  color: var(--text);
  font-size: 13px;
  text-align: center;
  font-variant-numeric: tabular-nums;
}
.dt-sep {
  flex: none;
  width: 1px;
  height: 16px;
  margin: 0 5px;
  background: var(--line-2);
}
</style>
