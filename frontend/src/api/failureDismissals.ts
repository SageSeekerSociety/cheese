// 顶部红色「已停止」行上点过 × 的那几次失败（后端 `routes/failure_dismissals.py`）。
//
// 按「这个人 + 那条失败记录」存在服务器上：换设备、清浏览器数据都不再出现。
// 同一位队友之后再失败是新的一条失败记录，照常显示。
import { request } from './http'

/** 我在这段对话里关掉过的失败记录 id，最近关的在前。 */
export function getFailureDismissals(conversationId: string): Promise<{ block_ids: string[] }> {
  return request<{ block_ids: string[] }>(`/topics/${encodeURIComponent(conversationId)}/failure-dismissals`)
}

/** 关掉这一次失败。返回关完之后我在这段对话里关掉过的全部。 */
export function dismissFailureRow(conversationId: string, blockId: string): Promise<{ block_ids: string[] }> {
  return request<{ block_ids: string[] }>(`/topics/${encodeURIComponent(conversationId)}/failure-dismissals`, {
    method: 'POST',
    body: JSON.stringify({ block_id: blockId }),
  })
}
