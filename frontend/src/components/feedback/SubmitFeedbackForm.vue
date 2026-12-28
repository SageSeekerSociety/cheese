<script setup lang="ts">
import type { FeedbackKind } from '@/cx_types'

import { computed, onMounted, watch } from 'vue'

import { useFeedbackAttachments } from '@/composables/useFeedbackAttachments'
import { useHeldValue } from '@/composables/useHeldValue'

import FeedbackAttachmentField from './FeedbackAttachmentField.vue'
import { kindLabel } from './feedbackLabels'
import { useFeedbackSubmitCopy } from './useFeedbackSubmitCopy'
import { useFeedbackTags } from './useFeedbackTags'

import BaseButton from '@/components/base/BaseButton.vue'
import BaseField from '@/components/base/BaseField.vue'
import FoldTransition from '@/components/motion/FoldTransition.vue'
import SlidingMark from '@/components/motion/SlidingMark.vue'
import { t } from '@/i18n'
import { agentNames } from '@/lib/agentNames'
import { toast } from '@/lib/toast'
import { EXPECTATION_KINDS, REPRO_KINDS, useFeedbackStore } from '@/stores/feedback'
import { useWorkspaceStore } from '@/stores/workspace'

// 标题上限。以前只写在输入框的 maxlength 上，粘一段长标题进来会被悄悄截掉；现在同一个
// 数字同时喂给 maxlength 和计数器。
const TITLE_MAX = 300

// 提交反馈的**那一份表单**。它有两个壳，字段只有这一份：
//
//   * 页面壳 `views/feedback/FeedbackSubmitPage.vue`（`/feedback/new`）—— 反馈中心
//     和「我的反馈」两个入口走它。一行字要填半天的时候，页面比浮层少一层「我在哪」
//     的疑问，刷新之后人也还停在表单上（路由就是状态，而抽屉/弹窗刷新后会关掉，草稿
//     虽在盘上、界面却没了）。
//   * 对话框壳 `SubmitFeedbackDialog.vue` —— 会话里那张 agent 提案卡走它。**只有它
//     不跳页**：从对话里跳走会把「我刚看到的那张卡」留在身后，而卡片提交完要就地翻
//     成一张凭证（`AgentFeedbackCard` 的 `submitted` 是组件内的 ref，跳页必丢）。
//
// 两个壳各写一遍的话，「可见范围」这种后来才加的字段必然只会加进其中一份。
//
// ## 必填只有两栏，这是算过的
//
// **标题 + 说明**。以前的表单只要求标题，于是一条「登录坏了」不带任何正文也能提交
// —— 那既是「大部分都是选填」的观感来源，也是「提交上来的信息不够」的来源。说明是
// 人人都答得出的那一栏（谁撞上谁说得清发生了什么），把它设成必填不会把谁挡在门外。
//
// **「怎么重现」保持选填**，这是上一版就定下的取舍，这一版不改：说不清复现步骤但
// 确实撞上了的人，恰好是最该被看见的那一条。把它设成必填，挡掉的正是最该进来的。
//
// 门槛也从「只在标题上」搬到了 store 里（`submit()` 同样查两栏）：按钮 disabled 不是
// 替代品 —— 提交这个动作还有别的调用点。
//
// ## 控件不走 Vuetify 的输入框
//
// 这一页是**平台自己的表单**，不是嵌进平台的一个 Vuetify 表单：outlined 的
// `v-text-field` 会把 label 骑在边框上、把 helper 挤到边框底下，和反馈中心列表、
// 详情页那一套「标签在上、输入框在下、提示在再下面」的读法对不上。所以输入框、类型、
// 标签、可见范围都改成令牌画的：`--line` 一圈、`--radius-md` 收角、`--focus-ring`
// 做焦点环（和 `AdminQueuePage` 的搜索框同一套）。**行为一点没动**：值还绑在
// `store.draft` 上、改一下就 `touchDraft()` 落盘、门槛还在 store 里算。
//
// ## 类型的名字不走词表
//
// 三档类型的**名字**（Bug / 建议 / 其他）来自 `feedbackLabels.kindLabel()`（i18n 的
// `feedback.kind.*`，卡片、详情页、管理台读的也是它）。这一份新界面再从词表里写一遍
// 同样的三个词，就是同一个事实的第二份拷贝，而那种漂开的表现是「列表里叫建议、表单里
// 叫功能请求」。新加的**句子**（每类一句后果说明、必填/选填的分界说明）才进词表。
//
// 跟着类型走的那一份说法（类型有哪几档、每一档下面那几句话）在
// `useFeedbackSubmitCopy`，标签那一栏的芯片输入在 `useFeedbackTags`；这一份只剩表单
// 自己的骨架：哪些字段是必填的、按类型问哪两栏、提交和取消。
const props = defineProps<{ shell: 'page' | 'dialog' }>()
const emit = defineEmits<{ (e: 'submitted', id: string): void; (e: 'cancel'): void }>()

