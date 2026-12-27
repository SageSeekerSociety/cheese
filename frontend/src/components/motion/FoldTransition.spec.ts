import { defineComponent, nextTick, ref } from 'vue'
import { fireEvent, render, screen } from '@testing-library/vue'
import { describe, expect, it } from 'vitest'

import FoldTransition from './FoldTransition.vue'

const Host = defineComponent({
  components: { FoldTransition },
  setup: () => ({ open: ref(true) }),
  template: `
    <button @click="open = !open">切换</button>
    <FoldTransition :open="open"><input aria-label="备注" /></FoldTransition>
  `,
})

// 真的 <Transition>：默认的空壳会立刻完成，看不到「收到一半」。
const real = { global: { stubs: { transition: false } } }

describe('FoldTransition', () => {
  it('收到一半又点开，里面填的字还在', async () => {
    render(Host, real)
    const note = screen.getByLabelText<HTMLInputElement>('备注')
    await fireEvent.update(note, '写到一半')
    await fireEvent.click(screen.getByText('切换'))
    await fireEvent.click(screen.getByText('切换'))
    await nextTick()
    expect(screen.getByLabelText<HTMLInputElement>('备注').value).toBe('写到一半')
  })

  it('没有过渡可演时，收起后内容不留在页面里', async () => {
    render(Host)
    await fireEvent.click(screen.getByText('切换'))
    await nextTick()
    await nextTick()
    expect(screen.queryByLabelText('备注')).toBeNull()
  })
})
