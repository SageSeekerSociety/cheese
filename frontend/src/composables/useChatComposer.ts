// The composer half of the room panel: what has been typed, for which topic,
// and where it goes.
//
// Everything the input box holds belongs to the topic it was composed in — the
// text, the message being replied to, the attachments picked for it (uploading,
// failed or done, `lib/attachments.ts`), and the sends that have not landed yet
// (`useOutbox`, which goes on sending whichever topic is on screen). This module
// brings them together, plus the two other things that read it: the built-in RoomComposer
// and the 起手区块 (starter prompts), which retire once 芝士 has spoken here.
//
// The fetch/socket half is `useChatPanel`; it hands over the few refs the
// composer must read (the window it is typed into) or write (the error banner,
// the awaiting-reply flag), and the `send` callback
// that actually posts. Nothing here touches the room socket.
import type { ComputedRef, Ref } from 'vue'
import type { Addressing } from '../api/messages'
import type { Block, ChatAttachment, Topic } from '../cx_types'
import type { ComposerMemory, Outgoing, ReturnedSend } from '../lib/composerDrafts'
import type { NoticeRow } from '../lib/platformNotice'
import type { QuotedContext } from '../lib/quotedContext'

import { computed, inject, ref, watch } from 'vue'
import { useEventListener } from '@vueuse/core'

import { editMessage, hearVoice as hearVoiceIn, summonAgent } from '../api'
import { sendingIn } from '../components/room/composables/useOutbox'
import { attachmentsOf, restoreAttachments, uploaded, usePendingAttachments } from '../lib/attachments'
import { isAgentBlock, isAgentHandle } from '../lib/authorship'
import { replySnippet } from '../lib/blockDisplay'
import {
  editDraftKey,
  loadComposerDraft,
  loadComposerMemory,
  reclaimUnsent,
  saveComposerDraft,
  saveComposerMemory,
  withoutReturned,
} from '../lib/composerDrafts'
import { frozenQuote } from '../lib/quotedContext'
import { useShareViewing, VIEWING_CONTEXT } from '../lib/viewingContext'

import { t } from '@/i18n'
import { writeDraft } from '@/lib/keptDrafts'

/** The handle→name / id→title maps the row renderer fills in (see useChatPanel). */
export interface RowRefs {
  mentionNames: Record<string, string>
  topicTitles: Record<string, string>
}

export interface ChatComposerDeps {
  topic: () => Topic | null
  /** The panel reads the room's own conversation, not a task or 支线 in it. A
   *  task's panel is handed the room as `topic` too. */
  ownLine: () => boolean
  alwaysSummon: () => boolean
  showComposer: () => boolean
  /** The rows the timeline is showing — the retry button only ever sits on the last one. */
  rows: ComputedRef<NoticeRow[]>
  blocks: ComputedRef<Block[]>
  hasMore: Ref<boolean>
  loadingHistory: Ref<boolean>
  awaitingReply: Ref<boolean>
  outbox: Ref<Outgoing[]>
  errorMsg: Ref<string | null>
  agentSeat: () => { handle: string; label: string } | undefined
  refs: RowRefs
  timeline: { find(id: string): Block | undefined; replace(block: Block): void }
  /** Client ids whose row is on its way out after an edit (see useChatPanel). */
  editing: Set<string>
  isMine: (m: Block) => boolean
  displayName: (m: Block) => string
  send: (
    content: string,
    summon: boolean,
    atts?: ChatAttachment[],
    quote?: QuotedContext,
    expectsAgent?: boolean
  ) => boolean
  dropSend: (clientId: string) => void
}

