/** A comment on lines of a task's changes (`backend/app/domain/review/comments.py`).
 *
 * `line_start`/`line_end` number the lines in the version it was written on.
 * `current_line` is where those lines start in the version now under review:
 * the same for a draft, wherever the text moved to for a sent comment, null when
 * the lines are gone. */
export interface ReviewComment {
  id: string
  author: string
  path: string
  line_start: number
  line_end: number
  line_text: string
  /** Where it points in the file's own terms: `L12-L14`, `p3` (a page), `s2`
   *  (a slide) or `汇总!C5` (a cell). See `lib/reviewPlace.ts`. */
  place: string
  current_line: number | null
  body: string
  /** A 修改建议: what the lines should read instead. */
  suggestion: string | null
  /** A reply sits under the sent comment it answers. */
  parent_id: string | null
  state: 'draft' | 'sent'
  card_id: string | null
  sent_at: string | null
  outcome: 'handled' | 'not_handled' | null
  outcome_note: string | null
  created_at: string
}

/** What writing a comment sends. A reply names its parent and takes its place. */
export interface ReviewCommentDraft {
  path: string
  line_start: number
  line_end: number
  line_text: string
  /** For a Word document, deck or workbook: `p3`, `s2` or `汇总!C5`. */
  place?: string
  body: string
  suggestion: string | null
  parent_id?: string | null
}

/** A region of a merged save: text both sides agree on, or a conflict to pick. */
export type MergeRegion =
  | { kind: 'same'; text: string }
  | { kind: 'conflict'; base: string; mine: string; theirs: string }

/** A 409 from a save whose edits overlapped someone else's. */
export interface MergeConflict {
  regions: MergeRegion[]
  /** The version to save over, and the text it names. */
  version: string
  base: string
}

/** What the 改动 list needs to draw a task's comments. */
export interface DiffReview {
  /** The comments to show: the viewer's drafts and the last round's. */
  comments: ReviewComment[]
  /** The task awaits review, so comments can be written. */
  writable: boolean
  me: string
  busy: boolean
  agentName: string
}

/** What writing, editing or deleting a comment comes back with: null once the
 *  server took it, otherwise the reason it did not, to show where it was written. */
export type ReviewWriteResult = Promise<string | null>

/** The lines a comment being written is about. */
export interface ComposingAt {
  path: string
  start: number
  end: number
  text: string
}

/** The 改动 tab's comments: what to draw, and what writing one does. */
export interface ReviewBundle extends DiffReview {
  /** The task: what is half written is kept per task. Left out, it is not kept. */
  scope?: string | null
  add: (draft: ReviewCommentDraft) => ReviewWriteResult
  edit: (id: string, body: string, suggestion: string | null) => ReviewWriteResult
  remove: (id: string) => ReviewWriteResult
}

/** A run of words in a rewritten paragraph or slide. */
export interface ComparePiece {
  op: 'equal' | 'delete' | 'insert'
  text: string
}

/** One paragraph (Word) or slide (deck) of a comparison, numbered on each side. */
export interface CompareRow {
  op: 'same' | 'changed' | 'added' | 'removed'
  before: number | null
  after: number | null
  text?: string
  title?: string
  pieces?: ComparePiece[]
}

export interface CompareCell {
  address: string
  before: string
  after: string
  before_formula: string | null
  after_formula: string | null
  /** The formula changed, rather than only the value it computes. */
  formula: boolean
}

export interface CompareSheet {
  name: string
  status: 'same' | 'changed' | 'added' | 'removed'
  cells: CompareCell[]
  truncated?: boolean
}

/** Two versions of an Office file (`backend/app/domain/documents/compare.py`). */
export interface OfficeComparison {
  kind: 'word' | 'sheet' | 'slide'
  new_file: boolean
  identical: boolean
  changed: number
  rows?: CompareRow[]
  truncated?: boolean
  /** Word: paragraphs whose words stayed while their formatting changed. */
  formatting?: { after: number; text: string }[]
  sheets?: CompareSheet[]
  slides?: CompareRow[]
  /** In 改动 only: read against what was sent back, or what the task started from. */
  against?: 'returned' | 'taken'
}
