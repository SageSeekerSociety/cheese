import type { WritableComputedRef } from 'vue'

import { computed } from 'vue'

import { readDraft, writeDraft } from '@/lib/keptDrafts'

/**
 * 一处写着的字，关掉、切走、刷新都还在。发出去之后赋空串，就算忘掉。
 *
 *   const note = useKeptDraft(() => `return-note:${taskId.value}`)
 *   <v-textarea v-model="note" />
 *
 * `key` 要说清「写给谁的」（哪件任务、哪一行），换了对象就换成那一个的字；还不知道是谁时给
 * null，这时写的字不留。
 */
export function useKeptDraft(key: () => string | null): WritableComputedRef<string> {
  return computed({
    get: () => {
      const k = key()
      return k ? readDraft(k) : ''
    },
    set: (text) => {
      const k = key()
      if (k) writeDraft(k, text)
    },
  })
}
