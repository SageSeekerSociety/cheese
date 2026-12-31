// 复制到剪贴板，并说一声成没成。浏览器不让写（没有权限、不是安全上下文）时说「无法复制」。
import { t } from '@/i18n'
import { toast } from '@/lib/toast'

export async function copyText(text: string, done: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text)
    toast(done)
    return true
  } catch {
    toast.error(t('navigation.copy.failed'))
    return false
  }
}

export function copyLink(link: string): Promise<boolean> {
  return copyText(link, t('navigation.copy.linkCopied'))
}
