/**
 * 用输入法打字时，确认候选字的那一下回车不是「提交」。
 *
 * 单行输入框上到处写着 `@keydown.enter` / `@keyup.enter`（改名、新建、确认）。拼音打到一半
 * 按回车是把字母上屏，浏览器照样发一次 keydown 和一次 keyup：名字才打了半截，项目就建出来
 * 了。以前要每一处自己判断 `isComposing`，漏一处就是一个这样的 bug，所以在这里统一拦掉，
 * 写提交的地方不用知道输入法。
 *
 * 只管 `<input>` 和 `<textarea>`：富文本编辑器（ProseMirror、Monaco）自己处理组字，拦了反而
 * 让它们收不到该收的键；Monaco 的隐藏 textarea 也排除在外。
 */

/** 这一下键盘事件是不是还在组字。229 是 Safari：它先结束组字再发 keydown，`isComposing` 已经是假。 */
export function isComposingKey(event: KeyboardEvent): boolean {
  return event.isComposing || event.keyCode === 229
}

function plainField(target: EventTarget | null): boolean {
  if (target instanceof HTMLInputElement) return true
  return target instanceof HTMLTextAreaElement && !target.closest('.monaco-editor')
}

export function installImeEnterGuard(root: Window = window): () => void {
  // 组字那次回车的 keyup 到来时组字已经结束，看不出来，所以从 keydown 记到 keyup。
  let swallowKeyup = false
  const down = (event: KeyboardEvent) => {
    if (event.key !== 'Enter' && event.code !== 'Enter' && event.code !== 'NumpadEnter') return
    swallowKeyup = isComposingKey(event) && plainField(event.target)
    if (swallowKeyup) event.stopPropagation()
  }
  const up = (event: KeyboardEvent) => {
    if (event.key !== 'Enter' || !swallowKeyup) return
    swallowKeyup = false
    event.stopPropagation()
  }
  root.addEventListener('keydown', down, true)
  root.addEventListener('keyup', up, true)
  return () => {
    root.removeEventListener('keydown', down, true)
    root.removeEventListener('keyup', up, true)
  }
}
