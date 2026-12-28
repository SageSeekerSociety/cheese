// 一次放进来好几份：有一份传不上，其余的照样放进去，并说清是哪一份、为什么。
import { ref } from 'vue'
import { beforeEach, expect, it, vi } from 'vitest'

const upload = vi.hoisted(() => vi.fn())
vi.mock('../lib/libraryApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/libraryApi')>()),
  uploadLibraryFile: upload,
}))
const sonner = vi.hoisted(() => Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }))
vi.mock('vuetify-sonner', () => ({ toast: sonner }))

import { useLibraryTransfers } from './useLibraryTransfers'

import { setLocale } from '@/i18n'

beforeEach(() => setLocale('zh-CN'))

it('one file that fails does not stop the ones after it, and is named with its reason', async () => {
  const stored: string[] = []
  upload.mockImplementation(async (_shelf: unknown, file: File) => {
    if (file.name === 'b.pdf') throw new Error('文件太大')
    stored.push(file.name)
  })
  const error = ref('')
  const { upload: put } = useLibraryTransfers({
    shelf: () => ({ kind: 'project', id: 'p' }) as never,
    dir: () => '',
    reset: () => {},
    drop: () => {},
    opened: () => '',
    close: () => {},
    changed: () => {},
    error,
  })
  await put(['a.pdf', 'b.pdf', 'c.pdf'].map((name) => new File(['x'], name)))
  expect(stored).toEqual(['a.pdf', 'c.pdf'])
  expect(error.value).toContain('b.pdf')
  expect(error.value).toContain('文件太大')
  expect(error.value).not.toContain('a.pdf')
})

it("a file that could not reach the server is explained in the reader's language, not the browser's", async () => {
  upload.mockRejectedValue(new TypeError('Failed to fetch'))
  const error = ref('')
  const { upload: put } = useLibraryTransfers({
    shelf: () => ({ kind: 'project', id: 'p' }) as never,
    dir: () => '',
    reset: () => {},
    drop: () => {},
    opened: () => '',
    close: () => {},
    changed: () => {},
    error,
  })
  await put([new File(['x'], 'a.pdf')])
  expect(error.value).toContain('a.pdf')
  expect(error.value).toContain('网络')
  expect(error.value).not.toContain('Failed to fetch')
})
