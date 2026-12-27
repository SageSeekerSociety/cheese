<script setup lang="ts">
import type { QuotedContext } from '../../lib/quotedContext'

import { computed } from 'vue'

import { t } from '@/i18n'
import { quoteSummary } from '@/lib/quoteSummary'
import { webPickLabel } from '@/lib/webPickLabel'

const props = defineProps<{ quote: QuotedContext }>()

/** 一句话说出这是哪一处（`quoteSummary`，输入框上那枚引用标签读的也是它）。 */
const summary = computed(() => quoteSummary(props.quote))
/** 文件身份那一半（路径、来源、版本）。网页框选的区域只带网址，没有这几样 —— 在
 *  这里先收窄再取字段：`quote.path` 在只带网址的那一支上不存在，拿联集直接取连编译
 *  都过不去。 */
const path = computed(() => ('path' in props.quote ? props.quote.path : ''))
const identityLine = computed(() => {
  const quote = props.quote
  // 「在看哪一份」只有路径，没有来源和版本可说。
  if (!('path' in quote) || quote.kind === 'viewing') return ''
  return (
    t(quote.source === 'committed' ? 'slides.sourceCommitted' : 'slides.sourceLive') +
    ' · ' +
    t('work.room.preview.readVersion', { version: quote.version })
  )
})
/** 网页引用说明在哪：圈中的一处说它的名字（标题或标签），应用上框的一块说网址。 */
const webWhere = computed(() => {
  const quote = props.quote
  if (quote.kind === 'web-element' || quote.kind === 'web-text') return webPickLabel(quote.label, quote.tag)
  if (quote.kind === 'web-region') return quote.url
  return ''
})
const pinWhere = computed(() =>
  props.quote.kind === 'page-pin'
    ? t('work.room.preview.pinWhere', {
        left: Math.round(props.quote.x * 100),
        top: Math.round(props.quote.y * 100),
      })
    : ''
)
/** 图片上框的那一块：位置是原图像素，不是比例——图片有一份不变的原图。 */
const imageWhere = computed(() =>
  props.quote.kind === 'image-region'
    ? t('work.room.preview.imageRegionWhere', {
        x: props.quote.x,
        y: props.quote.y,
        w: props.quote.width,
        h: props.quote.height,
      })
    : ''
)
/** 正文那一段属于哪一节；没有标题就是文件开头。 */
const rangeWhere = computed(() =>
  props.quote.kind === 'text-range'
    ? props.quote.heading
      ? t('work.room.preview.mdHeading', { heading: props.quote.heading })
      : t('work.room.preview.mdTop')
    : ''
)
</script>

<template>
  <details class="message-quote">
    <summary>{{ summary }}</summary>
    <div v-if="path" class="message-quote__path">{{ path }}</div>
    <div v-if="identityLine" class="message-quote__identity">{{ identityLine }}</div>
    <div v-if="quote.kind === 'text-range'" class="message-quote__where">{{ rangeWhere }}</div>
    <div v-if="quote.kind === 'slide-page' || quote.kind === 'text-range'" class="message-quote__text">
      {{ quote.text }}
    </div>
    <div v-else-if="quote.kind === 'sheet-cell'" class="message-quote__text">
      {{ quote.value || t('work.room.preview.emptyCell') }}
    </div>
    <div v-else-if="quote.kind === 'sheet-range'" class="message-quote__text">
      <!-- An all-empty area flattens to tabs and newlines: truthy, but nothing a reader
           reads. So this one tests for blank, not for falsy. -->
      {{ quote.text.trim() ? quote.text : t('work.room.preview.emptyCell') }}
    </div>
    <div v-else-if="quote.kind === 'page-pin'" class="message-quote__where">{{ pinWhere }}</div>
    <template v-else-if="quote.kind === 'web-element' || quote.kind === 'web-text'">
      <div class="message-quote__where">{{ webWhere }}</div>
      <div class="message-quote__text">{{ quote.text }}</div>
    </template>
    <div v-else-if="quote.kind === 'web-region'" class="message-quote__where">{{ webWhere }}</div>
    <div v-else-if="quote.kind === 'image-region'" class="message-quote__where">{{ imageWhere }}</div>
  </details>
</template>

<style scoped>
.message-quote {
  margin-top: 8px;
  padding: 8px 10px;
  border: 1px solid var(--line-2);
  border-radius: var(--radius-sm);
  color: var(--text);
  background: var(--surface);
  font-size: 13px;
  line-height: var(--lh-13);
}
/* 展开收起过渡高度，和对话里的事件行同一种写法；不认 ::details-content 的浏览器照旧直接展开。 */
.message-quote {
  interpolate-size: allow-keywords;
}
.message-quote::details-content {
  height: 0;
  overflow: clip;
  transition:
    height var(--dur-quick) var(--ease-in),
    content-visibility var(--dur-quick) allow-discrete;
}
.message-quote[open]::details-content {
  height: auto;
  transition:
    height var(--dur-base) var(--ease-out),
    content-visibility var(--dur-base) allow-discrete;
}
.message-quote summary {
  cursor: pointer;
  font-weight: 500;
}
.message-quote__path,
.message-quote__text,
.message-quote__where {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.message-quote__path {
  margin-top: 8px;
}
.message-quote__identity {
  margin-top: 4px;
  color: var(--faint);
  font-size: 12px;
  line-height: var(--lh-12);
}
.message-quote__text {
  margin-top: 8px;
  max-height: 240px;
  overflow-y: auto;
}
.message-quote__where {
  margin-top: 8px;
  color: var(--faint);
}
</style>
