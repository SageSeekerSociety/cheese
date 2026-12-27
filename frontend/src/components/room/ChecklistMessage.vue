<script setup lang="ts">
// 队友的步骤清单（`todo_write`）在对话里的样子。它就是队友发的一条消息，每次更新
// 都是改这同一条：一步一行，前面一个记号——✱ 加粗是正在做的，○ 是还没做的，✓ 淡下
// 去是做完的；做完时下面接一句结果；最底下一行小字说清单什么时候更新的。
//
// 记号用图标，不用字符：✱ ○ ✓ 的字重和基线随系统字体变，13px 上对不齐。消息正文里
// 写的是这几个字符，给看不到这里的读者（翻记录的队友、复制、通知预览）。
//
// 队友正在推进这张清单时（`live`），正在做的那一步的 ✱ 一边转一边开合，字上扫过
// 一道光——一眼看得出它还在干活。停下来的清单（这一轮结束了、或者是更早的一张）
// 只剩静止的 ✱：它说不出此刻有什么正在发生，就不该动。
//
// 写清单的人自己看它时（`editable`），每一步前面的记号是一颗按钮：点一下换到下
// 一个状态（还没做 → 正在做 → 做完 → 还没做），整份新清单交给外面去存——存的是整
// 份，和队友的 `todo_write` 一样。别人的清单只能看。
import type { ChecklistMeta, TodoItem } from '../../cx_types'

import { computed, onBeforeUnmount, ref, watch } from 'vue'

import { calendarDaysAgo, clockTime, dayTimeText } from '../../lib/dateText'
import { relTime } from '../../lib/relTime'
import SwapIcon from '../motion/SwapIcon.vue'

import { t } from '@/i18n'

const props = defineProps<{
  checklist: ChecklistMeta
  /** 清单最后一次写下的时刻：改过就是改的时刻，没改过就是发出的时刻。 */
  updatedAt: string
  edited: boolean
  /** 队友此刻正在推进这张清单。 */
  live?: boolean
  /** 这是看的人自己的清单：点记号改那一步的状态。 */
  editable?: boolean
}>()

const emit = defineEmits<{
  /** 改过一步之后的整份清单。 */
  (e: 'change', items: TodoItem[]): void
}>()

const NEXT: Record<TodoItem['status'], TodoItem['status']> = {
  pending: 'in_progress',
  in_progress: 'completed',
  completed: 'pending',
}

const STATUS_LABEL: Record<TodoItem['status'], string> = {
  pending: 'work.room.checklist.statusPending',
  in_progress: 'work.room.checklist.statusInProgress',
  completed: 'work.room.checklist.statusCompleted',
}

function advance(item: TodoItem) {
  emit(
    'change',
    props.checklist.items.map((it) => (it.id === item.id ? { ...it, status: NEXT[it.status] } : it))
  )
}

/** 转动的 ✱ 的八条辐。 */
const RAYS = Array.from({ length: 8 }, (_, i) => (i * 360) / 8)

const MARK: Record<TodoItem['status'], string> = {
  in_progress: 'mdi-asterisk',
  pending: 'mdi-circle-outline',
  completed: 'mdi-check',
}

// 今天之内说「刚刚 / N 分钟前 / N 小时前」，再往前按**日历天**说：「昨天 23:00」
// 「前天 23:00」。一直开着的房间里这句话得跟着变，所以还在今天之内就每半分钟重算
// 一次，过了零点不再动。
const now = ref(Date.now())
let timer: ReturnType<typeof setInterval> | undefined
function stopTicking() {
  clearInterval(timer)
  timer = undefined
}
/** 按日历天算还落在今天，这句话就还会变。 */
function stillToday(at: number): boolean {
  return calendarDaysAgo(at, now.value) <= 0
}
watch(
  () => props.updatedAt,
  () => {
    now.value = Date.now()
    stopTicking()
    if (stillToday(Date.parse(props.updatedAt))) {
      timer = setInterval(() => {
        now.value = Date.now()
        if (!stillToday(Date.parse(props.updatedAt))) stopTicking()
      }, 30_000)
    }
  },
  { immediate: true }
)
onBeforeUnmount(stopTicking)

const when = computed(() => {
  const at = Date.parse(props.updatedAt)
  const days = calendarDaysAgo(at, now.value)
  if (days <= 0) return relTime(props.updatedAt)
  if (days === 1) return `${t('work.room.chat.yesterday')} ${clockTime(at)}`
  return dayTimeText(at, now.value)
})
</script>

