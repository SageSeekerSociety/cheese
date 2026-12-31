// 资料库 › 项目文件（桌面端）：统一项目文件树 + 第一层正式版直接实时编辑 + 单文件版本恢复 +
// 底部默认收起的项目共享终端（含一键重置环境）。编辑不再创建隐藏任务，也不保留单文件运行按钮。
import { defineComponent, h, ref } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { createVuetify } from 'vuetify'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/vue'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('vuetify', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vuetify')>()),
  useDisplay: () => ({ mdAndUp: ref(true), smAndDown: ref(false), width: ref(1400) }),
}))

const api = vi.hoisted(() => ({
  getProject: vi.fn(),
  listFiles: vi.fn(),
  readFile: vi.fn(),
  writeFile: vi.fn(),
  arrangeProjectFile: vi.fn(),
  restoreProjectFile: vi.fn(),
  listProjectChanges: vi.fn(),
  projectFileBytes: vi.fn(),
  prepareProjectEnvironment: vi.fn(),
  getProjectEnvironmentStatus: vi.fn(),
  resetProjectEnvironment: vi.fn(),
  listProjectTerminals: vi.fn(),
  closeProjectTerminal: vi.fn(),
  createRoomTask: vi.fn(),
}))
vi.mock('@/api', async (importOriginal) => ({ ...(await importOriginal<typeof import('@/api')>()), ...api }))

import { setLocale, t } from '@/i18n'
import { queryClient } from '@/query/client'
import ProjectFiles from '@/views/library/ProjectFiles.vue'

const PROJECT = '5c2d1e0f-1f22-4a33-9c44-0000000000aa'

beforeAll(() => {
  if (!('ResizeObserver' in globalThis)) {
    ;(globalThis as unknown as { ResizeObserver: unknown }).ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  }
  if (!('devicePixelRatio' in globalThis)) {
    Object.defineProperty(globalThis, 'devicePixelRatio', { configurable: true, value: 1 })
  }
  if (!globalThis.visualViewport) {
    Object.defineProperty(globalThis, 'visualViewport', {
      configurable: true,
      value: { width: 1400, height: 900, offsetLeft: 0, offsetTop: 0, addEventListener() {}, removeEventListener() {} },
    })
  }
})

const CodeEditorStub = defineComponent({
  name: 'CodeEditor',
  props: {
    modelValue: { type: String, required: true },
    filename: { type: String, default: '' },
    readonly: { type: Boolean, default: false },
  },
  emits: ['update:modelValue', 'save'],
  setup(props, { emit }) {
    return () =>
      h('textarea', {
        'data-testid': 'project-code-editor',
        'data-filename': props.filename,
        value: props.modelValue,
        readonly: props.readonly,
        onInput: (e: Event) => emit('update:modelValue', (e.target as HTMLTextAreaElement).value),
        onKeydown: (e: KeyboardEvent) => {
          if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') {
            e.preventDefault()
            emit('save')
          }
        },
      })
  },
})

const ProjectTerminalHostStub = defineComponent({
  name: 'ProjectTerminalHost',
  props: {
    terminalId: { type: String, required: true },
    active: { type: Boolean, default: false },
  },
  setup(props) {
    return () =>
      h('div', {
        'data-testid': 'project-terminal-host',
        'data-terminal-id': props.terminalId,
      })
  },
})

afterEach(cleanup)
beforeEach(() => {
  setLocale('zh-CN')
  setActivePinia(createPinia())
  queryClient.clear()
  for (const fn of Object.values(api)) fn.mockReset()
  api.getProject.mockResolvedValue({
    id: PROJECT,
    name: 'Demo',
    my_permissions: ['edit_content'],
    archived_at: null,
  })
  api.listFiles.mockResolvedValue({
    data: [
      { path: 'README.md', bytes: 10 },
      { path: 'src/stack.c', bytes: 20 },
      { path: 'src/queue.c', bytes: 20 },
    ],
    dirs: ['src'],
    source: 'committed',
  })
  api.readFile.mockImplementation(async (_pid: string, path: string) => ({
    path,
    content: path === 'README.md' ? '# Demo\n' : 'int top = 0;\n',
    binary: false,
    too_large: false,
    bytes: 12,
    version: 'sha-v1',
    editable: true,
    source: 'committed',
  }))
  api.writeFile.mockResolvedValue({ path: 'src/stack.c', version: 'sha-v2' })
  api.listProjectChanges.mockResolvedValue([
    {
      sha: 'sha-v2',
      subject: 'Update src/stack.c',
      author: 'alice',
      at: '2026-12-30T08:00:00Z',
      task: null,
    },
    {
      sha: 'sha-v1',
      subject: 'Initial stack',
      author: 'alice',
      at: '2026-12-30T07:00:00Z',
      task: null,
    },
  ])
  api.restoreProjectFile.mockResolvedValue({
    path: 'src/stack.c',
    version: 'sha-v3',
    content: 'int top = 0;\n',
  })
  api.projectFileBytes.mockResolvedValue(new TextEncoder().encode('int top = 0;\n').buffer)
  api.prepareProjectEnvironment.mockResolvedValue({ preparing: true })
  api.getProjectEnvironmentStatus.mockResolvedValue({ machine: null, failed: null })
  api.resetProjectEnvironment.mockResolvedValue({ reset: true, preparing: true })
  api.listProjectTerminals.mockResolvedValue({ terminals: [], refused: null })
  api.closeProjectTerminal.mockResolvedValue({ closed: true })
})

