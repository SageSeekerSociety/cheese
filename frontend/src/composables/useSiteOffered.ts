import { computed } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { getProjectSite } from '@/api'
import { queryClient } from '@/query/client'
import { keys } from '@/query/keys'

/**
 * 这个项目有没有网站可说：发布过，或者我现在就能发布一个。没有的话，项目总览上也没有
 * 「网站」那一块（`PublishedSite` 的 `shown`，同一条），给个入口只会把人带到什么都没有的地方。
 * `projectId` 给 null 时不问。
 */
export function useSiteOffered(projectId: () => string | null) {
  const read = useQuery(
    computed(() => {
      const id = projectId()
      return { queryKey: keys.projectSite(id ?? ''), queryFn: () => getProjectSite(id ?? ''), enabled: !!id }
    }),
    queryClient
  )
  return computed(() => {
    const info = read.data.value
    return !!info && (!!info.site || (info.can_publish && info.candidates.length > 0))
  })
}
