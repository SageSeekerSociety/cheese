import { createEventBus } from '@/events/core'

/** 要评审谁；`stage` 是他最新那一版交的阶段（不分阶段的题没有）。 */
export interface ReviewTarget {
  id: number
  name: string
  stage?: string | null
}

/**
 * 任务模块事件映射类型
 */
export interface TaskEvents {
  // 对话框状态事件
  'edit-dialog-open': boolean // 编辑对话框开关状态
  'verify-dialog-open': boolean // 验证信息对话框开关状态
  'privacy-dialog-open': boolean // 隐私声明对话框开关状态
  'team-selection-dialog-open': boolean // 队伍选择对话框开关状态
  'leave-team-dialog-open': boolean // 退出队伍对话框开关状态
  'start-dialog-open': boolean // 开始做这道题（申请已通过，用这道题新建项目）对话框开关状态

  // 用户操作事件
  'join-clicked': undefined // 点击加入按钮
  'leave-clicked': undefined // 点击离开按钮
  'show-privacy-dialog': undefined // 显示隐私对话框
  'show-privacy': undefined // 直接显示隐私对话框（快捷方式）
  'confirm-privacy': { fromSubmit: boolean } // 确认隐私声明
  'cancel-privacy': undefined // 取消隐私声明
  'privacy-agreed-change': boolean // 隐私同意状态变化
  'set-from-submit': boolean // 设置来自提交状态

  // 业务流程事件
  'verify-form-submit': undefined // 提交验证表单
  'submit-verify': Record<string, any> // 提交验证信息
  'submit-edit': Record<string, any> // 提交编辑信息
  'select-team': number // 选择队伍
  'select-leave-team': number // 选择要离开的队伍
  'leave-team': number // 离开队伍
  'confirm-leave-team': undefined // 确认离开队伍
  'start-confirmed': undefined // 开始做这道题对话框里按了「开始做」
  // 领取、申请、开始做的请求：在路上（确认框的主按钮转圈），或没成的原因（写在确认框里）。
  // 成了由发请求的一方关框。
  'join-state': { busy: boolean; error: string }
  'reload-joined-teams': undefined // 重新加载已加入的队伍
  // 领取者页签：打开某人的逐版评审。`waiting` 是名单上还等着评审的那些人（含他），判完一份接着下一份。
  'review-participant': ReviewTarget & { waiting?: ReviewTarget[] }
  // 谁的领取或提交变了（批准/拒绝领取、改截止、评审、交上一版）：题目页重读我那一份
  // （页头的主操作、我的进度、「我的提交」上的数），领取者页签重读名单。一处改，各处跟着变。
  'participation-changed': undefined
}

// 创建任务模块的事件总线
export const { bus: taskBus, useEventBus: useTaskEventBus } = createEventBus<TaskEvents>()

// 导出事件总线使用Hook
export { useTaskEventBus as useEvents }

// 导出默认事件总线实例
export default taskBus
