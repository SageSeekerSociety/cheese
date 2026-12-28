// 上传的文件进项目的资料库，消息里引用的是它自己的地址 {path, mime}，不是拷贝。
import type { ChatAttachment } from '../cx_types'

import { computed, reactive, shallowReactive } from 'vue'

import { attachLibraryFile, uploadAttachment } from '../api'
import { t } from '../i18n'

import { forgetWithDrafts, saveComposerAttachments } from './composerDrafts'
import { videoMimeOf } from './fileKind'

const MAX_PENDING = 9

/** One entry in the composer's strip. While a file is still going up it is
 *  ALREADY here, holding its place, with `uploading` set — the strip renders a
 *  frame per entry, so a placeholder is what gives the spinner something to sit
 *  in. Before this, `pending` only ever held finished uploads and the strip had
 *  nothing to draw during the upload but one bare spinner, which could not say
 *  which file it belonged to or how many were in flight.
 *
 *  A failed upload keeps its slot too, with `error` set and `file` still in
 *  hand: the strip is where the failure lives, and 重试 re-runs the same bytes
 *  from there. Dropping the slot sent the reason to a toast that is gone by the
 *  time you look back at the box, and it threw the File away with it — so the
 *  one thing you wanted to do (try again) was impossible.
 *
 *  `path` on a placeholder is a local key, not a worktree path, so it must
 *  never be sent — `uploaded` is the filter for that. */
export interface PendingAttachment extends ChatAttachment {
  uploading?: boolean
  /** Upload so far, 0…1. Set from XHR's upload-progress events; absent until the
   *  first one lands (and for a worktree copy, which never had a body to send).
   *  The strip draws a determinate ring from this instead of a spinner that
   *  cannot say whether a 9 MB file is 5% or 95% of the way up. */
  progress?: number
  /** 上传失败: the slot stays with its name and File until 重试 or remove. */
  error?: boolean
  /** Why it failed, in the server's words. */
  reason?: string
  /** Placeholders have no worktree path to take a name from. */
  name?: string
  /** The picked File, kept on a failed slot so 重试 uploads the same bytes. */
  file?: File
}

/** What `File.type` alone cannot give back: the extension to write on a name we
 *  are inventing for a pasted image. */
const IMAGE_EXT: Record<string, string> = {
  'image/png': 'png',
  'image/jpeg': 'jpg',
  'image/gif': 'gif',
  'image/webp': 'webp',
  'image/bmp': 'bmp',
  'image/svg+xml': 'svg',
}

/** The names a browser makes up for a clipboard image. `image.png` is Chromium's
 *  guess on every platform; `blob` is what a canvas/toBlob paste carries. A real
 *  name (a screenshot tool's, a file manager's) is none of these and is kept. */
const GENERIC_PASTED = /^(image|blob|clipboard)(\.(png|jpe?g|gif|webp|bmp|svg))?$/i

/** `yyyyMMdd-HHmmss`, local time: sorts, and is a legal filename everywhere. */
function stamp(at: Date): string {
  const p = (n: number) => String(n).padStart(2, '0')
  return `${at.getFullYear()}${p(at.getMonth() + 1)}${p(at.getDate())}-${p(at.getHours())}${p(at.getMinutes())}${p(at.getSeconds())}`
}

/** A screenshot pasted from the clipboard arrives called `image.png`, so the
 *  strip and the room's copy of it carry nothing to tell two pastes apart (and a
 *  name that only means "a picture"). Give it one that says when it was taken. */
export function pastedImageName(file: File, at: Date = new Date()): string {
  const ext = IMAGE_EXT[file.type] ?? file.name.split('.').pop() ?? 'png'
  return `${t('work.room.attachments.pastedName', { time: stamp(at) })}.${ext}`
}

/** The name for a long plain-text paste turned into a file. Same shape as a
 *  pasted image: what it is, and when. */
export function pastedTextName(ext: 'txt' | 'md', at: Date = new Date()): string {
  return `${t('work.room.attachments.pastedTextName', { time: stamp(at) })}.${ext}`
}

/** Whether a pasted File needs an invented name: an image the browser named. */
function needsPastedName(file: File): boolean {
  return file.type.startsWith('image/') && (!file.name || GENERIC_PASTED.test(file.name))
}

/** A copy of `file` under a different name — the bytes and type are untouched. */
function renamed(file: File, name: string): File {
  return new File([file], name, { type: file.type, lastModified: file.lastModified })
}

/** The entries that really exist in the worktree. Every way an attachment
 *  leaves the strip goes through this — sending it, and stashing the draft when
 *  the topic changes: a placeholder written to the draft comes back as a frame
 *  that spins for ever, because the upload it was waiting for finished in a
 *  session that is gone. A failed slot is not in the worktree either, so it is
 *  left out for the same reason. */
