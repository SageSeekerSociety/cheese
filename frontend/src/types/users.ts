export type User = {
  id: number
  username: string
  nickname: string
  avatarId: number
  intro: string
  /** 当前查看者给这个人设的私人称呼；没设过是 null/缺省。只见于本人，不是公开昵称。 */
  remark?: string | null
  question_count: number
  answer_count: number
  has_real_name_info?: boolean
  // Only on the signed-in person's own record: the account has no address of
  // its own yet and must add one.
  emailMissing?: boolean
  // Only on the signed-in person's own record: the account's address, null
  // while it has none of its own.
  email?: string | null
  // Only on the signed-in person's own record: the UI language they picked,
  // null until they have; what their push notifications are written in.
  language?: string | null
  // Only on the signed-in person's own record: the IANA time zone of the
  // browser they last used, null until one reports it; their quiet hours run on it.
  timezone?: string | null
  // Only on the signed-in person's own record: when they finished or skipped the
  // new-user guide (null until then), and what they told it about themselves.
  onboarded_at?: string | null
  work_role?: string | null
  organization?: string | null
}
