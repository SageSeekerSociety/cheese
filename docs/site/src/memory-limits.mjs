// `index.render_index` and `files.breach` from `backend/app/domain/memory/`,
// in the language the browser speaks.
//
// The limits themselves are not written here — build.mjs reads them out of the
// code (docs/site/gen/memory_limits.py) and hands them over as data, so the page
// cannot show a 200-line budget the code no longer has. This module only does
// the arithmetic, and build.mjs runs a set of samples through both this port and
// the real Python and fails the build if any answer differs.

const enc = new TextEncoder()
const bytes = (s) => enc.encode(s).length

// `index.truncation_note`: the line the injected index ends with when the
// budget cut it.
export const truncationNote = (total, kept, scope) =>
  `共 ${total} 条记忆，因达到注入上限仅展示最近更新的 ${kept} 条；其余 ${total - kept} 条可用 cheese_memory(action=list, scope=${scope}, cursor=...) 分页查看`

// The injection budget for `rows` memories whose index lines all take
// `lineBytes` bytes (newline not counted). Within budget the whole index goes
// in; over it, the newest memories that fit go in and the note says how many
// were left out — the note and every newline count against the bytes too.
// Mirrors `index.render_index`.
export function renderIndex(limits, rows, lineBytes) {
  const line = Math.max(lineBytes, limits.lineOverhead) + 1
  if (rows <= limits.INDEX_MAX_LINES && rows * line <= limits.INDEX_MAX_BYTES) {
    return { keptLines: rows, keptBytes: rows * line, truncated: false, rows }
  }
  let kept = 0
  let used = 0
  while (kept < rows) {
    const note = bytes(truncationNote(rows, kept + 1, limits.scope)) + 1
    if (kept + 1 > limits.INDEX_MAX_LINES - 1 || used + line + note > limits.INDEX_MAX_BYTES) break
    kept += 1
    used += line
  }
  return { keptLines: kept, keptBytes: used + bytes(truncationNote(rows, kept, limits.scope)) + 1, truncated: true, rows }
}

// Which single-entry limit refuses one memory, sized in characters; null when
// it is written. `isNew`: a create — the name limit only binds new names, a
// longer one written earlier can still be changed and deleted. Mirrors
// `files.breach` (checked in the same order).
export function breach(limits, { name, description, body, talk, isNew }) {
  if (name < 1 || name > limits.NAME_WIDTH) return 'name'
  if (isNew && name > limits.NAME_MAX) return 'name'
  if (description < 1) return 'description'
  if (description > limits.DESCRIPTION_MAX) return 'description'
  if (body < 1) return 'body'
  if (body > (talk ? limits.TALK_BODY_MAX : limits.BODY_MAX)) return 'body'
  return null
}
