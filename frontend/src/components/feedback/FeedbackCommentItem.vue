<script setup lang="ts">
import type { FeedbackComment } from '@/cx_types'

import { computed, nextTick, ref, watch } from 'vue'

import { useKeptDraft } from '@/composables/useKeptDraft'

import BaseButton from '@/components/base/BaseButton.vue'
import UserRef from '@/components/common/UserRefLink.vue'
import FeedbackAuthorAvatar from '@/components/feedback/FeedbackAuthorAvatar.vue'
import FoldTransition from '@/components/motion/FoldTransition.vue'
import RollingNumber from '@/components/motion/RollingNumber.vue'
import SwapIcon from '@/components/motion/SwapIcon.vue'
import { t } from '@/i18n'
import { relTime } from '@/lib/relTime'

// 一条评论。顶层评论和楼内回复**共用这一个组件**，因为读法必须一致：谁写的、
// 什么时候、有多少人赞、回的是谁，这四件事在两种位置上答案不同但问法一样。
// 这里分开写一遍的代价在别处已经付过一次了 —— 列表卡片和详情页各写一遍「已上线
// 还能不能支持」，两处一起错。所以差异只走参数：`isReply` 只影响头像尺寸和
// 「回复 X」那一行的有无，判断本身没有第二份。
//
// 三个动作的摆法：
//
// - **点赞是中性色**。激活态是「底色出现 + 图标实心 + 文案从『赞』变『已赞』」
//   三个信号一起变，颜色只是其中之一 —— 只靠底色的话，色觉障碍的读者看不出
//   自己点没点过。琥珀（--accent）留给这一页唯一的主操作「发表评论」，不撒到
//   评论区来（docs/design-system.md §1.6）。
// - **『回复 X』只在数据里有的时候才画**。`reply_to_handle` 是服务端折楼的时候
//   存下来的快照：`parent_id` 永远指向顶层，所以「回的是楼里哪一条」在折过之后
//   只能从这一列读，前端猜不出来。顶层评论恒为 NULL，因为它没有回复对象。
// - **删除要问一句，而且要说清会连带什么**。删顶层评论会连它下面的回复一起删
//   （服务端同事务软删，否则那些回复会变成查不到父亲的孤儿），所以确认那一句
//   必须带上条数 —— 只说「删掉这条评论」而实际删掉一栋楼，是在骗按按钮的人。
//   按钮本身出不出来由服务端的 `can_delete` 说了算，前端不自己判一遍。
//
// **焦点跟着界面走**。这一条里有三处「点一下就地换掉整块界面」：开回复框（输入框
// 出现）、删除前确认（三个按钮换成两个）、确认撤回（换回来）。每一次都有人正拿着
// 键盘站在那个刚被拿掉的元素上，焦点于是掉回 `<body>`，读屏和键盘用户要从页头
// 重新找回来。规则三条：开框时焦点进输入框，确认时进「确认删除」，撤回来时回到
// 「删除」；发完或收起时回到「回复」。这不是锦上添花 —— 掉焦点是键盘用户唯一
// 会真的卡住的那类问题。
const props = defineProps<{
  comment: FeedbackComment
  /** 这一条是不是正在被回复。同一个时刻线程只让一条为真（见 FeedbackCommentsThread）。 */
  replying: boolean
  /** 这一条是楼内回复。只改头像尺寸和缩进那一行的有无。 */
  isReply?: boolean
  /** 删掉这一条会连带删掉几条回复。顶层的用，回复恒为 0。 */
  replyCount: number
}>()

const emit = defineEmits<{
  /** 请线程把回复框开在这一条上（再点一次是收起来）。开在谁身上是线程的决定。 */
  'toggle-reply': [commentId: string]
  /** 发一条回复。**结果用回调带回来**：`emit` 不能 await 也没有返回值，而「发失败了
   *  就把草稿留着」需要知道结果 —— 回调是这个形状里唯一能拿到它的地方。父级在
   *  真的发成功之后才调 `done(true)`。 */
  reply: [commentId: string, body: string, done: (ok: boolean) => void]
  like: [commentId: string]
  remove: [commentId: string]
}>()

/** 正在确认删除。就地换成「确认 / 取消」两个按钮，不开弹窗：一次误触的代价是
 *  一条评论，而弹窗会把这一页的注意力整块拿走。 */
const confirming = ref(false)

/** 写到一半的回复按「回的是哪一条」记着：收起、点到别的评论、刷新，再打开都还在。
 *  发成功了才清（见 `send`）。 */
const draft = useKeptDraft(() => `feedback-reply:${props.comment.id}`)

