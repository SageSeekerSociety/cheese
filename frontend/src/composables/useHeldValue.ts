import { type ShallowRef, shallowRef, watch } from 'vue'

/**
 * 最近一个有内容的值：来源变空后仍留着上一份。
 *
 * 一条提示收起来要播 150ms，而让它收起来的正是「文案清空了」——直接渲染来源的话，字先
 * 没了，剩一个空框在收。渲染这一份，用来源本身决定开合。
 */
export function useHeldValue<T>(source: () => T | null | undefined): Readonly<ShallowRef<T | null>> {
  const held = shallowRef<T | null>(source() || null)
  watch(source, (value) => {
    if (value) held.value = value
  })
  return held
}
