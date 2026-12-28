<script setup lang="ts">
// 输入框里跟着这条消息一起走的一样东西：回复的那条、引用、待发的一个附件。
//
// 给了 `detail` 插槽的那一枚（引用）点名字展开一块浮层，看它到底引的是什么：哪份文件、
// 哪一版、哪一段原文。没给的照旧只有悬停气泡里的全名。
//
// 两样用同一种标签：左边一个记号说它是什么，中间是名字，右边一个 × 把它拿掉。
// 回复原来是输入框上面单独的一条横栏，附件是框里一排带边框的方块——同一件事
// （「这条消息还带着什么」）两种长相，而方块的边框套在输入框的边框里，是框中框。
defineProps<{
  /** 名字。标签窄，放不下就截断，全文在悬停气泡里。 */
  label: string
  /** × 的读屏标签：拿掉的是哪一个。 */
  removeLabel: string
  /** 回复那一枚：字淡一档，它说的是上下文，不是这条消息带着的东西。 */
  quiet?: boolean
  /** 这一枚没成（附件上传失败）：名字改成错误墨色，并多一颗重试。
   *  它不是「带走的东西」，是「还没成的东西」，所以和回复/正常附件区分开。 */
  failed?: boolean
  /** 没成的原因，接在悬停气泡里的名字后面；服务端没说就没有。 */
  reason?: string
  /** 重试那颗的读屏标签；给了才画。 */
  retryLabel?: string
  /** 拿掉了、还留着位置的那一枚（芝士面板里关掉的「当前页面」）：名字划掉，
   *  × 换成一颗 +，点了带回来。给了 `restoreLabel` 才是这一种。 */
  restoreLabel?: string
}>()
const emit = defineEmits<{ (e: 'remove'): void; (e: 'retry'): void; (e: 'restore'): void }>()
</script>

<template>
  <span class="chip" :class="{ 'chip--quiet': quiet, 'chip--failed': failed, 'chip--off': !!restoreLabel }">
    <span class="chip__face"><slot name="face" /></span>
    <span v-if="$slots.detail" class="chip__label chip__label--open" role="button" tabindex="0">
      {{ label }}
      <v-menu activator="parent" location="top start" :offset="8" :close-on-content-click="false">
        <div class="chip__detail"><slot name="detail" /></div>
      </v-menu>
    </span>
    <span v-else class="chip__label">{{ label }}</span>
    <!-- 名字在标签边缘就截断了，全名得有地方看。不用 title：系统原生气泡要停约
         一秒才弹，又是屏幕上唯一不跟随主题的东西。 -->
    <v-tooltip v-if="!$slots.detail" activator="parent" location="top">
      <div>{{ label }}</div>
      <div v-if="reason">{{ reason }}</div>
    </v-tooltip>
    <!-- The failed chip's retry: the upload did not go through, the File is
         still in hand, one press sends the same bytes again. -->
    <button
      v-if="retryLabel"
      type="button"
      class="chip__retry"
      :aria-label="retryLabel"
      :title="retryLabel"
      @click="emit('retry')"
    >
      <v-icon size="13">mdi-refresh</v-icon>
    </button>
    <button v-if="restoreLabel" type="button" class="chip__x" :aria-label="restoreLabel" @click="emit('restore')">
      <v-icon size="12">mdi-plus</v-icon>
    </button>
    <button v-else type="button" class="chip__x" :aria-label="removeLabel" @click="emit('remove')">
      <v-icon size="12">mdi-close</v-icon>
    </button>
  </span>
</template>

<style scoped>
/* 能展开的那一枚：名字点得动。 */
.chip__label--open {
  cursor: pointer;
}
.chip__label--open:hover {
  color: var(--ink);
}
.chip__detail {
  max-width: 360px;
  padding: 8px 12px;
  border: 1px solid var(--line-2);
  border-radius: var(--radius-lg);
  background: var(--raised);
  box-shadow: var(--shadow-2);
}
/* 28px 高，和动作行的按钮一个高度；底色而不是边框，框里不再套框。 */
.chip {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 6px;
  max-width: 280px;
  height: 28px;
  padding: 0 2px 0 4px;
  border-radius: var(--radius-md);
  background: var(--fill);
  color: var(--text);
  font-size: 12px;
  line-height: var(--lh-12);
}
.chip--quiet {
  max-width: 320px;
  color: var(--muted);
}
/* 上传失败：名字用危险墨色（不是危险记号色——那是描边/圆点的），一眼看出哪一枚
   没成。 */
.chip--failed .chip__label {
  color: var(--danger-ink);
}
/* 记号占 20px 见方，在 28px 高的标签里上下各留 4px。 */
.chip__face {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  color: var(--faint);
}
/* 附件的缩略图（.att-face，style.css）在别处是 40px，这里缩进 20px 的记号格。 */
.chip__face :deep(.att-face) {
  width: 20px;
  height: 20px;
}
.chip--off .chip__label {
  color: var(--muted);
  text-decoration: line-through;
}
.chip__label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.chip__x {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: var(--radius-sm);
  color: var(--faint);
  cursor: pointer;
  transition:
    background-color var(--dur-quick) var(--ease-standard),
    color var(--dur-quick) var(--ease-standard);
}
.chip__x:hover {
  background: var(--line-2);
  color: var(--ink);
}
/* 重试那颗：和 ✕ 同一副骨架，但它是这一枚要做的下一件事，用危险记号色认出来。 */
.chip__retry {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: var(--radius-sm);
  color: var(--danger);
  cursor: pointer;
  transition:
    background-color var(--dur-quick) var(--ease-standard),
    color var(--dur-quick) var(--ease-standard);
}
.chip__retry:hover {
  background: var(--line-2);
  color: var(--danger-ink);
}
/* 触屏上手指点得中：✕、重试画出来还是 22px，能点的范围撑到 44×44。 */
@media (pointer: coarse) {
  .chip__x,
  .chip__retry {
    position: relative;
  }
  .chip__x::before,
  .chip__retry::before {
    content: '';
    position: absolute;
    top: 50%;
    left: 50%;
    width: max(100%, 44px);
    height: max(100%, 44px);
    transform: translate(-50%, -50%);
  }
}
</style>
