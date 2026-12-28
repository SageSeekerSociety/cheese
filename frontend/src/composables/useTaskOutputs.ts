// 任务产出那一块的取数：列出 AI 队友摆出来的东西、存进资料库、从模板新建一份。
// 组件只画，读写都在这里（组件不直接碰接口层）。
import type { DocumentTemplate, RoomOutput } from '@/types/roomOutput'

import { ref, watch } from 'vue'

import { listDocumentTemplates, listRoomOutputs, newFromTemplate, saveRoomOutputToLibrary } from '@/api'

export type { DocumentTemplate, RoomOutput }

export function useTaskOutputs(taskId: () => string | null) {
  const outputs = ref<RoomOutput[]>([])
  /** 读到过没有：没读到之前不说「暂无产出」。 */
  const listed = ref(false)
  /** 没读出来的原因；列表已经在了就不说，留着手上这份。 */
  const loadError = ref<string | null>(null)
  const templates = ref<DocumentTemplate[]>([])
  const templatesListed = ref(false)
  const templatesError = ref<string | null>(null)

  const reasonOf = (e: unknown) => (e instanceof Error ? e.message : '')

  async function load() {
    const id = taskId()
    if (!id) return
    try {
      const read = (await listRoomOutputs(id)).data
      if (taskId() !== id) return
      outputs.value = read
      listed.value = true
      loadError.value = null
    } catch (e) {
      if (taskId() === id && !listed.value) loadError.value = reasonOf(e)
    }
  }
  watch(
    taskId,
    () => {
      outputs.value = []
      listed.value = false
      loadError.value = null
      void load()
    },
    { immediate: true }
  )

  /** 存进资料库，答出它在那边叫什么（撞名时会加 `(2)`）。 */
  async function save(path: string): Promise<string | null> {
    const id = taskId()
    if (!id) return null
    return (await saveRoomOutputToLibrary(id, path)).name
  }

  async function loadTemplates() {
    const id = taskId()
    if (!id || templatesListed.value) return
    templatesError.value = null
    try {
      templates.value = (await listDocumentTemplates(id)).data
      templatesListed.value = true
    } catch (e) {
      templatesError.value = reasonOf(e)
    }
  }

  /** 照模板建一份，答出建在哪。 */
  async function create(templateId: string, path: string): Promise<string | null> {
    const id = taskId()
    if (!id) return null
    const made = await newFromTemplate(id, templateId, path)
    await load()
    return made.path
  }

  return { outputs, listed, loadError, templates, templatesListed, templatesError, load, save, loadTemplates, create }
}
