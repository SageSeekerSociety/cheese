/** 工作面板的 Tab 容器.
 *
 * 这个文件是切分那一刀的安全网。它钉的不是某个功能，而是「搬完之后每一片还在原
 * 处，片与片之间那几根线也还接着」：
 *
 *   1. 每个 tab 都切得过去、都渲染得出来（不是空壳）。
 *   2. 任务总览里实况文档的 <&path> chip 落到 改动 tab 并打开那个文件。它走 PanelDoc
 *      的 open-file → 任务页 → 面板暴露的 openFile → PanelChanges；这里的宿主照任务页
 *      那样接这根线。
 *   3. ChatPanel 里的 <&path> chip 走同一根线（TopicView 调容器暴露的 openFile）。
 *
 * 现场、改动、预览只长在任务上，所以除了说频道有哪几格的那一条，都挂一个任务。
 */
import type { Topic } from '../../cx_types'

import { defineComponent, h } from 'vue'
import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { fireEvent, render } from '@testing-library/vue'
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

import i18n, { setLocale } from '@/i18n'

// 断言读的是中文界面上的那一行字，语言钉在中文上。
beforeEach(() => setLocale('zh-CN'))

// The document's version history: the last edit is read on open; none here.

// 文档的链接那一侧（#3827）：打开文档时问一次被引用、打 # 时问一次能引用的文档。这里不关心。
vi.mock('@/api/docLinks', () => ({ getDocumentBacklinks: async () => ({ links_to: [], linked_from: [] }) }))
vi.mock('@/lib/linkableDocuments', () => ({ linkableDocuments: async () => [] }))
vi.mock('../../api/docThreads', () => ({
  listDocThreads: async () => ({ data: [], total: 0 }),
  writeDocThread: async () => ({}),
}))
vi.mock('../../api/projectDocuments', () => ({
  getDocumentAbout: vi.fn(async (id: string) => ({ id, title: '竞品定价对比' })),
  renameDocument: vi.fn(),
}))
vi.mock('../../api/docHistory', () => ({
  getDocVersions: async () => ({ versions: [], cursor: null }),
  restoreDocVersion: async () => ({}),
}))
vi.mock('../CodeEditor.vue', () => ({
  default: {
    name: 'CodeEditor',
    props: ['modelValue', 'filename', 'readonly'],
    emits: ['update:modelValue', 'save'],
    template: '<textarea class="stub-editor" :value="modelValue" />',
  },
}))

const listFiles = vi.fn()
const readFile = vi.fn()
const getTranscript = vi.fn()
const getGitDiff = vi.fn()
const getPreview = vi.fn()
const getTopicWorkSummary = vi.fn()
const addComment = vi.fn()

vi.mock('../../api/docCollab', async () => ({
  ...(await vi.importActual<typeof import('../../api/docCollab')>('../../api/docCollab')),
  // 测试里房间的文档就用房间的 id 来认：fakeDocCollab 按它预置文档。
  getRoomDocument: async (topicId: string) => ({ id: topicId }),
}))
vi.mock('../../composables/useDocCollab', async () => ({
  useDocCollab: (await import('../../test/fakeDocCollab')).useFakeDocCollab,
}))
vi.mock('../../api', async () => {
  const actual = await vi.importActual<typeof import('../../api')>('../../api')
  return {
    ...actual,
    // 总览里「进度」那一段会读它；这里不关心它，给一份空的。
    getProgress: vi.fn().mockResolvedValue({ items: [], updated_at: null }),
    // 面板画的是房间 topic-A 里的任务 task-1。
    listRoomTasks: vi.fn().mockResolvedValue({
      data: [
        {
          id: 'task-1',
          project_id: 'p1',
          room_id: 'topic-A',
          title: '写代码',
          status: 'open',
          branch_name: 'task/code',
          presentation: { column: 'building', phrase: 'running' },
          blocks: [],
          created_at: '2026-09-09T00:00:00Z',
          updated_at: '2026-09-09T00:00:00Z',
        },
      ],
      total: 1,
    }),
    listFiles: (...a: unknown[]) => listFiles(...a),
    readFile: (...a: unknown[]) => readFile(...a),
    getTranscript: (...a: unknown[]) => getTranscript(...a),
    getGitDiff: (...a: unknown[]) => getGitDiff(...a),
    getProjectSite: vi.fn(async () => ({ can_publish: false, source_revision: null, candidates: [], site: null })),
    getPreview: (...a: unknown[]) => getPreview(...a),
    getTopicWorkSummary: (...a: unknown[]) => getTopicWorkSummary(...a),
    addComment: (...a: unknown[]) => addComment(...a),
    writeFile: vi.fn().mockResolvedValue({ path: 'a.py', version: 'v2' }),
    getDocNodes: vi.fn().mockResolvedValue({ data: [], total: 0 }),
    getAgentControl: vi.fn().mockResolvedValue({ id: null, connected: false, tasks: {} }),
    getForgeConnection: vi.fn().mockResolvedValue({ kind: 'forgejo', connected: true, repo: 'o/r', url: null }),
    getTopicUsage: vi.fn().mockResolvedValue(null),
    getProjectUsage: vi.fn().mockResolvedValue(null),
    listRoomOutputs: vi.fn().mockResolvedValue({ data: [], total: 0 }),
    readPreviewFile: vi.fn().mockRejectedValue(new Error('file not found')),
  }
})