/** 这一条正在发。挡住连点两下发出一条重复的回复 —— 那是一条真的会多出来的评论。 */
const sending = ref(false)

const replyBox = ref<{ focus?: (options?: { preventScroll?: boolean }) => void } | null>(null)
const replyToggle = ref<HTMLButtonElement | null>(null)
const removeButton = ref<HTMLButtonElement | null>(null)
const confirmButton = ref<HTMLButtonElement | null>(null)

watch(
  () => props.replying,
  async (on, was) => {
    if (!on) {
      if (was) replyToggle.value?.focus()
      return
    }
    await nextTick()
    // 正在展开，别让浏览器为了露出它去滚折叠的那一层。
    replyBox.value?.focus?.({ preventScroll: true })
  }
)

// 确认换上去的时候焦点跟着走，撤回来的时候回到「删除」—— 两个按钮是就地换的，
// 不搬焦点的话，按下去的那一个连同它身上的焦点一起消失了。
watch(confirming, async (on) => {
  await nextTick()
  if (on) confirmButton.value?.focus()
  else removeButton.value?.focus()
})

function send() {
  const body = draft.value.trim()
  if (!body || sending.value) return
  sending.value = true
  emit('reply', props.comment.id, body, (ok) => {
    sending.value = false
    if (ok) draft.value = ''
  })
}

const authorName = computed(() => props.comment.author_name || props.comment.author_handle)

/** 点赞按钮上的字。**文案本身是三个非颜色信号之一**，所以点过和没点过是两个词。
 *  计数单独一格，且只在有人赞过的时候出现 —— 「赞 0」里的 0 会被读成「有人踩过」。 */
const likeLabel = computed(() => (props.comment.liked ? t('feedback.comment.liked') : t('feedback.comment.like')))

const removeQuestion = computed(() =>
  props.replyCount > 0
    ? t('feedback.comment.deleteAskWithReplies', { n: props.replyCount })
    : t('feedback.comment.deleteAsk')
)

/** 回复框的 id，给「回复」按钮的 `aria-controls` 用。 */
const replyFormId = computed(() => `fb-reply-form-${props.comment.id}`)

function confirmRemove() {
  confirming.value = false
  emit('remove', props.comment.id)
}
</script>

<template>
  <div class="fb-ci">
    <div class="fb-ci__head">
      <FeedbackAuthorAvatar
        :handle="comment.author_handle"
        :name="comment.author_name ?? undefined"
        :is-agent="comment.author_is_agent"
        :avatar-id="comment.author_avatar_id"
        :size="isReply ? 20 : 22"
      />
      <span class="fb-ci__author">{{ authorName }}</span>
      <span v-if="comment.author_is_agent" class="chip-neutral">{{ t('feedback.comment.agent') }}</span>
      <span class="t-meta-read t-num">{{ relTime(comment.created_at) }}</span>
    </div>

    <!-- 回的是谁。单独一行而不是塞进正文前面：正文是用户写的多段文字（保留换行），
         把「回复 X」拼进去会让第一段被挤变形，也让人分不清这句是谁写的。 -->
    <div v-if="comment.reply_to_handle" class="fb-ci__re">
      <i18n-t keypath="feedback.comment.replyTo" tag="span" scope="global">
        <template #handle><UserRef :handle="comment.reply_to_handle" :name="comment.reply_to_name" /></template>
      </i18n-t>
    </div>

    <p class="t-body fb-ci__body">{{ comment.body }}</p>

    <!-- One block, so the form folds without the column gap appearing at once. -->
    <div>
      <Transition v-if="confirming" name="m-fade" appear>
        <div class="fb-ci__actions">
          <span class="fb-ci__confirm-q">{{ removeQuestion }}</span>
          <button ref="confirmButton" type="button" class="fb-ci__act fb-ci__act--danger" @click="confirmRemove">
            {{ t('feedback.comment.confirm') }}
          </button>
          <button type="button" class="fb-ci__act" @click="confirming = false">
            {{ t('feedback.comment.cancel') }}
          </button>
        </div>
      </Transition>

      <div v-else class="fb-ci__actions">
        <button
          type="button"
          class="fb-ci__act fb-ci__like"
          :class="{ 'is-on': comment.liked }"
          :aria-pressed="comment.liked"
          :title="comment.liked ? t('feedback.comment.unlikeAria') : t('feedback.comment.likeAria')"
          @click="emit('like', comment.id)"
        >
          <SwapIcon size="14" :icon="comment.liked ? 'mdi-thumb-up' : 'mdi-thumb-up-outline'" />
          {{ likeLabel }}
          <span v-if="comment.likes > 0" class="fb-ci__count"><RollingNumber :value="comment.likes" /></span>
        </button>

        <button
          ref="replyToggle"
          type="button"
          class="fb-ci__act"
          :aria-expanded="replying"
          :aria-controls="replying ? replyFormId : undefined"
          @click="emit('toggle-reply', comment.id)"
        >
          <v-icon size="14">mdi-reply-outline</v-icon>
          {{ replying ? t('feedback.comment.collapse') : t('feedback.comment.reply') }}
        </button>

        <button
          v-if="comment.can_delete"
          ref="removeButton"
          type="button"
          class="fb-ci__act fb-ci__act--danger"
          @click="confirming = true"
        >
          {{ t('feedback.comment.delete') }}
        </button>
      </div>

      <FoldTransition :open="replying">
        <div :id="replyFormId" class="fb-ci__form">
          <v-textarea
            ref="replyBox"
            v-model="draft"
            autocomplete="off"
            :placeholder="t('feedback.comment.replyPlaceholder', { handle: authorName })"
            rows="2"
            density="compact"
            hide-details
          />
          <!-- 楼内回复用中性色，不用琥珀：这一页唯一的主操作是底部的「发表评论」，
               琥珀一次只能出现在一个地方（docs/design-system.md §1.6）。 -->
          <div class="fb-ci__form-actions">
            <BaseButton kind="ghost" size="sm" @click="emit('toggle-reply', comment.id)">
              {{ t('feedback.comment.cancel') }}
            </BaseButton>
            <BaseButton kind="secondary" size="sm" :disabled="!draft.trim()" :loading="sending" @click="send">
              {{ t('feedback.comment.reply') }}
            </BaseButton>
          </div>
        </div>
      </FoldTransition>
    </div>
  </div>
