// 现场圆点分级 + display-time translation: the platform rule reads the
// structured fields the backend persisted — never guessed from natural
// language.
import { beforeEach, describe, expect, it } from 'vitest'

import { isPlatformEvent, toolLabel, toolPreview } from './toolLabels'

import { setLocale } from '@/i18n'

// 这些词是中文界面上的那一套；测试环境起步是英文。
beforeEach(() => setLocale('zh-CN'))

describe('toolLabel', () => {
  it('translates native tools (incl. the ones that used to leak raw)', () => {
    expect(toolLabel('Glob')).toBe('查找文件')
    expect(toolLabel('Grep')).toBe('搜索内容')
    expect(toolLabel('Agent')).toBe('派出分身')
    expect(toolLabel('Task')).toBe('派出分身')
  })

  it('translates the pi tools, whose names are another set entirely', () => {
    expect(toolLabel('bash')).toBe('执行命令')
    expect(toolLabel('read')).toBe('读取文件')
    expect(toolLabel('edit')).toBe('修改文件')
    expect(toolLabel('grep')).toBe('搜索内容')
  })

  it('translates the platform tools every harness calls by the same name', () => {
    expect(toolLabel('mcp__native__cheese_accept_request')).toBe('提交审阅')
    expect(toolLabel('cheese_doc_set')).toBe('更新文档')
    expect(toolLabel('chat_send')).toBe('发送消息')
    expect(toolLabel('cheese_worktree')).toBe('准备工作目录')
  })

  it('names each verb of an object tool by the action the call carries', () => {
    expect(toolLabel('cheese_task', { action: 'close', conclusion: '不做了' })).toBe('关闭任务')
    expect(toolLabel('cheese_task', { action: 'reopen' })).toBe('重新打开任务')
    expect(toolLabel('mcp__native__cheese_card', { action: 'request', subject: 'fix: x' })).toBe('提交审阅')
    expect(toolLabel('cheese_card', { action: 'decide', ref: 'p/tasks/1/review' })).toBe('处理审阅')
  })

  it('reads a call recorded under a retired name as the action it became', () => {
    expect(toolLabel('cheese_close_task', { conclusion: '不做了' })).toBe('关闭任务')
    expect(toolLabel('cheese_reopen_task', {})).toBe('重新打开任务')
    expect(toolLabel('chat_edit', { message_id: 'm1', content: '改过' })).toBe(
      toolLabel('cheese_chat', { action: 'edit' })
    )
    expect(toolLabel('cheese_doc_get', {})).toBe(toolLabel('cheese_doc', { action: 'get' }))
    expect(toolLabel('cheese_task_state', { state: 'waiting' })).toBe('报任务状态')
    expect(toolLabel('cheese_task', { title: '数据清洗', summary: '口径' })).toBe('创建任务')
    expect(toolLabel('cheese_task_open', { title: '排查' })).toBe('创建任务')
    expect(toolLabel('mcp__native__cheese_describe')).toBe('修改审阅说明')
  })

  it('names an object tool before its action is written', () => {
    expect(toolLabel('cheese_doc', '{"conte')).toBe('处理文档')
    expect(toolLabel('cheese_chat')).toBe('查看对话')
  })

  it('reads the action of a call still being written only once it is written', () => {
    expect(toolLabel('cheese_task', '{"action": "close", "conclu')).toBe('关闭任务')
  })

  it('translates the background jobs, which pi has none of on its own', () => {
    expect(toolLabel('bash_start')).toBe('启动后台任务')
    expect(toolLabel('bash_kill')).toBe('终止后台任务')
  })

  it('strips the MCP prefix of whichever server published the tool', () => {
    // 服务器注册名是 `native`，所以真实行长的就是这个样子。
    expect(toolLabel('mcp__native__update_doc')).toBe('更新文档')
    // 旧拼法仍然认 —— 历史行还躺在库里。
    expect(toolLabel('mcp__cheese__update_doc')).toBe('更新文档')
    expect(toolLabel('FutureTool')).toBe('FutureTool')
  })
})

describe('a memory step', () => {
  // 现场里一次 `cheese_memory` 调用读成「记忆」加上做了什么、动的是哪一条。
  const step = (input: Record<string, unknown>, preview = '') => {
    const part = { name: 'mcp__native__cheese_memory', input, preview }
    return `${toolLabel(part.name, input)} ${toolPreview(part)}`
  }

  it('says what was done to which memory', () => {
    expect(step({ action: 'update', scope: 'team', name: 'release-freeze' }, 'release-freeze')).toBe(
      '记忆 修改 release-freeze'
    )
    expect(step({ action: 'create', scope: 'private', name: 'reply-short' })).toBe('记忆 记下 reply-short')
    expect(step({ action: 'delete', scope: 'team', name: 'draft' })).toBe('记忆 删除 draft')
    expect(step({ action: 'read', scope: 'team', name: 'weekly' })).toBe('记忆 读 weekly')
  })

  it('names which share a list reads, not the raw scope', () => {
    expect(step({ action: 'list', scope: 'team' }, 'team')).toBe('记忆 列出项目共享记忆')
    expect(step({ action: 'list', scope: 'private' }, 'private')).toBe('记忆 列出私人记忆')
  })

  it('shows what the platform put in place of another person’s memory as it is', () => {
    const hidden = '（wang 的 private 记忆，只有本人看得到）'
    expect(toolPreview({ name: 'cheese_memory', input: { action: 'list' }, preview: hidden })).toBe(hidden)
  })

  it('leaves every other tool’s preview alone', () => {
    expect(toolPreview({ name: 'Read', input: { file_path: 'a.md' }, preview: 'a.md' })).toBe('a.md')
  })
})

describe('isPlatformEvent (persisted event blocks)', () => {
  it('trusts the structured meta.platform flag', () => {
    expect(isPlatformEvent({ tool: 'Bash', platform: true }, [])).toBe(true)
    expect(isPlatformEvent({ tool: 'Grep', platform: false }, [])).toBe(false)
  })

  it('falls back to the action: refs tag for pre-meta action cards', () => {
    expect(isPlatformEvent(undefined, ['action:doc'])).toBe(true)
    expect(isPlatformEvent(null, ['some-block-id'])).toBe(false)
  })

  it('stays neutral when neither structured signal exists', () => {
    expect(isPlatformEvent(undefined, undefined)).toBe(false)
    expect(isPlatformEvent(null, [])).toBe(false)
  })
})