export function uploaded(items: readonly PendingAttachment[]): ChatAttachment[] {
  return items.filter((a) => !a.uploading && !a.error).map(({ path, mime }) => ({ path, mime }))
}

/** The backend's ceilings (`MAX_FILE_BYTES` / `MAX_VIDEO_BYTES` in
 *  app/domain/library/service.py): a video gets room for a phone recording,
 *  everything else 10 MB. Judged by the name the backend judges it by. */
const MAX_FILE_MB = 10
const MAX_VIDEO_MB = 200

function uploadLimitMb(file: File): number {
  return videoMimeOf(file.name) ? MAX_VIDEO_MB : MAX_FILE_MB
}

let placeholderSeq = 0

/** 一段对话待发的附件。 */
interface Tray {
  items: PendingAttachment[]
  /** 还在路上的几件事：传文件、重试、从资料库取一份。几件可以同时在走（取着一份资料时又
   *  拖进来一个文件），所以按件数，不是一个开关——一个开关会被先回来的那件关掉，而另一件
   *  的占位还没换成真的附件，这时发出去，那一枚就被悄悄丢了。 */
  inFlight: number
}

/**
 * 每段对话各有一份待发条，不跟着屏幕走：人切到别的频道看一眼，正在传的继续往原来那段对话
 * 里传，传完、传败都落在那里，回来还在。换人登录时全部清掉，还在路上的那几件落地时找不到
 * 自己的占位，就此作罢。
 */
const trays = shallowReactive(new Map<string, Tray>())
forgetWithDrafts(() => {
  for (const tray of trays.values()) tray.items = []
  trays.clear()
})

function trayOf(topicId: string): Tray {
  const known = trays.get(topicId)
  if (known) return known
  const tray = reactive<Tray>({ items: [], inFlight: 0 })
  trays.set(topicId, tray)
  return tray
}

/** 刷新前已经传好的那几份：这一页里第一次打开这段对话时摆回来。 */
export function restoreAttachments(topicId: string, atts: ChatAttachment[]): void {
  if (!trays.has(topicId) && atts.length) trayOf(topicId).items = [...atts]
}

/** 这段对话待发的附件里已经传好的那几份。 */
export function attachmentsOf(topicId: string): ChatAttachment[] {
  return uploaded(trays.get(topicId)?.items ?? [])
}

const NOTHING: PendingAttachment[] = []