import { seedRoom } from '../../test/fakeDocCollab'
import PanelDocHost from '../work/PanelDocHost.vue'
import WorkPanel from '../WorkPanel.vue'

function topic(id: string): Topic {
  return { id, project_id: 'p1', title: `话题 ${id}`, status: 'active' } as Topic
}

const TASK = 'task-1'

/** 任务页上的面板：总览里是任务的实况文档（`.test-overview`），文档里点的 chip 交给
 *  面板去开——和任务页接的是同一根线。`rerender` 换的是面板收到的那几样。 */
function mountPanel(id = 'topic-A', props: Record<string, unknown> = {}) {
  const vuetify = createVuetify({ components, directives })
  let panel: { openFile: (path: string) => Promise<void> } | null = null
  const tabs: string[][] = []
  const Host = defineComponent({
    props: { p: { type: Object, required: true } },
    setup(host: { p: Record<string, unknown> }) {
      return () => {
        const room = host.p.topic as Topic
        return h(
          WorkPanel,
          {
            ref: (instance: unknown) => {
              panel = instance as typeof panel
            },
            topic: room,
            activityTick: 0,
            taskId: TASK,
            ...host.p,
            'onUpdate:tab': (key: string) => {
              tabs.push([key])
            },
          },
          {
            overview: () =>
              h('div', { class: 'test-overview' }, [
                h(PanelDocHost, {
                  flow: true,
                  topic: room,
                  taskId: TASK,
                  activityTick: 0,
                  onOpenFile: (path: string) => void panel?.openFile(path),
                }),
              ]),
          }
        )
      }
    },
  })
  const ui = render(Host, {
    props: { p: { topic: topic(id), activityTick: 0, ...props } },
    global: { plugins: [vuetify, i18n] },
  })
  return {
    container: ui.container,
    rerender: (next: Record<string, unknown>) => ui.rerender({ p: next }),
    emitted: () => ({ 'update:tab': tabs }),
  }
}

/** 频道上的面板：没有任务，总览里是什么这里不关心。 */
function mountChannel() {
  const vuetify = createVuetify({ components, directives })
  return render(WorkPanel, {
    props: { topic: topic('topic-A'), activityTick: 0 },
    slots: { overview: '<div class="test-overview" />' },
    global: { plugins: [vuetify, i18n] },
  })
}

async function flush() {
  for (let i = 0; i < 10; i += 1) await new Promise((r) => setTimeout(r, 0))
}

function buttons(container: Element): HTMLButtonElement[] {
  return Array.from(container.querySelectorAll('button'))
}
function findTab(container: Element, label: string): HTMLButtonElement | undefined {
  return buttons(container).find((b) => b.getAttribute('title')?.startsWith(label) && b.closest('.tabbar'))
}
function tabButton(container: Element, label: string): HTMLButtonElement {
  const btn = findTab(container, label)
  expect(btn, `找不到 ${label} tab`).toBeTruthy()
  return btn!
}
function tabLabels(container: Element): string[] {
  return Array.from(container.querySelectorAll('.tabbar__tab')).map((b) => b.textContent?.trim() ?? '')
}
async function openTab(container: Element, label: string) {
  await fireEvent.click(tabButton(container, label))
  await flush()
}
/** A tab pane is on screen when neither it nor a pane around it is the one v-show hid. */
function visible(container: Element, selector: string): boolean {
  let el = container.querySelector<HTMLElement>(selector)
  if (!el) return false
  while (el && el !== container) {
    if (el.style.display === 'none') return false
    el = el.parentElement
  }
  return true
}

