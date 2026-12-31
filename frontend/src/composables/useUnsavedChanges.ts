import { onScopeDispose } from 'vue'

import { registerUnsaved } from '@/lib/unsavedChanges'

/** 这一页有没有没保存的改动；有的话，离开前会问一句（`lib/unsavedChanges.ts`）。 */
export function useUnsavedChanges(dirty: () => boolean): void {
  onScopeDispose(registerUnsaved(dirty))
}