<template>
  <div class="checklist">
    <ul class="checklist__items">
      <li
        v-for="item in checklist.items"
        :key="item.id"
        class="checklist__item"
        :class="[`is-${item.status}`, { 'is-live': live && item.status === 'in_progress' }]"
      >
        <!-- One cell for the mark: a step starting, finishing or being ticked cross-fades in place. -->
        <span class="checklist__mark">
          <Transition name="m-fade">
            <svg
              v-if="live && item.status === 'in_progress'"
              class="checklist__spark"
              viewBox="-8 -8 16 16"
              width="14"
              height="14"
              aria-hidden="true"
            >
              <g class="checklist__spark-turn">
                <g class="checklist__spark-bloom">
                  <line
                    v-for="deg in RAYS"
                    :key="deg"
                    x1="0"
                    y1="-2.2"
                    x2="0"
                    y2="-6.6"
                    :transform="`rotate(${deg})`"
                  />
                </g>
              </g>
            </svg>
            <button
              v-else-if="editable"
              type="button"
              class="checklist__toggle pressable pressable--icon"
              :aria-label="
                t('work.room.checklist.advance', { step: item.subject, status: t(STATUS_LABEL[item.status]) })
              "
              :title="t(STATUS_LABEL[item.status])"
              @click="advance(item)"
            >
              <SwapIcon :icon="MARK[item.status]" :size="14" />
            </button>
            <SwapIcon v-else :icon="MARK[item.status]" :size="14" />
          </Transition>
        </span>
        <span class="checklist__subject">{{ item.subject }}</span>
      </li>
    </ul>
    <div v-if="checklist.result" class="checklist__result">
      <v-icon class="checklist__result-mark c-ok" size="15">mdi-check-circle</v-icon>
      <span>{{ checklist.result }}</span>
    </div>
    <div class="checklist__footer">
      <span>{{ t('work.room.checklist.updatedAt', { time: when }) }}</span>
      <span v-if="edited" class="checklist__edited">{{ t('work.room.message.edited') }}</span>
    </div>
  </div>
</template>

<style scoped>
.checklist__items {
  margin: 0;
  padding: 0;
  list-style: none;
}
.checklist__item {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 1px 0;
  font-size: 14px;
  line-height: var(--lh-14-loose);
  color: var(--text);
  transition: color var(--dur-base) var(--ease-standard);
}
/* 图标盒子没有文字基线：整行顶对齐，再把图标压到第一行文字的中线上
   ((22px − 14px) / 2 = 4px)。 */
.checklist__mark {
  display: grid;
  flex: none;
  margin-top: 4px;
  color: var(--faint);
  transition: color var(--dur-base) var(--ease-standard);
}
.checklist__mark > * {
  grid-area: 1 / 1;
}
/* 正在做的那一步：记号和字都加深，字加粗。不上琥珀——它是进度，不是要人去按的东西。 */
.checklist__item.is-in_progress {
  color: var(--ink);
  font-weight: 600;
}
.checklist__item.is-in_progress .checklist__mark {
  color: var(--ink);
}
/* 自己的清单上，记号是一颗按钮：静止时和别人的清单长得一样，只在指过去时垫一层
   底色，说它点得动。颜色跟着那一步走（继承上面几条），不另起一套。 */
.checklist__toggle {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  margin: -2px;
  padding: 0;
  color: inherit;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  cursor: pointer;
  transition:
    background-color var(--dur-quick) var(--ease-standard),
    transform var(--dur-quick) var(--ease-out);
}
.checklist__toggle:hover {
  background: var(--fill);
}
.checklist__item.is-pending .checklist__mark {
  color: var(--muted);
}
/* 正在推进的那一步：✱ 匀速转、同时一开一合，像 Claude Code 终端里那颗星；字上一道
   光从左扫到右。两样都只在 live 时有，减弱动效时都停，停下来仍是加粗的一行加一颗 ✱。 */
.checklist__spark {
  overflow: visible;
}
.checklist__spark line {
  stroke: currentColor;
  stroke-width: 1.7;
  stroke-linecap: round;
}
.checklist__spark-turn {
  animation: checklist-turn 2.4s linear infinite;
}
.checklist__spark-bloom {
  animation: checklist-bloom 1.2s var(--ease-standard) infinite alternate;
}
@keyframes checklist-turn {
  to {
    transform: rotate(360deg);
  }
}
@keyframes checklist-bloom {
  from {
    transform: scale(0.62);
  }
  to {
    transform: scale(1);
  }
}
/* 那道光是盖在字上的一条底色，走过去时字亮一下：只动 transform，不每帧重画这一行字。 */
.checklist__item.is-live .checklist__subject {
  position: relative;
  overflow: hidden;
}
.checklist__item.is-live .checklist__subject::after {
  position: absolute;
  inset: 0 auto 0 0;
  width: 50%;
  pointer-events: none;
  content: '';
  background: linear-gradient(
    100deg,
    transparent 20%,
    color-mix(in srgb, var(--surface) 70%, transparent) 50%,
    transparent 80%
  );
  animation: checklist-shimmer 2s linear infinite;
}
@keyframes checklist-shimmer {
  from {
    transform: translateX(-100%);
  }
  to {
    transform: translateX(200%);
  }
}
@media (prefers-reduced-motion: reduce) {
  .checklist__spark-turn,
  .checklist__spark-bloom {
    animation: none;
  }
  .checklist__item.is-live .checklist__subject::after {
    content: none;
  }
}
/* 做完的淡下去，不划线：一整列划掉的字比淡下去的字更难扫。 */
.checklist__item.is-completed {
  color: var(--faint);
}
.checklist__result {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-top: 6px;
  font-size: 14px;
  line-height: var(--lh-14-loose);
  color: var(--ink);
}
.checklist__result-mark {
  flex: none;
  margin-top: 3px;
}
.checklist__footer {
  display: flex;
  gap: 6px;
  margin-top: 4px;
  font-size: 12px;
  line-height: var(--lh-12);
  color: var(--faint);
}
</style>
