import type { LocationQuery } from 'vue-router'

export type ListQuery = LocationQuery

/** 列表的范围：全部、我参与的、我发布的。地址里 `filter` 缺省即全部。 */
export type TaskScope = 'all' | 'participating' | 'publishing'

export type TaskSortKey = 'latestPublished' | 'latestUpdated' | 'nearestDeadline'

/** 列表写在地址里的筛选。去题目页时带着它们，回来时列表还是原来那样。 */
const LIST_QUERY = ['category', 'filter', 'pending', 'q', 'topics', 'sort']
export const listQueryOf = (query: LocationQuery): ListQuery =>
  Object.fromEntries(Object.entries(query).filter(([key]) => LIST_QUERY.includes(key)))
