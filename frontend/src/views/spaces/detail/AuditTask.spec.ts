import { createVuetify } from 'vuetify'
import { fireEvent, render, waitFor, within } from '@testing-library/vue'
import { createPinia, setActivePinia } from 'pinia'
import { describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  list: vi.fn().mockResolvedValue({ tasks: [], page: { hasMore: false, nextStart: null } }),
  update: vi.fn().mockResolvedValue({}),
}))
vi.mock('@/api/taskBoard', () => ({ TaskBoardApi: mocks }))
vi.mock('vuetify-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

// 页头只是个壳（面包屑要真路由和导航 store）；这里只留它的标题与操作区插槽。
vi.mock('@/components/common/PageHeader.vue', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent({
      name: 'PageHeaderStub',
      props: { title: { type: String, default: '' } },
      setup(props, { slots }) {
        return () => h('div', { class: 'page-header-stub' }, [props.title, slots.default?.(), slots.actions?.()])
      },
    }),
  }
})
vi.mock('vue-i18n', async () => {
  const actual = await vi.importActual<typeof import('vue-i18n')>('vue-i18n')
  return { ...actual, useI18n: () => ({ t: (key: string) => key }) }
})

import { toast as sonner } from 'vuetify-sonner'

import AuditTask from './AuditTask.vue'

import { ApiError } from '@/api/http'
import { setLocale } from '@/i18n'
import { useSpaceStore } from '@/stores/space'

// Vuetify 的浮层要量视口，happy-dom 里没有。
vi.stubGlobal('visualViewport', {
  width: 1024,
  height: 768,
  offsetLeft: 0,
  offsetTop: 0,
  scale: 1,
  addEventListener() {},
  removeEventListener() {},
})

describe('审核题目', () => {
  it('loads the waiting tasks once the space is known, even when opened before it', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useSpaceStore()
    const view = render(AuditTask, { global: { plugins: [pinia, createVuetify()], stubs: { TipTapViewer: true } } })
    expect(mocks.list).not.toHaveBeenCalled()

    store.currentSpaceId = 8
    await waitFor(() =>
      expect(mocks.list).toHaveBeenCalledWith(expect.objectContaining({ space: 8, approved: 'NONE' }))
    )
    view.unmount()
  })

  // 队列空的时候这一页只剩那句「暂无待审核的题目」：它得落在内容区正中，不能贴
  // 左半边——贴左看上去像右边还有东西没画出来（docs/design-system.md §3.12）。
  it('队列空着时，「暂无待审核的题目」落在内容区正中', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useSpaceStore()
    const view = render(AuditTask, { global: { plugins: [pinia, createVuetify()], stubs: { TipTapViewer: true } } })
    store.currentSpaceId = 8

    await waitFor(() => expect(view.container.querySelector('.bes--center')).toBeTruthy())
    expect(view.container.querySelector('.bes--start')).toBeNull()
    view.unmount()
  })

  it('审核队列里看得见作者要求交什么', async () => {
    // 这个假接口照真接口的规矩回话：**不点名要就不带那张表单**。所以这条用例
    // 既验「要求显示出来了」，也验「页面确实去要了」—— 页面不点名，这里就会
    // 渲染成「无提交要求」，断言随之失败。
    mocks.list.mockImplementation(async (params: { querySubmissionSchema?: boolean }) => ({
      tasks: [
        {
          id: 101,
          name: '带提交要求的题',
          intro: '随便一句简介',
          description: '',
          creator: { id: 1, nickname: '出题人', avatarId: null },
          createdAt: Date.now(),
          deadline: null,
          submitterType: 'USER',
          resubmittable: false,
          editable: false,
          teamLockingPolicy: 'NO_LOCK',
          requireRealName: false,
          category: null,
          topics: [],
          submissionSchema: params?.querySubmissionSchema ? [{ prompt: '提交文件', type: 'FILE' }] : [],
        },
      ],
      page: { hasMore: false, nextStart: null },
    }))

    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useSpaceStore()
    const view = render(AuditTask, { global: { plugins: [pinia, createVuetify()], stubs: { TipTapViewer: true } } })
    store.currentSpaceId = 8

    const title = await view.findByText('带提交要求的题')
    await fireEvent.click(title)

    expect(await view.findByText('提交文件')).toBeTruthy()
    expect(view.queryByText('spaces.detail.auditTasks.noRequirements')).toBeNull()
    view.unmount()
  })

  it('驳回必须写原因：只填空格不发请求，写了才把原因带上', async () => {
    mocks.list.mockResolvedValue({
      tasks: [
        {
          id: 202,
          name: '待驳回的题',
          intro: '',
          description: '',
          creator: { id: 1, nickname: '出题人', avatarId: null },
          createdAt: Date.now(),
          deadline: null,
          submitterType: 'USER',
          resubmittable: false,
          editable: false,
          teamLockingPolicy: 'NO_LOCK',
          requireRealName: false,
          category: null,
          topics: [],
          submissionSchema: [],
        },
      ],
      page: { hasMore: false, nextStart: null },
    })
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useSpaceStore()
    const view = render(AuditTask, { global: { plugins: [pinia, createVuetify()], stubs: { TipTapViewer: true } } })
    store.currentSpaceId = 8
    // 点开这一行，底下才有「通过」「驳回」。
    await fireEvent.click(await view.findByText('待驳回的题'))

    await fireEvent.click(view.getByRole('button', { name: 'spaces.detail.auditTasks.reject' }))
    const dialog = within(await view.findByRole('dialog'))
    const reason = dialog.getByLabelText('spaces.detail.auditTasks.rejectReason', { selector: 'textarea' })
    const submit = dialog.getByRole('button', { name: 'spaces.detail.auditTasks.reject' })
    await fireEvent.update(reason, '   ')
    await fireEvent.click(submit)
    expect(mocks.update).not.toHaveBeenCalled()

    await fireEvent.update(reason, '题面缺少输入格式')
    await fireEvent.click(submit)
    await waitFor(() =>
      expect(mocks.update).toHaveBeenCalledWith(202, { approved: 'DISAPPROVED', rejectReason: '题面缺少输入格式' })
    )
    view.unmount()
  })
})

