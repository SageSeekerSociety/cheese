<script setup lang="ts">
import type { SpaceApplication } from '@/types'

import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'

import AdminSpacesPageView from './AdminSpacesPageView.vue'

import { axiosErrorMessage } from '@/api/axiosHttp'
import { SpacesApi } from '@/api/spaces'
import { toast } from '@/lib/toast'

// 管理后台的「空间申请」（`/admin/spaces`）：待平台管理员过目的开版申请，和把已有空间
// 设为开放空间的申请（`kind: 'open'`）。
// 取数与写在这一半，画法在 `AdminSpacesPageView.vue`。
//
// 这一版换的是**壳**（做法不变）：
//
//   1. 页头与状态筛选改用后台共用的 `AdminPage` + `AdminTabs`（原来是一个
//      `v-select` 撑满整行 —— 三个选项的筛选器占 1070px，是「控件在替内容占地方」）。
//   2. 从 `v-card` 一卡一条改成**紧凑列表**：一页十几条时，卡与卡之间的空隙比正文还高。
//   3. `intro` 与 `description` 一起画时常常是同一句话（建版时同一次填的），所以
//      `blurb()` 只画一遍，两句不一样时才两句都画。
//   4. 空 / 读失败改用 `BaseEmptyState`（原来是一句裸文字），读失败还带重试。
//   5. 分页的「还有没有下一页」改成**多要一条**：后台这条路由既不给总数也不给
//      `has_more`（`{"items": [...]}` 就是全部），所以每次要 51 条，回来超过 50 条
//      就说明后面还有。原来那句 `items.length < 50` 在「正好五十条」时会把下一页
//      灰掉 —— 而那一页可能恰好还有一条。
defineOptions({ name: 'AdminSpacesPage' })

/** 一页五十条。多要的那一条只用来判断「后面还有」，不画出来。 */
const PAGE = 50

const { t } = useI18n()
const route = useRoute()
const router = useRouter()

const STATUSES = ['PENDING', 'APPROVED', 'REJECTED']
/** 看的是哪一堆、第几页，都写在地址里（同反馈队列的栏位）：点进一个空间再返回、刷新，都
 *  还停在这里。待审核、第一页是默认，不写。 */
const status = ref(STATUSES.includes(String(route.query.status)) ? String(route.query.status) : 'PENDING')
const items = ref<SpaceApplication[]>([])
const loading = ref(false)
/** 读这一页失败时是**服务端原话**（原话取不到就空串）；`null` 表示没失败。
 *  它说的是「这一页没读到」，所以画在列表自己的位置上（不是页顶横幅）。
 *  失败与否和原话是两件事：原话为空时仍要给出错态，不能落进「暂无申请」那个空态。 */
const loadError = ref<string | null>(null)
/** 驳回没成时写在框里的原因。通过没成走提示：按的那一行可能离页顶很远。 */
const writeError = ref('')
const offset = ref((Math.max(1, Math.floor(Number(route.query.page)) || 1) - 1) * PAGE)
const hasMore = ref(false)
const selected = ref<SpaceApplication | null>(null)
const reason = ref('')
/** 正在交审核结果的那个空间的 id。 */
const savingId = ref<number | null>(null)

async function load() {
  loading.value = true
  loadError.value = null
  try {
    // 多要一条：见文件开头第 5 条。多的那一条只决定下一页按钮亮不亮。
    const { items: rows } = await SpacesApi.reviews(status.value, offset.value, PAGE + 1)
    hasMore.value = rows.length > PAGE
    items.value = hasMore.value ? rows.slice(0, PAGE) : rows
  } catch (e) {
    // 原话存下来作说明行，不用「加载失败，请重试。」这种固定话把原因吞掉。
    loadError.value = e instanceof Error && e.message ? e.message : ''
    items.value = []
    hasMore.value = false
  } finally {
    loading.value = false
  }
}

function changeStatus(next: string) {
  if (status.value === next) return
  status.value = next
  offset.value = 0
  syncAddress()
  void load()
}

function syncAddress() {
  const query = { ...route.query }
  delete query.status
  delete query.page
  if (status.value !== 'PENDING') query.status = status.value
  if (offset.value) query.page = String(offset.value / PAGE + 1)
  void router.replace({ query })
}

function page(delta: number) {
  offset.value = Math.max(0, offset.value + delta)
  syncAddress()
  void load()
}

function reject(item: SpaceApplication) {
  writeError.value = ''
  selected.value = item
  reason.value = ''
}

async function decide(item: SpaceApplication, approved: boolean) {
  if (savingId.value !== null || (!approved && !reason.value.trim())) return
  savingId.value = item.id
  writeError.value = ''
  try {
    // 两种申请都按空间审：一个空间同时至多有一件待审的事（新建，或设为开放空间）。
    // 开放申请带上这一行显示的范围：所有者可能在那之后改过，那时服务端拒绝，刷新再审。
    if (item.kind === 'open') {
      await SpacesApi.review(item.id, approved, reason.value.trim(), item.openScope ?? [])
    } else {
      await SpacesApi.review(item.id, approved, reason.value.trim())
    }
    selected.value = null
    reason.value = ''
    await load()
    // 最后一页审空了，退回前一页，不停在一句「暂无申请」上。
    if (loadError.value === null && !items.value.length && offset.value) page(-PAGE)
  } catch (e) {
    const why = axiosErrorMessage(e, t('spaces.review.actionFailed'))
    // 框里的错误留在框里（驳回时）：关掉框等于把刚写的理由和「为什么退回」一起丢掉。
    if (approved) toast.error(why)
    else writeError.value = why
  } finally {
    savingId.value = null
  }
}

onMounted(load)
</script>

<template>
  <AdminSpacesPageView
    v-model:selected="selected"
    v-model:reason="reason"
    :status="status"
    :items="items"
    :loading="loading"
    :load-error="loadError"
    :offset="offset"
    :has-more="hasMore"
    :saving-id="savingId"
    :write-error="writeError"
    :page-size="PAGE"
    @refresh="load"
    @retry="load"
    @change-status="changeStatus"
    @page="page"
    @approve="decide($event, true)"
    @reject="reject"
    @submit-reject="selected && decide(selected, false)"
  />
</template>