</template>

<style scoped>
.fb-ci {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.fb-ci__head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.fb-ci__author {
  font-size: 13px;
  font-weight: 600;
  line-height: var(--lh-13);
  color: var(--ink);
  /* 一个 60 个字符、中间不带空格的 handle 在 flex 行里不会断行，于是把整行撑到
     横向溢出、把上面那个时间戳推出屏幕。`min-width: 0` 放开 flex 项的最小尺寸，
     `overflow-wrap` 才真的能在这两个字上断开。 */
  min-width: 0;
  overflow-wrap: anywhere;
}
.fb-ci__re {
  font-size: 12px;
  line-height: var(--lh-12);
  color: var(--muted);
}
.fb-ci__re {
  /* 一个 60 个字符、中间不带空格的 handle 不会自己断行，于是把这一行撑出屏幕。 */
  min-width: 0;
  overflow-wrap: anywhere;
}
.fb-ci__body {
  margin: 0;
  white-space: pre-wrap;
  /* 正文里的长串（一条堆栈、一个 URL、一串没空格的 id）不会自己断行，`pre-wrap`
     只在换行符处断。结果是这一条评论横向溢出去，把整页撑宽 —— 手机上表现为
     整页可以左右拖动。 */
  overflow-wrap: anywhere;
}
/* 动作行。三个都是文字按钮不是链接：点赞就地变、回复就地展开输入框、删除就地
   换成确认，谁都不跳转。 */
.fb-ci__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 4px;
}
.fb-ci__act {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 8px;
  border-radius: var(--radius-sm);
  font-size: 12px;
  line-height: var(--lh-12);
  color: var(--muted);
  cursor: pointer;
  transition:
    background-color var(--dur-quick) var(--ease-standard),
    color var(--dur-quick) var(--ease-standard);
}
.fb-ci__act:hover {
  background: var(--fill-2);
  color: var(--ink);
}
/* 激活态：底色出现（中性 tonal，不是琥珀）+ 图标实心 + 文案变「已赞」。 */
.fb-ci__like.is-on {
  background: var(--line-2);
  color: var(--ink);
}
.fb-ci__like.is-on:hover {
  background: var(--line-2);
}
.fb-ci__count {
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
}
/* 删除的墨色用 --danger-ink（文字那一档），不是 --danger —— 后者是画记号的
   颜色（点、边框、图标），拿它写字在浅色下读不清（docs/design-system.md §1）。 */
.fb-ci__act--danger {
  color: var(--danger-ink);
}
.fb-ci__act--danger:hover {
  background: var(--danger-wash);
  color: var(--danger-ink);
}
/* 确认那一句是**要读的话**，不是元信息：13px 是正文的可读下限（`--muted` 那两档
   是 12px 的元信息用的）。 */
.fb-ci__confirm-q {
  font-size: 13px;
  line-height: var(--lh-13);
  color: var(--text);
}
.fb-ci__form {
  margin-top: 8px;
}
.fb-ci__form-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 8px;
}
</style>