describe('通过被服务端拒绝', () => {
  it('提示里是服务端说的原因，不是一句「操作失败」', async () => {
    mocks.list.mockResolvedValue({
      tasks: [
        {
          id: 303,
          name: '后发的题',
          intro: '',
          description: '',
          creator: { id: 1, nickname: '出题人', avatarId: null },
          createdAt: Date.now(),
          deadline: null,
          submitterType: 'USER',
          resubmittable: false,
          editable: false,
          teamLockingPolicy: 'NO_LOCK',
          requireRealName: false,
          category: null,
          topics: [],
          submissionSchema: [],
        },
      ],
      page: { hasMore: false, nextStart: null },
    })
    mocks.update.mockRejectedValueOnce(new ApiError(400, '这位出题人还有更早的题目在等审核，先审核那些'))
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useSpaceStore()
    const view = render(AuditTask, { global: { plugins: [pinia, createVuetify()], stubs: { TipTapViewer: true } } })
    store.currentSpaceId = 8
    await fireEvent.click(await view.findByText('后发的题'))
    await fireEvent.click(view.getByRole('button', { name: 'spaces.detail.auditTasks.approve' }))

    await waitFor(() => expect(sonner.error).toHaveBeenCalledWith('这位出题人还有更早的题目在等审核，先审核那些'))
    expect(view.queryByText('后发的题')).not.toBeNull()

    // 又点一次，题目已经被别人删了：它不再留在队列里。
    mocks.update.mockRejectedValueOnce(new ApiError(404, '题目不存在'))
    await fireEvent.click(view.getByRole('button', { name: 'spaces.detail.auditTasks.approve' }))
    await waitFor(() => expect(view.queryByText('后发的题')).toBeNull())
    expect(sonner.error).toHaveBeenLastCalledWith('题目不存在')
    view.unmount()
  })
})

// 读失败和「队列里真的没题」长得一模一样：两种都留一个空列表。从前失败只弹一条
// 几秒的 toast，页面接着画「暂无待审核的题目」—— 那是在替服务端说一件没发生的事。
describe('审核队列没读出来', () => {
  async function mountWithListRejection(error: unknown) {
    mocks.list.mockRejectedValue(error)
    const pinia = createPinia()
    setActivePinia(pinia)
    const store = useSpaceStore()
    const view = render(AuditTask, { global: { plugins: [pinia, createVuetify()], stubs: { TipTapViewer: true } } })
    store.currentSpaceId = 8
    return view
  }

  // `v-alert` 自己也带 role="alert"，所以按类名取那一块，不按 role。
  async function failureBlock(view: Awaited<ReturnType<typeof mountWithListRejection>>) {
    await waitFor(() => expect(view.container.querySelector('.base-load-error')).toBeTruthy())
    return view.container.querySelector('.base-load-error') as HTMLElement
  }

  it('失败时原地说明并给重试，不再说「暂无待审核的题目」', async () => {
    const view = await mountWithListRejection(new Error('boom'))
    const block = await failureBlock(view)

    expect(view.queryByText('spaces.detail.auditTasks.noTasks')).toBeNull()

    await fireEvent.click(within(block).getByRole('button'))
    await waitFor(() => expect(mocks.list).toHaveBeenCalledTimes(2))
    view.unmount()
  })

  it('403 说的是「没权限」，并且不给一颗按不动的重试', async () => {
    // 「没权限」那句来自 `@/i18n`（BaseLoadError 自己取词），不是这一页那句被
    // mock 成 key 的 `t`，所以要真的把语言定下来才看得到中文。
    setLocale('zh-CN')
    const view = await mountWithListRejection(Object.assign(new Error('nope'), { status: 403 }))
    const block = await failureBlock(view)

    expect(block.textContent).toContain('你没有权限查看')
    expect(within(block).queryByRole('button')).toBeNull()
    view.unmount()
  })
})
