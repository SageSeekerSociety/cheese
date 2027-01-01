// 资料库里的「项目文件」：项目正式版文件、直接读写与版本恢复，以及项目级共享环境与终端。
import type { ProjectChange } from '../cx_types'
import type { FileArrangement, TaskMachinePrepare, TaskMachineStatus } from './taskMachine'
import type { TaskTerminals } from './taskTerminals'

import { t } from '../i18n'

import { ApiError, authHeaders, request } from './http'
import { workspaceFileRawUrl } from './workPanel'

/** 项目的改动记录，新的在前；给了 `path` 就只要改过这一份的那几次。项目还没有提交时是 404。 */
export async function listProjectChanges(
  projectId: string,
  opts: { path?: string; limit?: number } = {}
): Promise<ProjectChange[]> {
  const params = new URLSearchParams()
  if (opts.path) params.set('path', opts.path)
  if (opts.limit) params.set('limit', String(opts.limit))
  const query = params.toString()
  const out = await request<{ commits: ProjectChange[] }>(
    `/projects/${encodeURIComponent(projectId)}/history${query ? `?${query}` : ''}`
  )
  return out.commits
}

/** 项目正式版里一份文件的字节（给二进制 / Markdown 预览）。 */
export async function projectFileBytes(
  projectId: string,
  path: string,
  source: 'live' | 'committed' = 'live'
): Promise<ArrayBuffer> {
  const response = await fetch(workspaceFileRawUrl(projectId, path, undefined, null, source), {
    headers: authHeaders(),
  })
  if (response.ok) return response.arrayBuffer()
  let message = ''
  try {
    message = String((await response.json())?.message || '')
  } catch {
    // 不是 JSON：只剩状态码可说。
  }
  throw new ApiError(response.status, message || t('files.library.readFailed', { status: response.status }))
}

/** 在项目正式版中新建文件/文件夹、重命名或删除。 */
export function arrangeProjectFile(projectId: string, change: FileArrangement): Promise<{ path: string }> {
  return request<{ path: string }>(`/projects/${encodeURIComponent(projectId)}/file/arrange`, {
    method: 'POST',
    body: JSON.stringify(change),
  })
}

export interface ProjectFileRestored {
  path: string
  version: string
  content: string | null
  commit: string
}

/** 将项目正式版中的某份文件恢复到指定历史提交的版本（生成新提交，不改写历史）。 */
export function restoreProjectFile(projectId: string, path: string, sha: string): Promise<ProjectFileRestored> {
  return request<ProjectFileRestored>(`/projects/${encodeURIComponent(projectId)}/file/restore`, {
    method: 'POST',
    body: JSON.stringify({ path, sha }),
  })
}

/** 启动项目级共享容器与正式版工作区。 */
export function prepareProjectEnvironment(projectId: string): Promise<TaskMachinePrepare> {
  return request<TaskMachinePrepare>(`/projects/${encodeURIComponent(projectId)}/environment/prepare`, {
    method: 'POST',
  })
}

/** 查询项目级共享容器准备进度。 */
export function getProjectEnvironmentStatus(projectId: string): Promise<TaskMachineStatus> {
  return request<TaskMachineStatus>(`/projects/${encodeURIComponent(projectId)}/environment/status`)
}

/** 一键重置项目级共享容器，清理临时依赖和编译产物，保留已保存的项目文件。 */
export function resetProjectEnvironment(
  projectId: string,
  restart = true
): Promise<{ reset: boolean; preparing: boolean }> {
  return request<{ reset: boolean; preparing: boolean }>(
    `/projects/${encodeURIComponent(projectId)}/environment/reset`,
    {
      method: 'POST',
      body: JSON.stringify({ restart }),
    }
  )
}

/** 列出当前用户在项目共享容器里打开的独立终端 shell。 */
export function listProjectTerminals(projectId: string): Promise<TaskTerminals> {
  return request<TaskTerminals>(`/projects/${encodeURIComponent(projectId)}/terminals`)
}

/** 关闭当前用户在项目共享容器里的一个终端 shell。 */
export function closeProjectTerminal(projectId: string, terminalId: string): Promise<{ closed: boolean }> {
  return request<{ closed: boolean }>(
    `/projects/${encodeURIComponent(projectId)}/terminals/${encodeURIComponent(terminalId)}`,
    { method: 'DELETE' }
  )
}