const store = useFeedbackStore()
const heldError = useHeldValue(() => store.error)
const { kinds, titlePlaceholder, bodyLabel, bodyPlaceholder, kindHint } = useFeedbackSubmitCopy()
const { tagDraft, tagFocused, tagSuggestions, addTag, removeTag, onTagKeydown } = useFeedbackTags()
const attachments = useFeedbackAttachments()

/** 从提案卡打开的那条：作者是提案的 agent、提交者是我，所以两个入口的说法不一样。 */
const fromProposal = computed(() => !!store.draft.proposal)

/** agent 带过来的现场。单独取一份是为了模板里能 `v-if` 之后再读它的三段 —— 在
 *  `store.draft.fromAgent` 那条链上做窄化，模板里读到的类型仍可能是 undefined。 */
const origin = computed(() => store.draft.fromAgent)

/** 提这张卡的那位队友叫什么：它的 handle 在项目名册上的名字，名册里没有才写项目默认那位。 */
const workspace = useWorkspaceStore()
const originAgent = computed(() => {
  const handle = origin.value?.agentHandle
  return (handle && agentNames([], workspace.members).get(handle)) || workspace.agentName
})

/** 手上这份是刚从盘上捞回来的。说出来，而不是静默发生 —— 打开表单看到一段不是自己
 *  刚打的字，不解释一句就像串了别人的内容。 */
const restoredNotice = computed(() => store.draftRestored)

// 按类型出现的两栏。**表单项和请求体问的是同一个问题**（`toCreateBody` 用的就是这两
// 个常量），所以这里也读它们，不在这份文件里再写一遍 `kind === 'bug'`：两处各写一遍
// 的话，改口径时表单和请求体会漂开，而漂开的方向恰好是最难看出来的那一种 —— 屏幕上
// 问了、提交上去却没有。
const askRepro = computed(() => REPRO_KINDS.includes(store.draft.kind))
const askExpectation = computed(() => EXPECTATION_KINDS.includes(store.draft.kind))

/** 提交按钮能不能按。查的是**同一个门槛**，见文件头。
 *
 *  `!attachments.uploading.value` 也是其中一条：还在传的时候按下去，那条请求带的是
 *  一个**没有这几份附件**的条 —— 屏幕上明明列着它们，发出去却没有，而人不会回头
 *  再看一遍。宁可让人多等一秒（进度条就在那一行上），也不静默丢东西。 */
const canSubmit = computed(
  () => !!store.draft.title.trim() && !!store.draft.body.trim() && !store.submitting && !attachments.uploading.value
)

// 附件的两个上限跟着服务端报的数走（`GET /feedback/meta` 的 `max_attachments` /
// `max_attachment_bytes`）：一份文件多大算大是服务端执行的规则，客户端先拦一道只是
// 为了让用户在选中的那一刻就知道，而不是传完才被拒。meta 没到或拿不到时用默认值
// （见 composable 里那两条常量）。
watch(
  () => store.meta,
  (meta) => {
    if (!meta) return
    attachments.setLimits(meta.max_attachments ?? 0, meta.max_attachment_bytes ?? 0)
  },
  { immediate: true }
)

/** 表单里任何地方按 Ctrl+V：剪贴板里的图片和文件都进附件栏，正文粘贴照旧。
 *
 *  挂在 `form` 上而不是那一栏上：人刚截完图时焦点可能在标题框里，点回附件那一栏才
 *  能粘贴，就把这个功能最顺手的部分拿掉了。 */
function onPaste(event: ClipboardEvent) {
  const files = attachments.fromClipboard(event)
  if (files.length) void attachments.add(files)
}

/** 类型那一排按钮就地改草稿。分成一个函数是因为它同时要落盘 —— 不落盘的话，选完类型
 *  刷新回来又变回 Bug，而这一页的其余部分（正文那一栏的问法）是跟着类型变的。 */
function setKind(kind: FeedbackKind) {
  store.draft.kind = kind
  store.touchDraft()
}

/** 「丢弃草稿」——盘上两份槽位一起抹掉，见 store 里那个同名 action。当场丢，给「撤销」。 */
function discardDraft() {
  const undo = store.discardDraft()
  toast(t('feedback.submit.draft.discarded'), { action: { label: t('feedback.undo.action'), onClick: undo } })
}

