<script setup lang="ts">
import { onBeforeUnmount, watch } from 'vue'
import { useI18n } from 'vue-i18n'

/**
 * UndoStrip.vue — 分诊写下去之后那条 32px 的撤销条。
 *
 * 分诊是单键操作（`1`/`2`/`3`），误触的代价必须是「再按一次 `U`」，而不是去翻列表找
 * 刚才那条 —— 这条横幅存在的全部理由就是这个，所以它**自己会走**（5s），栈深 1：
 * 第二次分诊把上一条顶掉，不是排队。
 *
 * 到点只 emit `dismiss`；出现和收走的动画由父组件的 `<Transition name="ustrip">` 播 ——
 * 组件没资格在自己的树里把自己删掉，点「撤销」、点关闭、到点三条路因此收得一样。
 */
defineOptions({ name: 'UndoStrip' })

const props = withDefaults(
  defineProps<{
    /** 已拼好的整句（`feedback.undo.message`），这里不再拼文案：状态名归调用方。 */
    message: string
    /** 停留多久。测试与「连按两下」的脚本要能把它调小。 */
    timeoutMs?: number
  }>(),
  { timeoutMs: 5000 }
)

const emit = defineEmits<{ (e: 'undo'): void; (e: 'dismiss'): void }>()

const { t } = useI18n()

let dismissTimer: ReturnType<typeof setTimeout> | undefined

function arm() {
  clearTimeout(dismissTimer)
  dismissTimer = setTimeout(() => emit('dismiss'), props.timeoutMs)
}

arm()

// 同一个实例被复用（父组件没换 key）时，`message` 变了就是**换了一条撤销**。旧计时器
// 必须作废：不然上一条的 5s 会把这一条提前收走，用户看到的是「按了 1，提示闪一下没了」，
// 而这条 bug 只在「两次分诊间隔 < 5s」时出现 —— 恰恰是最常见的用法。
watch([() => props.message, () => props.timeoutMs], arm)

onBeforeUnmount(() => clearTimeout(dismissTimer))
</script>

<template>
  <div class="ustrip" role="status" aria-live="polite">
    <span class="ustrip__msg">{{ props.message }}</span>
    <button type="button" class="ustrip__undo pressable" @click="emit('undo')">{{ t('feedback.undo.action') }}</button>
    <!-- 关闭是纯图标，名字只能挂在 aria-label 上。 -->
    <button
      type="button"
      class="ustrip__close tap-target"
      :aria-label="t('navigation.shell.close')"
      @click="emit('dismiss')"
    >
      <v-icon icon="mdi-close" size="16" />
    </button>
  </div>
</template>

<style scoped>
/* 固定在视口底部 16px、水平居中。用 fixed 而不是 absolute：这条横幅由队列页渲染，
   而队列页的滚动容器长什么样是那一线的事 —— 钉在视口上，挂在哪棵 DOM 里都对。

   下面要再让出 `safe-area-inset-bottom`：16px 落在 iPhone 那条 Home 横杠里，撤销
   那颗按钮会被压住点不到。桌面和没有安全区的设备上 `env()` 是 0，长度不变。 */
.ustrip {
  display: flex;
  position: fixed;
  bottom: calc(16px + env(safe-area-inset-bottom, 0px));
  left: 50%;
  z-index: var(--z-shell);
  align-items: center;
  box-sizing: border-box;
  gap: 12px;
  width: max-content;
  height: 32px;
  max-width: calc(100vw - 32px);
  min-width: 320px;
  padding: 0 8px 0 12px;
  font-size: 13px;
  line-height: var(--lh-13);
  color: var(--surface);
  background: var(--ink);
  border-top-left-radius: var(--radius-md);
  border-top-right-radius: var(--radius-md);
  border-bottom-right-radius: var(--radius-md);
  border-bottom-left-radius: var(--radius-md);
  box-shadow: var(--shadow-1);
  transform: translateX(-50%);
}

.ustrip__msg {
  white-space: nowrap;
}

/* 「撤销」是这条横幅上唯一的主操作，做成描边小按钮；hover 时整块反色（只改颜色，
   不动位置），让它在深底上明确是个可点的东西。 */
.ustrip__undo {
  flex: 0 0 auto;
  height: 20px;
  padding: 0 8px;
  font-size: 12px;
  font-weight: 600;
  line-height: var(--lh-12);
  color: var(--surface);
  cursor: pointer;
  background: transparent;
  border: 1px solid currentcolor;
  border-top-left-radius: var(--radius-sm);
  border-top-right-radius: var(--radius-sm);
  border-bottom-right-radius: var(--radius-sm);
  border-bottom-left-radius: var(--radius-sm);
}

.ustrip__undo:hover {
  color: var(--ink);
  background: var(--surface);
}

.ustrip__close {
  /* 相对定位给 .tap-target：20px 的关闭，手指要点得中（§3.6）。 */
  position: relative;
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  padding: 0;
  color: var(--surface);
  cursor: pointer;
  background: transparent;
  border: 0;
  opacity: 0.7;
}

.ustrip__close:hover {
  opacity: 1;
}

/* `transform` 里必须把居中的 translateX 一起写上：只写 translateY 会让它先跳到屏幕左边
   再升上来。 */
.ustrip-enter-active {
  transition:
    opacity var(--dur-base) var(--ease-out),
    transform var(--dur-base) var(--ease-out);
}

.ustrip-leave-active {
  pointer-events: none;
  transition:
    opacity var(--dur-quick) var(--ease-in),
    transform var(--dur-quick) var(--ease-in);
}

.ustrip-enter-from,
.ustrip-leave-to {
  opacity: 0;
  transform: translateX(-50%) translateY(8px);
}

.ustrip-enter-to,
.ustrip-leave-from {
  transform: translateX(-50%);
}
</style>
