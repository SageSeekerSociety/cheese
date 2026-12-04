// The memory-limit demo (fence `demo-memory`): drag a scope's size and one new
// memory's lengths, and watch which limit fires.
//
// Two different kinds of limit are drawn at once, because on this page they do
// different things: the injection budget (how much of a scope's rendered index
// reaches the model — never a refusal) and the single-entry limits on a name,
// a description and a body (a refusal, nothing written). The numbers come from
// the build (gen/memory_limits.py reads them out of `backend/app/domain/memory/`);
// this file only moves sliders and prints what memory-limits.mjs computes — the
// same port build.mjs checks against the real Python.
import { renderIndex, breach } from './memory-limits.mjs'

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c])
const kb = (n) => `${(n / 1024).toFixed(1)}KB`

export function mountMemory(fig) {
  const cfg = JSON.parse(fig.querySelector('[data-mem]')?.textContent || 'null')
  if (!cfg) return
  const c = cfg.limits
  const state = {
    rows: Math.round(c.INDEX_MAX_LINES * 1.1),
    lineBytes: Math.max(c.lineOverhead, 128),
    name: Math.round(c.NAME_MAX * 0.5),
    description: Math.round(c.DESCRIPTION_MAX * 0.6),
    body: Math.round(c.BODY_MAX * 0.6),
    talk: false,
    isNew: true,
  }

  const root = document.createElement('div')
  root.className = 'mem'
  const slider = (id, label, hint, max, step, value) => `
    <label class="mem-slider">
      <span class="mem-sl">${esc(label)}<output data-out="${id}">${esc(value)}</output></span>
      <input type="range" data-in="${id}" min="0" max="${max}" step="${step}" value="${value}">
      <small>${esc(hint)}</small>
    </label>`
  const check = (id, label) => `<label class="mem-check"><input type="checkbox" data-in="${id}"><span>${esc(label)}</span></label>`
  root.innerHTML = `
    <div class="mem-head"><b>${esc(cfg.title)}</b>${cfg.note ? `<span>${esc(cfg.note)}</span>` : ''}</div>
    <div class="mem-grid">
      <div class="mem-controls">
        <div class="mem-group"><b>一个作用域有多少条</b>
          ${slider('rows', '记忆条数', `索引上限 ${c.INDEX_MAX_LINES} 行`, c.INDEX_MAX_LINES * 2, 1, state.rows)}
          ${slider('lineBytes', '索引每行字节数', `名字、类型那一截固定 ${c.lineOverhead} 字节，其余是一句话描述`, 400, 8, state.lineBytes)}
        </div>
        <div class="mem-group"><b>这一次写的一条</b>
          ${slider('name', '名字的字符数', `新建不超过 ${c.NAME_MAX}，早先的长名字到 ${c.NAME_WIDTH} 仍能改、删`, c.NAME_WIDTH + 20, 1, state.name)}
          ${slider('description', '一句话描述的字数', `超过 ${c.DESCRIPTION_MAX} 字就拒收`, c.DESCRIPTION_MAX * 2, 1, state.description)}
          ${slider('body', '正文的字数', `超过 ${c.BODY_MAX} 字就拒收（communication ${c.TALK_BODY_MAX} 字）`, c.BODY_MAX * 2, 10, state.body)}
          ${check('isNew', '这是新建（create），不是改已有的一条')}
          ${check('talk', '类型是 communication')}
        </div>
      </div>
      <div class="mem-reads">
        <div class="mem-read" data-read="inject">
          <b>注入给模型的索引</b>
          <div class="mem-bar"><i data-bar></i><s></s><b class="mem-cap" data-cap></b></div>
          <p data-inject></p>
        </div>
        <div class="mem-read" data-read="entry">
          <b>写这一条</b>
          <p data-entry></p>
        </div>
        <div class="mem-verdict" data-verdict></div>
      </div>
    </div>`
  fig.appendChild(root)
  fig.classList.add('mem-live')

  const $ = (s) => root.querySelector(s)
  const said = {
    name: () => (state.name < 1 ? '名字不能空' : state.isNew && state.name > c.NAME_MAX ? `新建的名字 ${state.name} 字符 > ${c.NAME_MAX}` : `名字 ${state.name} 字符 > 列宽 ${c.NAME_WIDTH}`),
    description: () => (state.description < 1 ? '一句话描述不能空' : `一句话描述 ${state.description} 字 > ${c.DESCRIPTION_MAX}`),
    body: () => (state.body < 1 ? '正文不能空' : `正文 ${state.body} 字 > ${state.talk ? c.TALK_BODY_MAX : c.BODY_MAX}${state.talk ? '（communication）' : ''}`),
  }

  function paint() {
    for (const key of ['rows', 'lineBytes', 'name', 'description', 'body']) $(`[data-out="${key}"]`).textContent = state[key]
    $('[data-in="talk"]').checked = state.talk
    $('[data-in="isNew"]').checked = state.isNew

    const fit = renderIndex(c, state.rows, state.lineBytes)
    const whole = state.rows * (Math.max(state.lineBytes, c.lineOverhead) + 1)
    $('[data-inject]').innerHTML = fit.truncated
      ? `超了注入预算：<b>只列最近改过的 ${fit.keptLines} 条 · ${kb(fit.keptBytes)}</b>，末尾一句说还有 ${state.rows - fit.keptLines} 条、用 <code>cheese_memory(action=list)</code> 翻页。`
      : `没超预算，<b>整份注入：${fit.keptLines} 条 · ${kb(fit.keptBytes)}</b>，按类型和名字排。`
    // The bar is drawn against what is there, not against the cap: the kept
    // part, then what the budget left out, with the cap itself ticked.
    const span = Math.max(whole, c.INDEX_MAX_BYTES)
    $('[data-bar]').style.width = `${((fit.keptBytes / span) * 100).toFixed(2)}%`
    $('[data-bar]').className = fit.truncated ? 'over' : ''
    $('[data-cap]').style.left = `${((c.INDEX_MAX_BYTES / span) * 100).toFixed(2)}%`
    // A cut index is not a refusal: every memory is still stored.
    $('[data-read="inject"]').className = `mem-read ${fit.truncated ? 'warn' : 'ok'}`

    const refused = breach(c, state)
    $('[data-entry]').innerHTML = refused
      ? `${esc(said[refused]())}：<b>拒收</b>，一个字都不写。`
      : `名字、一句话描述、正文都在上限内：<b>收下</b>。`
    $('[data-read="entry"]').className = `mem-read ${refused ? 'bad' : 'ok'}`

    $('[data-verdict]').className = `mem-verdict ${refused ? 'bad' : fit.truncated ? 'warn' : 'ok'}`
    $('[data-verdict]').innerHTML = refused
      ? `<b>回 422</b>，理由交回给写的人，改短了再写。`
      : fit.truncated
        ? `<b>写入照收</b>；这个作用域的索引注入时只列装得下的最近那几条。`
        : `<b>写入照收</b>，什么都不用提示。`
  }

  // `input` for the sliders as they are dragged, `change` for the checkboxes —
  // which some browsers only report once the box has been clicked.
  for (const type of ['input', 'change']) root.addEventListener(type, (e) => {
    const el = e.target.closest('[data-in]')
    if (!el) return
    const key = el.dataset.in
    state[key] = el.type === 'checkbox' ? el.checked : Number(el.value)
    paint()
  })
  paint()
}