async function submit() {
  const id = await store.submit()
  // 失败时**什么都不关**：`store.error` 是服务端的原话，它就在上面那块提示里，
  // 而人写的那几百字还在表单上 —— 按一下就能重试。
  if (id) emit('submitted', id)
}

onMounted(() => {
  // 从别处回到这一页（返回来改一下、或者刷新）不该把手上的草稿清掉：`openSubmit`
  // 的分支判断就是这件事（手上这份有内容就接着写，空着才去盘上捞）。页面壳不传
  // preset，所以这里不会发生「整份替换」。
  if (props.shell === 'page') store.openSubmit()
})
</script>

<template>
  <form class="sb-form" :class="`sb-form--${shell}`" @submit.prevent="submit" @paste="onPaste">
    <!-- 从 agent 提案卡进来的那条：先把「这条从哪来」说完，再说字段。以前那三样
         （说明、勾选框、隐私提示）散在表单中段，读起来像三件互不相干的事。 -->
    <section v-if="origin" class="sb-origin">
      <div class="sb-origin__head">
        <v-icon size="16" aria-hidden="true">mdi-robot-outline</v-icon>
        <span class="t-title">{{ t('feedback.submit.agent.title', { agent: originAgent }) }}</span>
      </div>
      <p class="sb-origin__note t-body">{{ t('feedback.submit.agent.note', { agent: originAgent }) }}</p>
      <dl class="sb-origin__facts">
        <template v-if="origin.whatHappened">
          <dt>{{ t('feedback.submit.agent.whatHappened') }}</dt>
          <dd>{{ origin.whatHappened }}</dd>
        </template>
        <template v-if="origin.repro">
          <dt>{{ t('feedback.submit.agent.repro') }}</dt>
          <dd>{{ origin.repro }}</dd>
        </template>
        <template v-if="origin.evidence">
          <dt>{{ t('feedback.submit.agent.evidence') }}</dt>
          <dd>{{ origin.evidence }}</dd>
        </template>
        <template v-if="origin.sessionId || origin.environment">
          <dt>{{ t('feedback.submit.agent.session') }}</dt>
          <dd>{{ [origin.sessionId, origin.environment].filter(Boolean).join(' · ') }}</dd>
        </template>
      </dl>
      <label class="sb-check">
        <input v-model="store.draft.attachContext" type="checkbox" class="sb-check__box" @change="store.touchDraft()" />
        <span>{{ t('feedback.submit.agent.attach') }}</span>
      </label>
      <FoldTransition :open="store.draft.attachContext">
        <p class="sb-note sb-note--warn">
          {{ t('feedback.submit.agent.attachHint') }}
        </p>
      </FoldTransition>
    </section>

    <!-- 恢复提示：草稿被捞回来这件事**说出来**，而不是静默发生 —— 否则打开表单看到
         一段不是自己刚打的字，会以为串了别人的内容。 -->
    <FoldTransition :open="restoredNotice">
      <div class="sb-restored">
        <v-icon size="16" aria-hidden="true">mdi-history</v-icon>
        <span class="t-meta-read t-num">{{ t('feedback.submit.draft.restored') }}</span>
        <BaseButton kind="ghost" size="sm" @click="discardDraft">
          {{ t('feedback.submit.draft.discard') }}
        </BaseButton>
      </div>
    </FoldTransition>

    <!-- 类型放最前面：它决定后面问哪几栏。它自己不挡提交（有默认值），所以不进必填那
         一档，但必须排在它门控的字段前面。分段控件（而不是 `v-btn-toggle`）：32px 的
         一条 `--fill` 底槽 + 选中那颗抬到 `--surface`，和 `AdminQueuePage` 的「栏位」
         是同一个控件，两个地方不该长得不一样。 -->
    <div class="sb-field">
      <div id="sb-kind-label" class="sb-label">{{ t('feedback.submit.kind.label') }}</div>
      <div class="sb-seg" role="radiogroup" aria-labelledby="sb-kind-label">
        <SlidingMark kind="pill" class="sb-seg__mark" />
        <button
          v-for="kind in kinds"
          :key="kind"
          type="button"
          class="sb-seg__item"
          :class="{ 'sb-seg__item--on': store.draft.kind === kind }"
          role="radio"
          :aria-checked="store.draft.kind === kind"
          @click="setKind(kind)"
        >
          {{ kindLabel(kind) }}
        </button>
      </div>
      <p class="sb-hint t-meta-read">{{ kindHint }}</p>
    </div>

    <!-- 必填/选填的分界。这一行是整张表单的骨架：以前每一栏平铺在同一屏、只有标题
         算门槛，于是它同时读起来像「什么都没要求」和「一堆都要填」。 -->
    <p class="sb-legend t-meta-read">{{ t('feedback.submit.requiredLegend') }}</p>

    <div class="sb-field">
      <!-- Each label's id is its field's id + "-label": Vuetify's text fields name their <input> with aria-labelledby="<id>-label", and with the label out here that id has to be this one. -->
      <label id="sb-title-label" class="sb-label" for="sb-title">
        {{ t('feedback.submit.field.title.label') }}
        <span class="sb-req" aria-hidden="true">*</span>
      </label>
      <BaseField id="sb-title" :counter="{ current: store.draft.title.length, max: TITLE_MAX }">
        <template #default="{ id, describedby, invalid }">
          <input
            :id="id"
            v-model="store.draft.title"
            class="sb-input"
            type="text"
            autocomplete="off"
            spellcheck="false"
            :maxlength="TITLE_MAX"
            aria-required="true"
            :aria-describedby="describedby"
            :aria-invalid="invalid"
            :placeholder="titlePlaceholder"
            @input="store.touchDraft()"
          />
        </template>
      </BaseField>
    </div>

    <div class="sb-field">
      <label class="sb-label" for="sb-body">
        {{ bodyLabel }}
        <span class="sb-req" aria-hidden="true">*</span>
      </label>
      <textarea
        id="sb-body"
        v-model="store.draft.body"
        class="sb-textarea"
        rows="6"
        autocomplete="off"
        aria-required="true"
        :placeholder="bodyPlaceholder"
        @input="store.touchDraft()"
      />
    </div>

    <hr class="sb-divider" />
    <p class="sb-optional t-meta-read">{{ t('feedback.submit.optionalDivider') }}</p>

    <!-- 按类型出现的两栏。它们不是「选填的额外信息」，而是把正文里常常混成一段的两件
         事分开：**你原本期待什么**（哪里不对）和**怎么重现**（别人能不能看到同一件
         事）。问错对象的代价最大的是复现 —— 建议类问「怎么重现」是在问一个不存在的东西。
         换类型时已经填过的值**不清掉**（`toCreateBody` 按类型决定带不带），所以选错了
         改回来，刚才写的还在。 -->
    <FoldTransition :open="askExpectation">
      <div class="sb-field">
        <label class="sb-label" for="sb-expectation">
          {{ t('feedback.submit.field.expectation.label') }}
        </label>
        <textarea
          id="sb-expectation"
          v-model="store.draft.expectation"
          class="sb-textarea"
          rows="3"
          autocomplete="off"
          :placeholder="t('feedback.submit.field.expectation.placeholder')"
          @input="store.touchDraft()"
        />
      </div>
    </FoldTransition>

    <FoldTransition :open="askRepro">
      <div class="sb-field">
        <label class="sb-label" for="sb-repro">{{ t('feedback.submit.field.repro.label') }}</label>
        <textarea
          id="sb-repro"
          v-model="store.draft.repro"
          class="sb-textarea"
          rows="3"
          autocomplete="off"
          :placeholder="t('feedback.submit.field.repro.placeholder')"
          @input="store.touchDraft()"
        />
      </div>
    </FoldTransition>

    <!-- 标签。后端一直收（`FeedbackCreate.tags`），卡片也一直在渲染 `item.tags`，
         只是表单以前没做。芯片是**手画的**：`v-combobox` 的芯片和下拉用的是 Vuetify
         自己的尺寸和颜色，和这一页别处不一样；这里的输入框和上面的输入框同高同框，
         候选就排在框底下（点一下加一个，不弹层）。上限跟着后端（20 条），先在这里
         截住：写完几百字正文才被服务端 422 退回来，是最贵的那种失败。 -->
    <div class="sb-field">
      <label class="sb-label" for="sb-tag-input">{{ t('feedback.submit.field.tags.label') }}</label>
      <div class="sb-tags" :class="{ 'sb-tags--focus': tagFocused }">
        <span v-for="tag in store.draft.tags" :key="tag" class="sb-tag">
          {{ tag }}
          <button
            type="button"
            class="sb-tag__x"
            :aria-label="t('feedback.submit.field.tags.remove', { tag })"
            @click="removeTag(tag)"
          >
            <v-icon size="12" aria-hidden="true">mdi-close</v-icon>
          </button>
        </span>
        <input
          id="sb-tag-input"
          v-model="tagDraft"
          class="sb-tags__input"
          type="text"
          autocomplete="off"
          spellcheck="false"
          :placeholder="t('feedback.submit.field.tags.placeholder')"
          @focus="tagFocused = true"
          @blur="tagFocused = false"
          @keydown="onTagKeydown"
        />
      </div>
      <div v-if="tagSuggestions.length" class="sb-suggest">
        <span class="sb-suggest__label t-meta-read">{{ t('feedback.submit.field.tags.suggestions') }}</span>
        <button v-for="tag in tagSuggestions" :key="tag" type="button" class="sb-suggest__item" @click="addTag(tag)">
          {{ tag }}
        </button>
      </div>
      <p class="sb-hint t-meta-read">{{ t('feedback.submit.field.tags.helper') }}</p>
    </div>

    <!-- 附件。摆在可见范围**之前**：它和正文、复现步骤是同一类东西（这条反馈说的是
         什么、证据是什么），而可见范围是「提完之后谁能看见」那一个决定 —— 表单最后
         两栏问的是发布，不是内容。
         这一栏也是**粘贴的来源**：`@paste` 听的是整个表单，理由见 `onPaste`。 -->
    <div class="sb-field">
      <FeedbackAttachmentField
        :rows="attachments.rows.value"
        :max-bytes="attachments.maxBytes.value"
        :max-files="attachments.maxFiles.value"
        @add="(files) => void attachments.add(files)"
        @remove="attachments.remove"
        @retry="(key) => void attachments.retry(key)"
      />
    </div>

    <!-- 可见范围是一次**决定**，不是一栏「选填」：它有默认值（公开），而且提完之后
         谁也改不了。所以它摆在页脚上方，不进上面那段选填区。两张整块的选项卡而不是
         两个 radio 点：两边的后果不一样长，读的人要在**选之前**读完，所以每一档自己
         占一块、选中那一块抬起来（--surface + 一圈 --line-2），和列表里选中的行同一套。 -->
    <div class="sb-field">
      <div class="sb-label">{{ t('feedback.submit.visibility.label') }}</div>
      <div class="sb-opts">
        <label class="sb-opt" :class="{ 'sb-opt--on': store.draft.visibility === 'public' }">
          <input
            v-model="store.draft.visibility"
            class="sb-opt__radio"
            type="radio"
            name="sb-visibility"
            value="public"
            @change="store.touchDraft()"
          />
          <span class="sb-opt__body">
            <span class="sb-opt__title">{{ t('feedback.submit.visibility.public.title') }}</span>
            <span class="sb-opt__hint">{{ t('feedback.submit.visibility.public.hint') }}</span>
          </span>
        </label>
        <label class="sb-opt" :class="{ 'sb-opt--on': store.draft.visibility === 'private' }">
          <input
            v-model="store.draft.visibility"
            class="sb-opt__radio"
            type="radio"
            name="sb-visibility"
            value="private"
            @change="store.touchDraft()"
          />
          <span class="sb-opt__body">
            <span class="sb-opt__title">{{ t('feedback.submit.visibility.private.title') }}</span>
            <!-- 两种写法，分的是这一条有没有房间来源。`draft.proposal` 有值才走 accept
                 那条路，服务端才解得出 `topic_id`；从反馈中心自己提的一条没有房间，
                 房间那一档对它永远关着。读这句话的人正在决定要不要把敏感内容写进去，
                 说宽了他会白删掉细节。 -->
            <span class="sb-opt__hint">
              {{
                fromProposal
                  ? t('feedback.submit.visibility.private.hintWithRoom')
                  : t('feedback.submit.visibility.private.hintNoRoom')
              }}
            </span>
          </span>
        </label>
      </div>
      <p class="sb-hint t-meta-read">{{ t('feedback.submit.visibility.once') }}</p>
    </div>

    <!-- 服务端的原话（412 的「已经办完了」之类也走这里）：把服务端说过的话照抄一遍，
         比在客户端另编一句「操作失败」有用得多。 -->
    <FoldTransition :open="!!store.error">
      <p class="sb-note sb-note--error">{{ heldError }}</p>
    </FoldTransition>

    <div class="sb-actions">
      <BaseButton kind="ghost" :disabled="store.submitting" @click="emit('cancel')">
        {{ t('feedback.submit.cancel') }}
      </BaseButton>
      <v-spacer />
      <BaseButton kind="primary" type="submit" :loading="store.submitting" :disabled="!canSubmit">
        {{ fromProposal ? t('feedback.submit.send') : t('feedback.submit.submit') }}
      </BaseButton>
    </div>
  </form>
</template>

<style scoped src="./submit-feedback-form.css"></style>