export function useChatComposer(deps: ChatComposerDeps) {
  const {
    topic,
    ownLine,
    alwaysSummon,
    showComposer,
    rows,
    blocks,
    hasMore,
    loadingHistory,
    awaitingReply,
    outbox,
    errorMsg,
    agentSeat,
    refs,
    timeline,
    editing,
    isMine,
    displayName,
    send,
    dropSend,
  } = deps

  const replyTarget = ref<Block | null>(null)
  function setReply(m: Block) {
    replyTarget.value = m
  }
  function clearReply() {
    replyTarget.value = null
  }

  // ---- 改自己发过的消息：正文原地换成输入框，保存之后房间里每个人看到新的正文。 ----
  // 只有自己说的话：别人的、芝士的都不在此列。
  const editingId = ref<string | null>(null)
  const editSaving = ref(false)
  function canEdit(m: Block): boolean {
    return isMine(m) && m.kind === 'message'
  }
  function startEdit(m: Block) {
    editingId.value = m.id
  }
  async function saveEdit(m: Block, text: string) {
    const content = text.trim()
    if (editSaving.value || !content) return
    if (content === m.content.trim()) {
      writeDraft(editDraftKey(m.id), '')
      editingId.value = null
      return
    }
    editSaving.value = true
    try {
      const updated = await editMessage(m.id, content)
      timeline.replace(updated)
      writeDraft(editDraftKey(m.id), '')
      if (editingId.value === m.id) editingId.value = null
    } catch (e) {
      errorMsg.value = e instanceof Error ? e.message : t('work.room.message.saveFailed')
    } finally {
      editSaving.value = false
    }
  }
  // 输入框里那枚回复标签上写的：回复的是谁、那条说了什么。
  const replyLabel = computed(() =>
    replyTarget.value
      ? t('work.room.composer.replyTo', {
          name: displayName(replyTarget.value),
          text: replySnippet(replyTarget.value, refs),
        })
      : null
  )

  // 发送失败之后的「编辑」：这一条从发件箱里拿掉，原文、回复对象和附件放回输入框，
  // 改完再发就是一条新的。输入框里已经有字的话，原文放在前面，一个字都不覆盖。
  function editSend(item: Outgoing) {
    if (
      draftQuote.value &&
      item.quotedContext &&
      item.quotedContext.kind !== 'viewing' &&
      JSON.stringify(draftQuote.value) !== JSON.stringify(item.quotedContext)
    ) {
      errorMsg.value = t('slides.draftQuoteConflict')
      return
    }
    // 自动带上的「在看」不放回成手动引用：放回去它就跟着这条草稿走，不再随右栏变。
    if (item.quotedContext && item.quotedContext.kind !== 'viewing') draftQuote.value = frozenQuote(item.quotedContext)
    editing.add(item.clientId)
    dropSend(item.clientId)
    draft.value = draft.value.trim() ? `${item.content}\n${draft.value}` : item.content
    const parent = item.replyTo ? timeline.find(item.replyTo) ?? item.reply : undefined
    if (parent) replyTarget.value = parent
    if (item.atts?.length) putAtts([...item.atts, ...pendingAtts.value])
    composerRef.value?.focus()
  }

  // ---- Self-contained composer (only when showComposer) ----
  const draft = ref('')
  const draftQuote = ref<QuotedContext>()
  function clearDraftQuote() {
    draftQuote.value = undefined
  }
  const composerRef = ref<{
    $el?: HTMLElement
    focus: () => void
    /** 「交给芝士」（仅你可见那一句的按钮）：正文前面 @ 上这一句写着名字的那位。 */
    addAgentMention?: (handle?: string) => void
    /** 送到时已经不交给队友了：就地问交给谁（见 RoomComposer）。 */
    askRecipient?: (now: Addressing | null) => void
  } | null>(null)

  const starterPrompts = computed(() =>
    (['tidy', 'research', 'build', 'plan'] as const).map((key) => ({
      label: t(`work.room.chat.starter.${key}`),
      hint: t(`work.room.chat.starter.${key}Hint`),
      text: t(`work.room.chat.starter.${key}Text`),
    }))
  )
  // 起手区块什么时候退休：有人跟芝士说上话之后——芝士在主线上开过口，或者某条消息
  // 下面的支线里芝士接过一轮（回了、正在回、或者这一轮出了错）。
  //
  // 退休判据**不是「房间里有东西」**。平台自己发的公告、赛题报名写进去的简报、
  // 用户对着同事说的那几句，都能把房间填满，但一件都不能替代「跟芝士说上话」这
  // 件事本身；照旧判据，新用户只要先说了句没 @ 的话，这个入口就没了，而他要找的
  // 恰恰是「我该跟它说什么」。出了错的那一轮也算：人已经知道该跟它说什么了，这时
  // 再把四张卡摆回他自己那条消息上面，只会挡住失败原因和「重试」。
  //
  // 只看 message / attachment：芝士也可能留下 event 行（「芝士处理中」那类），
  // 那是它干活的过程，不是它对这个人开过口。
  const startersRetired = computed(() =>
    blocks.value.some(
      (b) =>
        (isAgentBlock(b) && (b.kind === 'message' || b.kind === 'attachment')) ||
        (!!b.thread && (!!b.thread.failed || !!b.thread.replying?.length || b.thread.participants.some(isAgentHandle)))
    )
  )

  const showStarters = computed(
    () =>
      ownLine() &&
      topic()?.kind === 'root' &&
      topic()?.status !== 'archived' &&
      showComposer() &&
      !loadingHistory.value &&
      !errorMsg.value &&
      !hasMore.value &&
      !startersRetired.value &&
      // 正在回话也先收起来：这一轮已经开了，芝士的答复落地之后由 `startersRetired`
      // 接手。两者中间不留一条缝——不然刚 @ 完、还没等到回话的那几秒里，起手区块
      // 会闪一下。
      !awaitingReply.value &&
      !draft.value.trim() &&
      !outbox.value.length
  )

  function startDraft(text: string) {
    if (draft.value.trim()) return
    // 起手草稿里那个 @ 和按钮写进去的是同一个名字（见 `agentSeat`）：写错了的话，
    // 人点完一张起手卡发出去，屋里会动的那位不动，而草稿上明明 @ 着「芝士」。
    const agent = agentSeat()
    const summon = agent ? `<@${agent.handle}> ` : `@${t('work.room.defaultAgentName')} `
    draft.value = `${alwaysSummon() ? '' : summon}${text}`
    composerRef.value?.focus()
  }

  const {
    pending: pendingAtts,
    uploading: attsUploading,
    addFiles,
    addLibraryFile,
    onPaste: onComposerPaste,
    onDrop: onComposerDrop,
    removeAt: removePendingAtt,
    retry: retryPendingAtt,
    put: putAtts,
  } = usePendingAttachments(
    () => topic()?.id,
    (msg) => {
      errorMsg.value = msg
    }
  )

  // 失败提示上的「重试」。只给最新的那一条：更早的失败已经被后面发生的事盖过去了，
  // 在它上面重试说不清是在重试什么。房间在跑、归档了，重试都没有意义。
  function canRetryAt(i: number): boolean {
    if (i !== rows.value.length - 1) return false
    if (!showComposer() || topic()?.status === 'archived') return false
    return !awaitingReply.value && !outbox.value.length
  }
  // 重试走的是「交给它」同一个入口：失败的那一轮没有把消息标成已读，所以它们还在
  // 等人处理，平台重新开一轮去接。什么都没有可接的时候要说出来，不能按了没反应。
  // 请求还没回来时再按一次就是再开一轮，所以按着的时候按钮是忙的。
  const retryBusy = ref(false)
  async function retryNow() {
    const id = topic()?.id
    if (!id || retryBusy.value) return
    retryBusy.value = true
    try {
      const res = await summonAgent(id)
      if (res.started) awaitingReply.value = true
      else if (res.reason === 'working') errorMsg.value = t('work.room.retry.working')
      else if (res.reason === 'nothing_pending') errorMsg.value = t('work.room.retry.nothingPending')
      // 说不清为什么没开起来的那一种也要说一句：按了没反应是最糟的结果。
      else errorMsg.value = t('work.room.retry.failed')
    } catch (e) {
      errorMsg.value = e instanceof Error ? e.message : t('work.room.retry.failed')
    } finally {
      retryBusy.value = false
    }
  }

  // 输入区只知道正文和「这条叫不叫它」。待发附件在这一层，因为它要跟着话题走。
  //
  // 右侧开着的那一份（「芝士会看到你在看什么」，lib/viewingContext.ts）：读者没关掉那一
  // 行、这条也没指别的一处时随消息带上。只有文字的消息才带——引用不能是一条消息的
  // 全部（后端 quoteNeedsMessage），只发图时就不带。
  const viewing = inject(VIEWING_CONTEXT, null)
  const { share: shareViewing } = useShareViewing()
  function lookingAt(content: string): QuotedContext | undefined {
    if (!content.trim() || !shareViewing.value) return undefined
    // 发出那一刻定格：发件箱重发时还是这一份，不随之后右栏换了什么变。
    return viewing?.value ? frozenQuote(viewing.value) : undefined
  }

  // 有一枚没传上去就整条挡住：`uploaded()` 会把它跳过，发出去的话那一段话自带一个
  // 说得出口的理由（「带了 3 个附件」）却只带上去 2 个，而人不会知道少了哪个。挡住
  // 并说清怎么办，比悄悄少发一个安全。
  function onComposerSend({
    content,
    summon,
    expectsAgent,
  }: {
    content: string
    summon: boolean
    expectsAgent?: boolean
  }) {
    // 还有一枚在传或在取（资料库里挑的那份也要等后端取来）：这时发出去，那一枚的占位会
    // 被下面那一下清空一起清掉，消息就少了它。等它到了再发。
    if (attsUploading.value || pendingAtts.value.some((a) => a.uploading)) return
    if (pendingAtts.value.some((a) => a.error)) {
      errorMsg.value = t('work.room.attachments.sendBlocked')
      return
    }
    if (send(content, summon, uploaded(pendingAtts.value), draftQuote.value ?? lookingAt(content), expectsAgent)) {
      draft.value = ''
      clearDraftQuote()
      putAtts([])
      returned.value = []
    }
  }

  // 刷新前打出去、没送到、并回了这个输入框的那几条。其中一条其实已经落库（刷新那一下请求
  // 正在路上，或者另一个标签页还在替它发）：把那段字和附件拿掉，不让人再发一遍。
  const returned = ref<ReturnedSend[]>([])
  function settleReturned(block: Block) {
    const clientId = (block.meta as Record<string, unknown> | null)?.client_id
    const back = returned.value.find((r) => r.clientId === clientId)
    if (!back) return
    returned.value = returned.value.filter((r) => r !== back)
    draft.value = withoutReturned(draft.value, back.content)
    const sent = new Set(back.atts.map((a) => a.path))
    if (sent.size) putAtts(pendingAtts.value.filter((a) => !sent.has(a.path)))
    if (replyTarget.value && replyTarget.value.id === block.reply_to && !draft.value.trim()) clearReply()
  }

  // 每话题草稿 (飞书语义)：打了一半的字、在回复谁，都属于它被打出来的那个话题。跟着人换
  // 话题走的话，打了一半的话可能发错房间；**回复目标**更糟——它指向的块在另一个话题里，
  // 屏幕上看不出异常（本话题找不到父块就不画引用条），库里的会话树已经串了。
  //
  // 存在哪、分几层、谁清它，全在 lib/composerDrafts.ts。待发的附件和发件箱自己按话题记着，
  // 不经这里存取。
  function current(): ComposerMemory {
    return {
      draft: draft.value,
      quotedContext: draftQuote.value,
      reply: replyTarget.value,
      returned: returned.value,
    }
  }
  function rememberComposer(topicId: string) {
    saveComposerMemory(topicId, current())
    flushComposer(topicId)
  }

  function restoreComposer(topicId: string | undefined) {
    let saved: ComposerMemory | undefined
    if (topicId) {
      saved = loadComposerMemory(topicId)
      if (!saved) {
        // 刚刷新过、刚开机：上一页没送到的那几条先并进草稿，再从磁盘上取。
        reclaimUnsent(topicId, sendingIn(topicId))
        const stored = loadComposerDraft(topicId)
        saved = stored ?? undefined
        restoreAttachments(topicId, stored?.atts ?? [])
      }
    }
    draft.value = saved?.draft ?? ''
    draftQuote.value = saved?.quotedContext
    replyTarget.value = saved?.reply ?? null
    returned.value = saved?.returned ?? []
  }

  // 边打边落盘。刷新是唯一会丢草稿的路径，而它**不会**经过 rememberComposer
  // （那个跑在切话题和卸载时）——所以输入本身也要定期存一次。800ms 是打字停顿的
  // 量级；localStorage 是同步的，写一次的成本就是这次停顿。
  let draftSaveTimer: ReturnType<typeof setTimeout> | null = null
  function flushComposer(topicId: string) {
    if (draftSaveTimer) {
      clearTimeout(draftSaveTimer)
      draftSaveTimer = null
    }
    // 附件按 `topicId` 取，不读 `pendingAtts`：换话题那一刻它已经是新话题的那几份。
    saveComposerDraft(topicId, { ...current(), atts: attachmentsOf(topicId) })
  }

  watch(
    [draft, draftQuote, replyTarget],
    () => {
      const topicId = topic()?.id
      if (!topicId) return
      if (draftSaveTimer) clearTimeout(draftSaveTimer)
      draftSaveTimer = setTimeout(() => {
        draftSaveTimer = null
        // 停了 800ms 之后当前话题可能已经换了：那样这一笔该记在旧话题上，而旧话题
        // 走的是 rememberComposer，不差这一下。
        if (topic()?.id === topicId) flushComposer(topicId)
      }, 800)
    },
    { deep: false }
  )

  // 页面被切到后台 / 关掉之前最后记一次：手机上的标签页可以被直接丢掉，不一定会
  // 走 onBeforeUnmount。用的是同步写，来得及。
  function flushComposerOnHide() {
    const room = topic()
    if (room) flushComposer(room.id)
  }
  useEventListener(window, 'pagehide', flushComposerOnHide)
  useEventListener(document, 'visibilitychange', () => {
    if (document.visibilityState === 'hidden') flushComposerOnHide()
  })

  /** 输入框里说的一段：交给后端听写，回来整理好的字和原话。还没有话题时没有麦克风。 */
  function hearVoice(wav: Blob): Promise<{ text: string; raw: string }> {
    const id = topic()?.id
    if (!id) return Promise.reject(new Error(t('work.room.composer.voice.failed')))
    return hearVoiceIn(id, wav)
  }

  return {
    draft,
    draftQuote,
    clearDraftQuote,
    composerRef,
    starterPrompts,
    showStarters,
    startDraft,
    pendingAtts,
    attsUploading,
    addFiles,
    addLibraryFile,
    onComposerPaste,
    onComposerDrop,
    removePendingAtt,
    retryPendingAtt,
    replyTarget,
    setReply,
    clearReply,
    replyLabel,
    editingId,
    editSaving,
    canEdit,
    startEdit,
    saveEdit,
    editSend,
    canRetryAt,
    retryBusy,
    retryNow,
    onComposerSend,
    hearVoice,
    settleReturned,
    rememberComposer,
    restoreComposer,
    flushComposer,
  }
}
