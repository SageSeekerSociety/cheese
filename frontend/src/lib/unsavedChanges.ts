/**
 * 有改动没保存时，离开这一页先问一句。
 *
 * 问在路由上而不是各个出口上：按 Esc、点 ←、换一栏、点面包屑、浏览器后退，到最后都是一次
 * 路由跳转，拦这一处就都拦到了，新加一个出口也不用记得再写一遍。关标签页、刷新走不到路由，
 * 用浏览器自己的提示。
 *
 * 页面用 `composables/useUnsavedChanges.ts` 登记；只有字的地方（评论、批注、理由）不用它，
 * 直接留着草稿（`useKeptDraft`），连问都不用问。
 */
import type { Router } from 'vue-router'

type Dirty = () => boolean
const pages = new Set<Dirty>()

/** 刚说了放弃，这一跳还没走完：整页换新版本时（pwa.ts）不再由浏览器问第二遍。登记本身不动——
 *  换一个项目时设置页是同一份组件，之后再改了东西照样要问。 */
let givenUp = false
/** 说了放弃的是哪一次跳转：路上被改到规范地址（项目短名）时守卫会再走一遍，不再问第二次。 */
let givenUpFor: unknown = null

const anyDirty = () => [...pages].some((dirty) => dirty())

export function registerUnsaved(dirty: Dirty): () => void {
  pages.add(dirty)
  return () => pages.delete(dirty)
}

function warnBeforeUnload(event: BeforeUnloadEvent) {
  if (!givenUp && anyDirty()) event.preventDefault()
}

/** `mustLeave`：不能拦的去处（登录过期去登录页）。 */
export function installUnsavedGuard(
  router: Router,
  ask: () => Promise<boolean>,
  mustLeave: (name: unknown) => boolean
): void {
  router.beforeEach(async (to, from) => {
    const asked = to.redirectedFrom ?? to
    if (givenUp && givenUpFor === asked) return
    givenUp = false
    if (to.path === from.path || mustLeave(to.name) || !anyDirty()) return
    if (!(await ask())) return false
    givenUp = true
    givenUpFor = asked
  })
  router.afterEach((_to, _from, failure) => {
    if (failure) return
    givenUp = false
    givenUpFor = null
  })
  window.addEventListener('beforeunload', warnBeforeUnload)
}
