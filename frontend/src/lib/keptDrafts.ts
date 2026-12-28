/**
 * 写到一半的字：离开这一处、刷新、登录过期再回来，都还在。
 *
 * 和 `composerDrafts.ts`（聊天输入框）、`feedbackDraft.ts`（反馈表单）是同一件事，那两处各有
 * 自己的形状（附件、发件箱、两个槽位）。其余只有字的地方——批注、退回理由、评论、提交的
 * 答案——都用这一份，不再各写一套，也不再各自丢。用法见 `composables/useKeptDraft.ts`。
 *
 * 键里没有用户，所以换人登录、退出登录时整份抹掉（`services/account.ts`）。
 */
import { reactive } from 'vue'

import { storageGetJson, storageKeys, storageRemove, storageSetJson } from './browserStorage'

const KEY_PREFIX = 'cheese.draft.v1:'
const MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000
const MAX_KEPT = 50
const MAX_CHARS = 200_000

interface Kept {
  savedAt: number
  text: string
}

/** 存储用不了（隐私模式、写满）时，这次打开的页面里照样留着。 */
const memory = reactive(new Map<string, string>())

export function readDraft(key: string, now: number = Date.now()): string {
  const held = memory.get(key)
  if (held !== undefined) return held
  const kept = storageGetJson<Partial<Kept>>(KEY_PREFIX + key)
  if (typeof kept?.text !== 'string' || typeof kept.savedAt !== 'number') return ''
  if (now - kept.savedAt > MAX_AGE_MS) {
    storageRemove(KEY_PREFIX + key)
    return ''
  }
  return kept.text
}

/** 记下这一处写的字；只剩空白等于没写，删掉那条。 */
export function writeDraft(key: string, text: string, now: number = Date.now()): void {
  memory.set(key, text)
  if (!text.trim()) {
    storageRemove(KEY_PREFIX + key)
    return
  }
  if (storageSetJson(KEY_PREFIX + key, { savedAt: now, text } satisfies Kept, 'local', MAX_CHARS)) prune(now)
}

function prune(now: number): void {
  const kept = storageKeys(KEY_PREFIX).map((key) => ({
    key,
    savedAt: storageGetJson<Partial<Kept>>(key)?.savedAt ?? 0,
  }))
  kept.sort((a, b) => b.savedAt - a.savedAt)
  kept.forEach(({ key, savedAt }, i) => {
    if (i >= MAX_KEPT || now - savedAt > MAX_AGE_MS) storageRemove(key)
  })
}

export function clearKeptDrafts(): void {
  memory.clear()
  for (const key of storageKeys(KEY_PREFIX)) storageRemove(key)
}