export function usePendingAttachments(
  getTopicId: () => string | null | undefined,
  onError?: (message: string) => void
) {
  const pending = computed<PendingAttachment[]>(() => trays.get(getTopicId() ?? '')?.items ?? NOTHING)
  /** 有一枚占位还在传或在取：这时不能发送。 */
  const uploading = computed(() => (trays.get(getTopicId() ?? '')?.inFlight ?? 0) > 0)

  /** 只对还看着这段对话的人说：切走了的那几枚失败，写在它自己的标签上。 */
  function report(topicId: string, message: string) {
    if (getTopicId() === topicId) onError?.(message)
  }

  async function track<T>(tray: Tray, work: () => Promise<T>): Promise<T> {
    tray.inFlight++
    try {
      return await work()
    } finally {
      tray.inFlight--
    }
  }

  /** The slot's place in its strip, wherever the person has gone meanwhile; -1 when they
   *  removed it, and whatever comes back for it is dropped. */
  const placeOf = (tray: Tray, slot: PendingAttachment) => tray.items.findIndex((a) => a.path === slot.path)

  function land(topicId: string, tray: Tray, slot: PendingAttachment, attachment: ChatAttachment) {
    const at = placeOf(tray, slot)
    if (at < 0) return
    tray.items.splice(at, 1, attachment)
    saveComposerAttachments(topicId, uploaded(tray.items))
  }

  /** Put this file where the slot is, or mark that slot failed and keep it.
   *  Used both on the first try and on 重试: one upload, one place it lands. */
  async function uploadInto(topicId: string, tray: Tray, key: PendingAttachment, file: File) {
    const slot = tray.items[placeOf(tray, key)]
    if (!slot) return
    slot.error = false
    slot.reason = undefined
    slot.uploading = true
    slot.progress = 0
    try {
      const attachment = await uploadAttachment(topicId, file, (fraction) => {
        // Only while the slot is still on its way: once it lands it is replaced
        // by the finished attachment, and a late event must not resurrect it.
        if (slot.uploading) slot.progress = fraction
      })
      land(topicId, tray, slot, attachment)
    } catch (e) {
      if (placeOf(tray, slot) < 0) return
      // The slot keeps its place: 重试 repeats this same upload, and until it
      // does the strip itself says why this file is not going anywhere.
      const reason = e instanceof Error ? e.message : t('work.room.attachments.addFailed')
      slot.error = true
      slot.uploading = false
      slot.reason = reason
      report(topicId, reason)
    }
  }

  /** Take a place in the strip; null when it is full. */
  function takeSlot(topicId: string, tray: Tray, name: string, mime: string, file?: File): PendingAttachment | null {
    if (tray.items.length >= MAX_PENDING) {
      report(topicId, t('work.room.attachments.tooMany'))
      return null
    }
    const slot: PendingAttachment = {
      path: `uploading:${++placeholderSeq}:${name}`,
      mime,
      uploading: true,
      name,
      ...(file ? { file } : {}),
    }
    tray.items.push(slot)
    return slot
  }

  async function addFiles(files: Iterable<File>) {
    const topicId = getTopicId()
    if (!topicId) return
    const all = [...files]
    if (!all.length) return
    const tray = trayOf(topicId)
    // Every file takes its place BEFORE the first upload, so the strip shows the
    // whole pick for the whole wait, not one more frame each time one is done.
    const queued: { slot: PendingAttachment; file: File }[] = []
    for (const f of all) {
      const limitMb = uploadLimitMb(f)
      if (f.size > limitMb * 1024 * 1024) {
        report(topicId, t('work.room.attachments.tooLarge', { name: f.name, mb: limitMb }))
        continue
      }
      const slot = takeSlot(topicId, tray, f.name, f.type || 'application/octet-stream', f)
      if (!slot) break
      queued.push({ slot, file: f })
    }
    await track(tray, async () => {
      for (const { slot, file } of queued) await uploadInto(topicId, tray, slot, file)
    })
  }

  /** 重试 one failed upload: the same slot, the same bytes — no second frame. */
  async function retry(i: number) {
    const topicId = getTopicId()
    const slot = pending.value[i]
    if (!topicId || !slot || slot.uploading || !slot.error || !slot.file) return
    const tray = trayOf(topicId)
    const file = slot.file
    await track(tray, () => uploadInto(topicId, tray, slot, file))
  }

  /** 资料库里已经有的一份文件：不重新上传，取这个项目里那一份。 */
  async function addLibraryFile(libraryPath: string) {
    const topicId = getTopicId()
    if (!topicId) return
    const tray = trayOf(topicId)
    // 同一个占位逻辑：这一步要等后端确认那份资料还在、有多大，所以它也有等待时间。
    const slot = takeSlot(topicId, tray, libraryPath.split('/').pop() || libraryPath, 'application/octet-stream')
    if (!slot) return
    await track(tray, async () => {
      try {
        land(topicId, tray, slot, await attachLibraryFile(topicId, libraryPath))
      } catch (e) {
        const at = placeOf(tray, slot)
        if (at >= 0) tray.items.splice(at, 1)
        report(topicId, e instanceof Error ? e.message : t('work.room.attachments.addFailed'))
      }
    })
  }

  // Composer paste handler: pasted image data (e.g. a screenshot) uploads
  // instead of landing as garbled text; plain-text pastes pass through. 贴进来
  // 的那一份不进资料库——见 uploadAttachment。浏览器给截图起的名（`image.png`）
  // 换成带时间的名字，两次粘贴才分得开。
  function onPaste(e: ClipboardEvent) {
    const items = e.clipboardData?.items
    if (!items) return
    const files: File[] = []
    for (const item of Array.from(items)) {
      if (item.kind === 'file') {
        const f = item.getAsFile()
        if (f) files.push(needsPastedName(f) ? renamed(f, pastedImageName(f)) : f)
      }
    }
    if (files.length) {
      e.preventDefault()
      void addFiles(files)
    }
  }

  /** 拖进来的文件 (spec §7.1「拖到输入栏」)。 */
  function onDrop(e: DragEvent) {
    const files = e.dataTransfer?.files
    if (!files?.length) return
    e.preventDefault()
    void addFiles(Array.from(files))
  }

  /** 换掉整条待发条（发出去了、发送失败的那一条拿回来改）。 */
  function put(items: PendingAttachment[]) {
    const topicId = getTopicId()
    if (!topicId) return
    const tray = trayOf(topicId)
    tray.items = [...items]
    saveComposerAttachments(topicId, uploaded(tray.items))
  }

  function removeAt(i: number) {
    put(pending.value.filter((_, at) => at !== i))
  }

  return { pending, uploading, addFiles, addLibraryFile, onPaste, onDrop, removeAt, retry, put }
}