// 这个文件每条用例都 mount 一整个工作面板（里面还有异步加载的文档编辑器），CI
// 的 runner 上一条要好几秒。vitest 的默认整条用例超时是 5000ms —— 和下面等异步
// 组件的 `vi.waitFor` 预算一样大。两者一样大时，谁先掐由机器负载决定：负载一高
// 就是外层先掐，失败信息只剩一句裸的 `Test timed out in 5000ms`，看不出等的是哪
// 一步。2026-09-26 就这么把已批准的 PR #1786 从合并队列里摘掉过一次（queue 构建
// 36246349981）。所以：整条的预算明确写大，内层的等待预算写成比它小 —— 真等不到时
// 说话的是那句断言（「等什么没等到」），不是超时本身。
const TEST_TIMEOUT = 20_000
const WAIT_TIMEOUT = 10_000

vi.setConfig({ testTimeout: TEST_TIMEOUT })

beforeAll(() => {
  if (!('ResizeObserver' in globalThis)) {
    ;(globalThis as unknown as { ResizeObserver: unknown }).ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  }
})

beforeEach(() => {
  vi.clearAllMocks()
  listFiles.mockResolvedValue({
    data: [
      { path: 'a.py', bytes: 10 },
      { path: 'src/b.ts', bytes: 20 },
    ],
    total: 2,
  })
  readFile.mockResolvedValue({
    path: 'a.py',
    content: '内容\n',
    version: 'v1',
    bytes: 6,
    binary: false,
    too_large: false,
  })
  getTranscript.mockResolvedValue({ data: [], total: 0 })
  getGitDiff.mockResolvedValue({ diff: 'diff --git a/x b/x\n' })
  getPreview.mockResolvedValue(null)
  // A topic 芝士 has worked in: the default for the suites about tab CONTENT.
  getTopicWorkSummary.mockResolvedValue({ changed_files: ['a.py'], has_run: true })
  addComment.mockResolvedValue({ id: 'c1' })
})

