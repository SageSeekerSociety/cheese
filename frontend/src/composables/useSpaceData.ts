// 题目板的取数：读一块板、改一块板、管它的分类、管理员和分类话题。
//
// 原先这些动作长在 `stores/space.ts` 里，store 自己 import 接口。搬出来是为了让
// 「读 store」不再等于「会发请求」：页面拿一份假状态就能单独渲染（见
// `docs/manual/dev/scenes.md`）。搬的时候一条行为都没改 —— 发同样的请求、同样的
// 时机、同样的错误处理、同样的缓存，`composables/__tests__/useSpaceData.spec.ts`
// 在搬之前就先钉住了它们。
//
// 判据留在这一层：换板要不要先清空、哪几个动作失败往外抛（调用方要接着决定弹窗关
// 不关）、哪几个自己弹一句话就算了（调用方本来就会自己弹一句更具体的）。状态全部
// 写进 store，这一层自己不持有任何东西。
import type { SpaceAdminRoleType, SpaceTaskTemplate } from '@/types'

import { SpacesApi } from '@/api/spaces'
import { TagsApi } from '@/api/tags'
import { TaskBoardApi } from '@/api/taskBoard'
import { TaskDraftsApi } from '@/api/taskDrafts'
import { t } from '@/i18n'
import { markTasksSeen, tasksSeenAt } from '@/lib/spaceTasksSeen'
import { toast } from '@/lib/toast'
import { useSpaceStore } from '@/stores/space'
import { PatchSpaceCategoryRequestData, PatchSpaceRequestData } from '@/types/apiSpaces'

/** 侧栏新题目数最多数到几道；再多也只写这么多。 */
const NEW_TASKS_COUNTED = 50