async function mount(opts: { canEdit?: boolean } = {}) {
  api.getProject.mockResolvedValue({
    id: PROJECT,
    name: 'Demo',
    my_permissions: opts.canEdit === false ? [] : ['edit_content'],
    archived_at: null,
  })
  const Empty = defineComponent({ setup: () => () => h('div') })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { name: 'project-library', path: '/p/:projectId/library', component: Empty },
      {
        name: 'project-library-files',
        path: '/p/:projectId/library/files',
        component: ProjectFiles,
        props: (route) => ({ projectId: route.params.projectId }),
      },
      { name: 'workspace-task', path: '/p/:projectId/t/:taskId', component: Empty },
    ],
  })
  await router.push(`/p/${PROJECT}/library/files`)
  const Host = defineComponent({ setup: () => () => h(components.VApp, null, () => h(RouterView)) })
  const view = render(Host, {
    global: {
      plugins: [router, createVuetify({ components, directives })],
      stubs: {
        FileBytesPreview: true,
        CodeEditor: CodeEditorStub,
        ProjectTerminalHost: ProjectTerminalHostStub,
      },
    },
  })
  await screen.findByText('src')
  return { ...view, router }
}

describe('资料库里的项目文件（桌面端两层实时编辑与项目终端）', () => {
  it('直接实时编辑正式版文件并自动保存，不建任务，不显示只读标签与单文件运行按钮', async () => {
    await mount()
    await fireEvent.click(screen.getByText('src'))
    await fireEvent.click(await screen.findByText('stack.c'))

    const editor = (await screen.findByTestId('project-code-editor')) as HTMLTextAreaElement
    await waitFor(() => expect(editor.dataset.filename).toBe('src/stack.c'))
    expect(editor.readOnly).toBe(false)
    // 不显示旧版只读徽标、不显示单文件「运行」按钮、不做多标签栏
    expect(screen.queryByText('只读')).toBeNull()
    expect(screen.queryByRole('button', { name: /运行/ })).toBeNull()
    expect(screen.queryByRole('group', { name: t('work.room.taskFiles.openFiles') })).toBeNull()

    await fireEvent.update(editor, 'int top = 1;\n')
    await fireEvent.keyDown(editor, { key: 's', ctrlKey: true })

    await waitFor(() =>
      expect(api.writeFile).toHaveBeenCalledWith(
        PROJECT,
        'src/stack.c',
        'int top = 1;\n',
        null,
        'sha-v1',
        null,
        'int top = 0;\n'
      )
    )
    expect(api.createRoomTask).not.toHaveBeenCalled()
  })

  it('单文件版本历史支持一键恢复到此版本并更新编辑器内容', async () => {
    const { baseElement } = await mount()
    await fireEvent.click(screen.getByText('src'))
    await fireEvent.click(await screen.findByText('stack.c'))
    await waitFor(() =>
      expect((screen.getByTestId('project-code-editor') as HTMLTextAreaElement).dataset.filename).toBe('src/stack.c')
    )

    // 打开单文件改动记录
    const historyButtons = screen.getAllByRole('button', { name: t('work.library.projectFiles.history') })
    await fireEvent.click(historyButtons[historyButtons.length - 1])

    const restoreBtn = await waitFor(() => {
      const btn = Array.from(baseElement.querySelectorAll('button')).find(
        (b) => b.textContent?.trim() === t('work.library.projectFiles.restore')
      )
      expect(btn).toBeTruthy()
      return btn as HTMLElement
    })
    await fireEvent.click(restoreBtn)

    // 确认弹窗里点恢复
    const confirmBtn = await waitFor(() => {
      const buttons = Array.from(baseElement.querySelectorAll('.v-card-actions button')).filter(
        (b) => b.textContent?.trim() === t('work.library.projectFiles.restore')
      )
      expect(buttons.length).toBeGreaterThan(0)
      return buttons[buttons.length - 1] as HTMLElement
    })
    await fireEvent.click(confirmBtn)

    await waitFor(() => expect(api.restoreProjectFile).toHaveBeenCalledWith(PROJECT, 'src/stack.c', 'sha-v1'))
  })

  it('项目终端默认收起，点「终端」展开并支持「重置环境」与收起', async () => {
    const { baseElement } = await mount()

    // 默认收起：不挂载终端宿主，也不主动拉起容器
    expect(screen.queryByTestId('project-terminal-host')).toBeNull()
    expect(api.prepareProjectEnvironment).not.toHaveBeenCalled()

    // 点击页头「终端」展开
    await fireEvent.click(screen.getByRole('button', { name: t('work.library.projectFiles.terminal') }))
    await waitFor(() => expect(api.prepareProjectEnvironment).toHaveBeenCalledWith(PROJECT))
    await waitFor(() => expect(screen.getByTestId('project-terminal-host')).toBeTruthy())

    // 点击「重置环境」并确认
    await fireEvent.click(screen.getByRole('button', { name: t('work.library.projectFiles.resetEnv') }))
    const confirmReset = await waitFor(() => {
      const btn = Array.from(baseElement.querySelectorAll('.v-card-actions button')).find(
        (b) => b.textContent?.trim() === t('work.library.projectFiles.resetEnvConfirm')
      )
      expect(btn).toBeTruthy()
      return btn as HTMLElement
    })
    await fireEvent.click(confirmReset)
    await waitFor(() => expect(api.resetProjectEnvironment).toHaveBeenCalledWith(PROJECT, true))

    // 收起终端
    await fireEvent.click(screen.getByRole('button', { name: t('work.library.projectFiles.terminalHide') }))
    await waitFor(() => expect(screen.queryByTestId('project-terminal-host')).toBeNull())
  })

  it('无编辑权限的成员只读查看且不显示终端入口', async () => {
    await mount({ canEdit: false })
    const editor = (await screen.findByTestId('project-code-editor')) as HTMLTextAreaElement
    await waitFor(() => expect(editor.readOnly).toBe(true))
    expect(screen.queryByRole('button', { name: t('work.library.projectFiles.terminal') })).toBeNull()
  })
})