describe('工作面板 · Tab 容器', () => {
  it('默认停在总览', async () => {
    const { container } = mountPanel()
    await flush()
    expect(visible(container, '.test-overview')).toBe(true)
  })

  it('每个 tab 都切得过去，而且真的渲染出了自己那一片', async () => {
    const { container } = mountPanel()
    await flush()

    await openTab(container, '现场')
    expect(visible(container, '.panel-site')).toBe(true)
    expect(visible(container, '.test-overview')).toBe(false)
    expect(getTranscript).toHaveBeenCalled()
    expect(container.textContent).toContain('暂无现场记录')

    await openTab(container, '改动')
    expect(visible(container, '.panel-changes')).toBe(true)
    expect(getGitDiff).toHaveBeenCalled()
    expect(container.querySelector('.file-list'), '改动 tab 没渲染出文件树').toBeTruthy()

    // 回到文档：编辑器还在（它从头到尾没被卸载过，切走一趟不会重建 tiptap）。
    await openTab(container, '概览')
    expect(visible(container, '.test-overview')).toBe(true)
    // 文档那一格是异步组件（编辑器不挡房间首屏），等它自己到。
    await vi.waitFor(() => expect(container.querySelector('.doc-editor')).toBeTruthy(), {
      timeout: WAIT_TIMEOUT,
    })
  })

  // 旧代码里 `openTool.value = 'files'` 那一句。切分之后它变成三段接力
  // (PanelDoc 的 open-file → 容器的 openFile → PanelChanges.openFile)，所以这条
  // 用例点的是文档里真实渲染出来的那颗 chip，走完整条线。
  it('文档里的 <&path> chip → 落到任务的「文件」那一格，并打开那个文件', async () => {
    seedRoom(TASK, '详见 <&src/b.ts> 这个文件\n')
    readFile.mockResolvedValue({
      path: 'src/b.ts',
      content: 'export const b = 1\n',
      version: 'v1',
      bytes: 19,
      binary: false,
      too_large: false,
    })

    const { container } = mountPanel()
    await flush()

    const chip = await vi.waitFor(
      () => {
        const found = container.querySelector<HTMLElement>('.doc-editor .mention.file-ref')
        expect(found, '文档里没渲染出 <&path> chip').toBeTruthy()
        return found
      },
      { timeout: WAIT_TIMEOUT }
    )
    expect(chip!.dataset.file).toBe('src/b.ts')

    await fireEvent.click(chip!)
    await flush()

    // 落在「文件」那一格上，开着的正是被点的那个文件：这件任务工作树上的那一份。
    expect(visible(container, '.task-files')).toBe(true)
    expect(visible(container, '.test-overview')).toBe(false)
    await vi.waitFor(() =>
      expect(container.querySelector<HTMLTextAreaElement>('.task-files .stub-editor')?.value).toBe(
        'export const b = 1\n'
      )
    )
  })

  // 规则 1: 几格永远都在、位置不变，这一格此刻有没有东西只决定它的字深浅。判定
  // 读的是「这件任务手上有什么」。
  const isEmpty = (tab: Element | undefined) => !!tab?.classList.contains('tabbar__tab--empty')

  it('频道是人说话的地方：只有总览、讨论串、文件、例行事务', async () => {
    const { container } = mountChannel()
    await flush()

    // 总览上挂着这个频道有几件任务；这里只看有哪几格。
    expect(tabLabels(container).map((label) => label.replace(/\s*\d+$/, ''))).toEqual([
      '概览',
      '讨论串',
      '文件',
      '例行事务',
    ])
  })

  it('频道不去问预览和改动：那两格它没有，一轮干完也不问', async () => {
    const { rerender } = mountChannel()
    await flush()
    await rerender({ topic: topic('topic-A'), activityTick: 0, working: true })
    await rerender({ topic: topic('topic-A'), activityTick: 1, working: false })
    await flush()
    await new Promise((r) => setTimeout(r, 300))

    expect(getPreview).not.toHaveBeenCalled()
    expect(getTopicWorkSummary).not.toHaveBeenCalled()
  })

  it('谁也没在里面干过活的任务：这几格都在，改动、现场、预览是浅的', async () => {
    getTopicWorkSummary.mockResolvedValue({ changed_files: [], has_run: false })
    const { container } = mountPanel()
    await flush()

    expect(tabLabels(container)).toEqual(['概览', '现场', '改动', '预览', '文件'])
    expect(isEmpty(findTab(container, '概览'))).toBe(false)
    expect(['现场', '改动', '预览'].every((label) => isEmpty(findTab(container, label)))).toBe(true)
    expect(visible(container, '.test-overview')).toBe(true)
  })

  it('跑过活但没产生改动：现场有东西，改动是浅的', async () => {
    getTopicWorkSummary.mockResolvedValue({ changed_files: [], has_run: true })
    const { container } = mountPanel()
    await flush()

    expect(isEmpty(findTab(container, '现场'))).toBe(false)
    expect(isEmpty(findTab(container, '改动'))).toBe(true)
  })

  it('第一轮还在跑、session 还没落库：现场立刻就在', async () => {
    getTopicWorkSummary.mockResolvedValue({ changed_files: [], has_run: false })
    const { container } = mountPanel('topic-A', { working: true })
    await flush()

    expect(findTab(container, '现场')).toBeTruthy()
  })

  it('芝士指定了预览，预览那一格才有东西', async () => {
    getTopicWorkSummary.mockResolvedValue({ changed_files: [], has_run: true })
    const { container } = mountPanel()
    await flush()
    expect(isEmpty(findTab(container, '预览'))).toBe(true)

    getPreview.mockResolvedValue({ kind: 'file', path: 'r.html', mime: 'text/html', artifact_id: 'a1' })
    const { container: c2 } = mountPanel('topic-B', { taskId: 'task-2' })
    await flush()
    expect(isEmpty(findTab(c2, '预览'))).toBe(false)
  })

  // 「信号上 Tab，不抢占视图」的另一半：正开着的 tab 不会在脚下消失。改动被
  // 采纳合走之后 changed_files 变空，此时把人正在读的 diff 关掉才是更坏的事。
  it('正开着的 tab 即使能力没了也不撤走', async () => {
    const { container, rerender } = mountPanel('topic-A')
    await flush()
    await openTab(container, '改动')

    getTopicWorkSummary.mockResolvedValue({ changed_files: [], has_run: true })
    await rerender({ topic: topic('topic-A'), activityTick: 0, working: true })
    await rerender({ topic: topic('topic-A'), activityTick: 0, working: false })
    await flush()

    expect(findTab(container, '改动')).toBeTruthy()
    expect(visible(container, '.panel-changes')).toBe(true)
  })

  // 「你在看什么」进 URL：面板只报告自己的动作，地址由 TopicView 持有——所以这里
  // 钉的是那份合同的两半（收 tab、发 update:tab），不是路由本身。
  it('地址点名了 tab 就开在那个 tab 上，不是总览', async () => {
    const { container } = mountPanel('topic-A', { tab: 'changes' })
    await flush()

    expect(visible(container, '.panel-changes')).toBe(true)
    expect(visible(container, '.test-overview')).toBe(false)
  })

  it('地址给的 tab 不认识就退回总览，不是空面板', async () => {
    const { container } = mountPanel('topic-A', { tab: '资源' })
    await flush()
    expect(visible(container, '.test-overview')).toBe(true)
  })

  it('切 tab 会把新的 tab 报出去，地址才跟得上', async () => {
    const { container, emitted } = mountPanel()
    await flush()
    await openTab(container, '改动')

    expect(emitted()['update:tab']).toContainEqual(['changes'])
  })

  it('从别处打开一个文件也算换 tab，一样报出去', async () => {
    seedRoom(TASK, '详见 <&a.py> 这个文件\n')
    const { container, emitted } = mountPanel()
    await flush()

    await fireEvent.click(container.querySelector<HTMLElement>('.doc-editor .mention.file-ref')!)
    await flush()

    expect(emitted()['update:tab']).toContainEqual(['code'])
  })

  it('直接开在预览上，不会顶着一个「有新内容」的提示', async () => {
    getPreview.mockResolvedValue({ kind: 'file', path: 'r.html', mime: 'text/html', artifact_id: 'a1' })
    const { container } = mountPanel('topic-A', { tab: 'preview' })
    await flush()

    expect(tabButton(container, '预览').getAttribute('title')).toBe('预览')
  })

  // 规则 2: 信号上 Tab，不抢占视图。
  it('芝士开工时现场 tab 上有脉冲点，但视图不动', async () => {
    const { container, rerender } = mountPanel()
    await flush()
    expect(container.querySelector('.tabbar__pulse')).toBeNull()

    await rerender({ topic: topic('topic-A'), activityTick: 0, working: true })
    await flush()

    expect(container.querySelector('.tabbar__pulse')).toBeTruthy()
    expect(visible(container, '.test-overview')).toBe(true)
  })

  it('改动 tab 上是文件数；进话题时已有的改动不算「新」', async () => {
    getTopicWorkSummary.mockResolvedValue({ changed_files: ['a.py', 'b.py'], has_run: true })
    const { container } = mountPanel()
    await flush()

    const count = container.querySelector('.tabbar__count')
    expect(count?.textContent).toBe('2')
    expect(count?.classList.contains('tabbar__count--new')).toBe(false)
  })

  it('一轮跑完多出来的改动才是「新」的，而且不会把人切过去', async () => {
    const { container, rerender } = mountPanel()
    await flush()

    getTopicWorkSummary.mockResolvedValue({ changed_files: ['a.py', 'b.py'], has_run: true })
    await rerender({ topic: topic('topic-A'), activityTick: 0, working: true })
    await rerender({ topic: topic('topic-A'), activityTick: 0, working: false })
    await flush()

    expect(container.querySelector('.tabbar__count')?.classList.contains('tabbar__count--new')).toBe(true)
    expect(visible(container, '.test-overview')).toBe(true)

    // 看过就不再是新的。
    await openTab(container, '改动')
    expect(container.querySelector('.tabbar__count')?.classList.contains('tabbar__count--new')).toBe(false)
  })

  // 规则 3: 打开话题那一刻不算抢占，所以这是面板唯一一次自己选 tab 的机会。
  // 阶段是异步到的（验收卡要先拉回来），所以它到之前 cardPhase 是 undefined 而不是
  // 「没有卡」—— 否则待验收的话题会先停在文档上，再也不动。
  it('待验收的话题开在改动上', async () => {
    const { container, rerender } = mountPanel()
    await flush()
    expect(visible(container, '.test-overview')).toBe(true)

    await rerender({ topic: topic('topic-A'), activityTick: 0, cardPhase: 'pending' })
    await flush()

    expect(visible(container, '.panel-changes')).toBe(true)
  })

  it('芝士正干着的话题开在现场上', async () => {
    const { container, rerender } = mountPanel()
    await flush()
    await rerender({ topic: topic('topic-A'), activityTick: 0, working: true, cardPhase: null })
    await flush()

    expect(visible(container, '.panel-site')).toBe(true)
  })

  it('其余一律开在文档上', async () => {
    const { container, rerender } = mountPanel()
    await flush()
    await rerender({ topic: topic('topic-A'), activityTick: 0, cardPhase: null })
    await flush()

    expect(visible(container, '.test-overview')).toBe(true)
  })

  it('地址点名了 tab 就以地址为准，阶段不许改它', async () => {
    const { container, rerender } = mountPanel('topic-A', { tab: 'doc' })
    await flush()
    await rerender({ topic: topic('topic-A'), activityTick: 0, tab: 'doc', cardPhase: 'pending' })
    await flush()

    expect(visible(container, '.test-overview')).toBe(true)
  })

  it('人已经自己选过了，晚到的阶段不许把他挪走', async () => {
    const { container, rerender } = mountPanel()
    await flush()
    await openTab(container, '现场')

    await rerender({ topic: topic('topic-A'), activityTick: 0, cardPhase: 'pending' })
    await flush()

    expect(visible(container, '.panel-site')).toBe(true)
  })

  it('阶段后来变了也不动——只有打开那一刻算数', async () => {
    const { container, rerender } = mountPanel()
    await flush()
    await rerender({ topic: topic('topic-A'), activityTick: 0, cardPhase: null })
    await flush()

    await rerender({ topic: topic('topic-A'), activityTick: 0, cardPhase: 'pending' })
    await flush()

    expect(visible(container, '.test-overview')).toBe(true)
  })

  // 规则 5: 批注归批注，聊天归聊天。写评论的输入框长在评论区里，不再劫持底部那
  // 个共享输入栏——那个框在评论模式下发的不是消息，唯一的区别只是一颗 chip。
  it('写评论的输入框长在文档的评论区里，发出去的是评论', async () => {
    const { container } = mountPanel()
    await flush()

    expect(container.querySelector('.doc-comments__draft')).toBeNull()
    const write = buttons(container).find((b) => b.getAttribute('title') === '写评论')
    expect(write, '评论区没有「写评论」入口').toBeTruthy()

    await fireEvent.click(write!)
    await flush()

    const box = container.querySelector<HTMLTextAreaElement>('.doc-comments__draft textarea')
    expect(box, '评论区里没有输入框').toBeTruthy()
    await fireEvent.update(box!, '这段读不通')
    await fireEvent.keyDown(box!, { key: 'Enter' })
    await flush()

    // 评论落在这件任务的实况文档上。
    expect(addComment).toHaveBeenCalledWith(TASK, '这段读不通', '')
    // 发完收起来，评论区回到只读的样子。
    expect(container.querySelector('.doc-comments__draft')).toBeNull()
  })

  it('Esc 关掉评论输入框，不发任何东西', async () => {
    const { container } = mountPanel()
    await flush()
    await fireEvent.click(buttons(container).find((b) => b.getAttribute('title') === '写评论')!)
    await flush()

    await fireEvent.keyDown(container.querySelector('.doc-comments__draft textarea')!, { key: 'Escape' })
    await flush()

    expect(container.querySelector('.doc-comments__draft')).toBeNull()
    expect(addComment).not.toHaveBeenCalled()
  })
})

describe('资料库文档在自由区', () => {
  it('地址点名的资料库文档开成一格：页签写它的标题，打开的是那一份', async () => {
    seedRoom(TASK, '任务自己的文档\n')
    seedRoom('lib-doc', '三家都有年付\n')
    const { container } = mountPanel('topic-A', { tab: 'file:doc:lib-doc' })
    await flush()
    expect(tabLabels(container)).toContain('竞品定价对比')
    expect(container.textContent).toContain('三家都有年付')
  })
})