export function useSpaceData() {
  const space = useSpaceStore()

  /** 返回读失败的那个错（读成功为 null），和 `fetchCategories` 一样。 */
  const fetchSpace = async (spaceId: number): Promise<unknown | null> => {
    // 换了一块板：新板还没回来之前，页面上不该留着上一块板的正文和分类。
    if (spaceId !== space.currentSpaceId) {
      space.setSpace(null)
      space.setCategories([])
      space.setPendingAuditCount(0)
      space.setMyDraftCount(0)
      space.setNewTaskCount(0)
    }
    space.setCurrentSpaceId(spaceId)

    try {
      const data = await SpacesApi.detail(spaceId, { queryClassificationTopics: true, queryMyRank: true })
      space.setSpace(data.space)
      return null
    } catch (error) {
      console.error('获取题目板信息失败:', error)
      toast.error(t('spaces.detail.data.loadFailed'))
      return error
    }
  }

  /** 读一遍待审核的题目数：用审核队列同一个列表接口，只要总数。 */
  const fetchPendingAuditCount = async () => {
    const spaceId = space.currentSpaceId
    if (!spaceId) return
    try {
      const data = await TaskBoardApi.list({
        space: spaceId,
        approved: 'NONE',
        pageSize: 1,
        sort_by: 'createdAt',
        sort_order: 'asc',
      })
      if (spaceId === space.currentSpaceId) space.setPendingAuditCount(data.page.total ?? 0)
    } catch (error) {
      console.error('fetch pending audit count failed', error)
    }
  }

  /** 侧栏「我的草稿」旁边的数。读不到就当没有，不打扰。 */
  const fetchMyDraftCount = async () => {
    const spaceId = space.currentSpaceId
    if (!spaceId) return
    try {
      const drafts = await TaskDraftsApi.list(spaceId)
      if (spaceId === space.currentSpaceId) space.setMyDraftCount(drafts.length)
    } catch {
      if (spaceId === space.currentSpaceId) space.setMyDraftCount(0)
    }
  }

  /** 上次打开题目列表之后新发布了几道（最多数到一页）。从没打开过就从现在算起。 */
  const fetchNewTaskCount = async () => {
    const spaceId = space.currentSpaceId
    if (!spaceId) return
    const seen = tasksSeenAt(spaceId)
    if (seen === null) {
      markTasksSeen(spaceId)
      space.setNewTaskCount(0)
      return
    }
    try {
      const data = await TaskBoardApi.list({
        space: spaceId,
        approved: 'APPROVED',
        pageSize: NEW_TASKS_COUNTED,
        sort_by: 'publishedAt',
        sort_order: 'desc',
      })
      const fresh = data.tasks.filter((task) => (task.publishedAt ?? task.createdAt) > seen).length
      if (spaceId === space.currentSpaceId) space.setNewTaskCount(fresh)
    } catch {
      // 数不出来就不显示。
    }
  }

  const updateSpace = async (spaceId: number, data: PatchSpaceRequestData, showToast = true) => {
    try {
      const response = await SpacesApi.update(spaceId, data)
      // 等的时候去了另一个空间：不把人看着的那个换掉。
      if (!space.currentSpaceId || space.currentSpaceId === spaceId) space.setSpace(response.space)
      if (showToast) {
        toast.success(t('spaces.detail.data.updateSuccess'))
      }
    } catch (error) {
      console.error('更新题目板信息失败:', error)
      if (showToast) {
        toast.error(t('spaces.detail.data.updateFailed'))
      }
      throw error
    }
  }

  const updateTemplates = async (newTemplates: SpaceTaskTemplate[]) => {
    if (!space.currentSpace) return

    try {
      await updateSpace(space.currentSpace.id, { taskTemplates: JSON.stringify(newTemplates) }, false)
    } catch (error) {
      console.error('更新模板失败:', error)
      toast.error(t('spaces.detail.data.templatesFailed'))
      throw error
    }
  }

  const deleteTemplate = async (index: number) => {
    const newTemplates = [...space.templates]
    newTemplates.splice(index, 1)
    await updateTemplates(newTemplates)
  }

  const updateClassificationTopics = async (topicIds: number[], spaceId = space.currentSpace?.id) => {
    if (!spaceId) return

    try {
      await updateSpace(spaceId, { classificationTopics: topicIds }, false)
    } catch (error) {
      console.error('更新分类话题失败:', error)
      toast.error(t('spaces.detail.data.classificationTopicsFailed'))
      throw error
    }
  }

  const addClassificationTopic = async (topicId: number) => {
    const updatedTopicIds = [...space.classificationTopics.map((topic) => topic.id), topicId]
    await updateClassificationTopics(updatedTopicIds)
  }

  const addClassificationTopics = async (topicIds: number[]) => {
    const updatedTopicIds = [...space.classificationTopics.map((topic) => topic.id), ...topicIds]
    await updateClassificationTopics(updatedTopicIds)
  }

  /** 交回一个「放回去」：放回的是移除时的那个空间，人这时可能已经去了另一个。 */
  const deleteClassificationTopic = async (topicId: number) => {
    const spaceId = space.currentSpace?.id
    const left = space.classificationTopics.map((topic) => topic.id).filter((id) => id !== topicId)
    await updateClassificationTopics(left, spaceId)
    return async () => {
      if (!spaceId) return
      const now =
        space.currentSpace?.id === spaceId
          ? space.classificationTopics
          : (await SpacesApi.detail(spaceId, { queryClassificationTopics: true })).space.classificationTopics ?? []
      await updateClassificationTopics([...now.map((topic) => topic.id), topicId], spaceId)
    }
  }

  // Domain groups
  // 返回读失败的那个错（读成功为 null），和 `fetchCategories` 一样：管理页要画读失败。
  const fetchDomainGroups = async (spaceId?: number): Promise<unknown | null> => {
    const id = spaceId ?? space.currentSpaceId
    if (!id) return null
    try {
      const data = await SpacesApi.listDomainGroups(id)
      space.setDomainGroups(data.groups ?? [])
      return null
    } catch (error) {
      console.error('获取域名组失败:', error)
      return error
    }
  }

  // Topics the space uses to classify its tasks: the search and the "create a new
  // one" behind the topic selector. They live here so a page container can hand
  // them to a props-only selector without importing the network layer itself
  // (scene rules, docs/manual/dev/scenes.md).
  const searchTopics = async (query: string) => (await TagsApi.search(query)).topics
  const createTopic = async (name: string) => (await TagsApi.create(name)).id

  // Categories related methods
  // 返回读失败的那个错（读成功为 null）：调用方要能在列表区用错误态替换掉「暂无
  // 分类」——光弹一条 toast 分不出「读失败」和「本来就没有」。行为一字未改，只是把
  // 原本吞掉的错多交出去一份。
  // 归档的一起读：分类管理页要列，别处各自滤掉。全站共用这一份名单，若有的读归档、有的不读，
  // 后到的那次会把管理页上归档的分类抹掉，也就没处恢复了。
  const fetchCategories = async (): Promise<unknown | null> => {
    if (!space.currentSpaceId) return null

    space.setLoadingCategories(true)
    try {
      const data = await SpacesApi.listCategories(space.currentSpaceId, { includeArchived: true })
      space.setCategories(data.categories)
      return null
    } catch (error) {
      console.error('获取分类失败:', error)
      toast.error(t('spaces.detail.manageCategories.loadFailed'))
      return error
    } finally {
      space.setLoadingCategories(false)
    }
  }

  const createCategory = async (
    name: string,
    description?: string | null,
    displayOrder?: number,
    defaultRole?: string
  ) => {
    if (!space.currentSpaceId) return

    try {
      await SpacesApi.createCategory(space.currentSpaceId, {
        name,
        description,
        displayOrder,
        // 没指定就不带这个键（`undefined` 与「省略」同义，但显式省掉更清楚）。
        ...(defaultRole !== undefined ? { defaultRole } : {}),
      })
      await fetchCategories()
      toast.success(t('spaces.detail.manageCategories.createSuccess'))
    } catch (error) {
      console.error('创建分类失败:', error)
      toast.error(t('spaces.detail.manageCategories.createFailed'))
      throw error
    }
  }

  const updateCategory = async (categoryId: number, data: PatchSpaceCategoryRequestData) => {
    if (!space.currentSpaceId) return

    try {
      await SpacesApi.updateCategory(space.currentSpaceId, categoryId, data)
      await fetchCategories()
      toast.success(t('spaces.detail.manageCategories.updateSuccess'))
    } catch (error) {
      console.error('更新分类失败:', error)
      toast.error(t('spaces.detail.manageCategories.updateFailed'))
      throw error
    }
  }

  const deleteCategory = async (categoryId: number) => {
    if (!space.currentSpaceId) return

    try {
      await SpacesApi.deleteCategory(space.currentSpaceId, categoryId)
      await fetchCategories()
      toast.success(t('spaces.detail.manageCategories.deleteSuccess'))
    } catch (error) {
      console.error('删除分类失败:', error)
      toast.error(t('spaces.detail.manageCategories.deleteFailed'))
      throw error
    }
  }

  const archiveCategory = async (categoryId: number) => {
    const spaceId = space.currentSpaceId
    if (!spaceId) return

    try {
      await SpacesApi.archiveCategory(spaceId, categoryId)
      await fetchCategories()
      toast.success(t('spaces.detail.manageCategories.archiveSuccess'), {
        action: {
          label: t('spaces.detail.manageCategories.undo'),
          onClick: () => void unarchiveCategory(categoryId, spaceId).catch(() => undefined),
        },
      })
    } catch (error) {
      console.error('归档分类失败:', error)
      toast.error(t('spaces.detail.manageCategories.archiveFailed'))
      throw error
    }
  }

  /** `spaceId`：分类所在的空间。点「撤销」时人可能已经去了另一个空间。 */
  const unarchiveCategory = async (categoryId: number, spaceId = space.currentSpaceId) => {
    if (!spaceId) return

    try {
      await SpacesApi.unarchiveCategory(spaceId, categoryId)
      await fetchCategories()
      toast.success(t('spaces.detail.manageCategories.unarchiveSuccess'))
    } catch (error) {
      console.error('恢复分类失败:', error)
      toast.error(t('spaces.detail.manageCategories.unarchiveFailed'))
      throw error
    }
  }

  const setDefaultCategory = async (categoryId: number) => {
    if (!space.currentSpaceId || !space.currentSpace) return

    try {
      await updateSpace(space.currentSpace.id, { defaultCategoryId: categoryId }, false)
      toast.success(t('spaces.detail.manageCategories.setDefaultSuccess'))
    } catch (error) {
      console.error('设置默认分类失败:', error)
      toast.error(t('spaces.detail.manageCategories.setDefaultFailed'))
      throw error
    }
  }

  // 管理员相关方法
  const addAdmin = async (userId: number, role: SpaceAdminRoleType) => {
    if (!space.currentSpaceId) return

    try {
      const data = await SpacesApi.addAdmin(space.currentSpaceId, { userId, role })
      space.setSpace(data.space)
      toast.success(t('spaces.detail.data.adminAddSuccess'))
    } catch (error) {
      console.error('添加管理员失败:', error)
      toast.error(t('spaces.detail.data.adminAddFailed'))
      throw error
    }
  }

  const updateAdmin = async (userId: number, role: SpaceAdminRoleType) => {
    if (!space.currentSpaceId) return

    try {
      const data = await SpacesApi.updateAdmin(space.currentSpaceId, userId, { role })
      space.setSpace(data.space)
      toast.success(t('spaces.detail.data.adminRoleSuccess'))
    } catch (error) {
      console.error('更新管理员角色失败:', error)
      toast.error(t('spaces.detail.data.adminRoleFailed'))
      throw error
    }
  }

  const removeAdmin = async (userId: number) => {
    if (!space.currentSpaceId) return

    try {
      await SpacesApi.removeAdmin(space.currentSpaceId, userId)
      // 重新获取空间信息以更新管理员列表
      await fetchSpace(space.currentSpaceId)
      toast.success(t('spaces.detail.data.adminRemoveSuccess'))
    } catch (error) {
      console.error('移除管理员失败:', error)
      toast.error(t('spaces.detail.data.adminRemoveFailed'))
      throw error
    }
  }

  return {
    fetchPendingAuditCount,
    fetchMyDraftCount,
    fetchNewTaskCount,
    fetchSpace,
    updateSpace,
    updateTemplates,
    deleteTemplate,
    updateClassificationTopics,
    addClassificationTopic,
    addClassificationTopics,
    deleteClassificationTopic,
    fetchDomainGroups,
    searchTopics,
    createTopic,
    fetchCategories,
    createCategory,
    updateCategory,
    deleteCategory,
    archiveCategory,
    unarchiveCategory,
    setDefaultCategory,
    addAdmin,
    updateAdmin,
    removeAdmin,
  }
}
