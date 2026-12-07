(() => {
const $ = s => document.querySelector(s);
const el = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; };
const FILTERS = [['all', 'All'], ['not_run', 'Not run'], ['pass', 'Passed'], ['fail', 'Failed'], ['review', 'Needs review'], ['no_calls', 'No scout call'], ['na', 'N/A']];
// na: the eval has nothing to check in this session (for example no near-me request), which is neither a pass nor a fail
const LABEL = { pass: 'Pass', fail: 'Fail', review: 'Review', unknown: 'Not fully checked', no_calls: 'No scout call', na: 'N/A' };
const TONE = { pass: 'pass', fail: 'fail', review: 'error', unknown: '' };
const SOURCES = [['all', 'All sessions'], ['production', 'Production'], ['development', 'Port 8000'], ['local', 'Test runs and local chats']];
const FROM_LANGFUSE = { production: 'PRODUCTION', development: 'PORT 8000' };  // sessions read from Langfuse, by environment
let evals = [], rows = [], runNo = {}, focus = 'all', filter = 'all', source = 'all', prod = {}, auto = {}, query = '', timer = null, openCell = null, lastFocus = null;

// `t` is in seconds; a session's own time (r.updated) is in milliseconds
const when = t => { const d = new Date(t * 1000); return isNaN(d) ? '-' : d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' }) + ', ' + d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' }); };
const inSource = r => source === 'all' || (source === 'local' ? !FROM_LANGFUSE[r.source] : r.source === source);
const shown = () => rows.filter(inSource);
const calls = (n, unit = 'scout call') => n + ' ' + unit + (n === 1 ? '' : 's');
// what a cell counts as, for the filters and the counts: not_run, busy, or the verdict
const keyOf = c => c.state === 'done' ? c.verdict : c.state === 'not_run' ? 'not_run' : 'busy';
const evalOf = id => evals.find(e => e.id === id);
// an eval can name a result its own way (Eval 3: "No hand-off" instead of "No scout call")
const labelOf = (e, v) => (e && e.labels && e.labels[v]) || LABEL[v] || v;

// With one eval in focus a session matches by that eval's cell. With "All evals" it matches when any eval's cell has that result
// (Passed needs a result in every eval that was run and no failure).
function matches(r) {
  if (filter === 'all') return true;
  const cells = focus === 'all' ? evals.map(e => r.cells[e.id]) : [r.cells[focus]], keys = cells.map(keyOf);
  if (filter === 'pass') return keys.some(k => k === 'pass') && keys.every(k => k === 'pass' || k === 'not_run' || k === 'na');
  return keys.includes(filter);
}
const found = r => { const q = query.trim().toLowerCase(); return !q || r.id.toLowerCase().includes(q) || r.title.toLowerCase().includes(q); };

function counts(id) {
  const n = {}; shown().forEach(r => { const k = keyOf(r.cells[id]); n[k] = (n[k] || 0) + 1; }); return n;
}
function cards() {
  const box = $('#evcards'); box.replaceChildren();
  const all = el('button', undefined, 'evcard' + (focus === 'all' ? ' on' : '')); all.type = 'button'; all.setAttribute('aria-pressed', String(focus === 'all'));
  all.append(el('span', 'ALL', 'tag'), el('h3', 'All evals'), el('p', shown().length + ' sessions · ' + evals.length + ' evals', 'sub'));
  all.addEventListener('click', () => { focus = 'all'; draw(); }); box.append(all);
  evals.forEach(e => {
    const n = counts(e.id), card = el('div', undefined, 'evcard' + (focus === e.id ? ' on' : ''));
    const pick = el('button', undefined, 'evpick'); pick.type = 'button'; pick.setAttribute('aria-pressed', String(focus === e.id));
    pick.append(el('span', 'EVAL ' + e.num, 'tag'), el('h3', e.title), el('p', e.subtitle, 'sub'));
    pick.addEventListener('click', () => { focus = e.id; draw(); });
    const line = el('div', undefined, 'evnums');
    [['pass', n.pass || 0, 'pass'], ['fail', n.fail || 0, 'fail'], ['review', (n.review || 0) + (n.unknown || 0), 'error'], ...(n.na ? [['n/a', n.na, '']] : []), ['not run', n.not_run || 0, '']].forEach(([name, v, cls]) => {
      const s = el('span', undefined, 'evnum ' + cls); s.append(el('b', String(v)), document.createTextNode(' ' + name)); line.append(s);
    });
    card.append(pick, line);
    const todo = shown().filter(r => r.cells[e.id].state === 'not_run').map(r => r.id);
    if (todo.length) {
      const b = el('button', 'Run ' + todo.length + ' not run', 'linkbtn'); b.type = 'button';
      b.addEventListener('click', () => { if (confirm('Run "' + e.title + '" on ' + todo.length + ' sessions? ' + (e.judge === false ? 'It reads each one from Langfuse and calls no judge model.' : 'Each one calls the judge model.'))) run(e.id, todo); });
      card.append(b);
    }
    box.append(card);
  });
}
function filters() {
  const box = $('#filters'); box.replaceChildren();
  FILTERS.forEach(([k, text]) => {
    if (k === 'no_calls' && focus !== 'all') text = labelOf(evalOf(focus), 'no_calls');  // the focused eval's own word for "nothing to check"
    const b = el('button', text, k === filter ? 'on' : ''); b.type = 'button'; b.setAttribute('aria-pressed', String(k === filter));
    b.addEventListener('click', () => { filter = k; filters(); draw(); }); box.append(b);
  });
}
function sources() {
  const box = $('#sources'); box.replaceChildren();
  SOURCES.forEach(([k, text]) => {
    const b = el('button', text, k === source ? 'on' : ''); b.type = 'button'; b.setAttribute('aria-pressed', String(k === source));
    b.addEventListener('click', () => { source = k; sources(); draw(); }); box.append(b);
  });
}
// One line about where the production sessions come from: Langfuse, environment "production"
function prodNote() {
  const note = $('#prodnote'); note.replaceChildren();
  if (prod.loading) { note.append(document.createTextNode('Reading the sessions from Langfuse…')); return; }
  const counts = prod.counts || { [prod.environment]: prod.count }, names = { production: 'production', development: 'port 8000' };
  const listed = Object.entries(counts).map(([env, n]) => n + ' ' + (names[env] || env)).join(' · ');
  note.append(document.createTextNode(prod.error ? 'Could not read the sessions from Langfuse (' + prod.error + '). ' : 'From Langfuse: ' + listed + ' sessions. '));
  if (auto.on) note.append(document.createTextNode('Auto-run is on: a chat is evaluated by itself about ' + Math.round((auto.settle || 90) / 60 + (auto.every || 60) / 60) + ' minutes after its last turn' + (auto.error ? ' (last look failed: ' + auto.error + ')' : '') + '. '));
  const b = el('button', 'Refresh', 'linkbtn'); b.type = 'button'; b.addEventListener('click', () => load(true)); note.append(b);
  note.classList.toggle('bad', !!(prod.error || auto.error));
}
async function run(evalId, ids) {
  const r = await fetch('/api/eval/' + evalId + '/run', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ session_ids: ids }) });
  if (!r.ok) { alert('Could not start the eval.'); return; }
  await load();
}

// ---- notes: the person's own words on one session, saved as they type ----
const NOTE_MAX = 10000, NOTE_PAUSE = 600, NOTE_RETRY = 4000;
// the notes opened for editing on this page: this copy wins over the server's, so a reload of the list never undoes typing.
// Each keeps its own text box and status line, so drawing the table again does not lose them.
const notes = new Map();
const noteRequest = text => ({ method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text }) });

function paintNote(n) {
  n.status.textContent = n.error ? 'Not saved (' + n.error + '). Trying again…' : n.text !== n.saved ? 'Saving…' : n.changed ? 'Saved ✓' : 'Saves as you type';
  n.status.classList.toggle('bad', !!n.error);
}
// one save at a time for each note, so an older text can never arrive after a newer one
async function saveNote(n) {
  clearTimeout(n.timer);
  if (n.sending) return;
  n.sending = true;
  while (n.text !== n.saved) {
    const text = n.text;
    try {
      const r = await fetch('/api/notes/' + n.id, noteRequest(text));
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || 'error ' + r.status);
      n.saved = text; n.error = '';
    } catch (e) { n.error = e.message; n.timer = setTimeout(() => saveNote(n), NOTE_RETRY); break; }
  }
  n.sending = false; paintNote(n);
}
function openNote(r) {
  let n = notes.get(r.id);
  if (!n) {
    n = { id: r.id, text: r.note || '', saved: r.note || '', box: el('textarea', undefined, 'notebox'), status: el('span', undefined, 'notestate') };
    n.box.value = n.text; n.box.maxLength = NOTE_MAX; n.box.placeholder = 'Write anything about this session';
    n.box.setAttribute('aria-label', 'Note on ' + r.title); n.status.setAttribute('role', 'status');
    n.box.addEventListener('input', () => {
      n.text = n.box.value; n.changed = true; n.error = ''; paintNote(n);
      clearTimeout(n.timer); n.timer = setTimeout(() => saveNote(n), NOTE_PAUSE);
    });
    n.box.addEventListener('blur', () => { if (n.text !== n.saved) saveNote(n); });
    notes.set(r.id, n);
  }
  n.open = true; paintNote(n); draw(); n.box.focus();
}
function closeNote(n) {
  n.open = false;
  if (!n.changed) notes.delete(n.id); else saveNote(n);
  draw();
}
function noteBlock(r) {
  const n = notes.get(r.id), block = el('div', undefined, 'note');
  if (n && n.open) {
    const bar = el('div', undefined, 'notebar'), done = el('button', 'Done', 'notebtn'); done.type = 'button';
    done.addEventListener('click', () => closeNote(n));
    bar.append(n.status, done); block.append(n.box, bar);
    return block;
  }
  const text = n ? n.text : r.note || '', written = !!text.trim();
  if (written) block.append(el('div', text, 'notetext'));
  const b = el('button', written ? 'Edit note' : '+ Add note', 'notebtn'); b.type = 'button';
  b.addEventListener('click', () => openNote(r)); block.append(b);
  if (n && n.text !== n.saved) block.append(n.status);
  return block;
}
// leaving or reloading the page before a save: send what is left; keepalive lets it finish after the page is gone
window.addEventListener('pagehide', () => notes.forEach(n => { if (n.text !== n.saved) fetch('/api/notes/' + n.id, { ...noteRequest(n.text), keepalive: true }); }));

// ---- the table: one compact result per eval ----
function head() {
  const tr = el('tr'); tr.append(el('th', 'Session', 'stick'));
  evals.forEach(e => {
    const th = el('th', undefined, 'evcol' + (focus === e.id ? ' on' : '')), b = el('button', undefined, 'colbtn'); b.type = 'button';
    b.append(el('span', 'EVAL ' + e.num, 'cn'), el('span', e.title, 'ct2')); b.addEventListener('click', () => { focus = focus === e.id ? 'all' : e.id; draw(); });
    th.append(b); tr.append(th);
  });
  $('#head').replaceChildren(tr);
}
function chip(r, e) {
  const c = r.cells[e.id], td = el('td', undefined, 'evcell' + (focus !== 'all' && focus !== e.id ? ' dim' : ''));
  if (c.state === 'not_run') {
    const b = el('button', 'Run', 'run small'); b.type = 'button'; b.setAttribute('aria-label', 'Run ' + e.title + ' on this session');
    b.addEventListener('click', () => run(e.id, [r.id])); td.append(el('span', 'Not run', 'badge'), b);
  } else if (c.state === 'queued' || c.state === 'running') {
    td.append(el('span', c.state === 'queued' ? 'Waiting…' : 'Running…', 'badge busy'));
  } else {
    const b = el('button', labelOf(e, c.verdict), 'badge chipbtn ' + (TONE[c.verdict] || '')); b.type = 'button';
    b.setAttribute('aria-label', e.title + ': ' + labelOf(e, c.verdict) + '. Show details');
    b.addEventListener('click', ev => openDrawer(r.id, e.id, ev.currentTarget));
    td.append(b);
    if (c.count) td.append(el('span', String(c.count), 'cid cnt'));
  }
  if (c.error) { const w = el('div', 'Last run failed', 'evline why'); w.title = c.error; td.append(w); }
  return td;
}
function draw() {
  cards(); head(); prodNote(); filters();
  const typing = document.activeElement && document.activeElement.classList.contains('notebox') ? document.activeElement : null; // the rows are rebuilt below
  const list = shown().filter(r => found(r) && matches(r)), body = $('#rows'); body.replaceChildren();
  list.forEach(r => {
    const tr = el('tr'), s = el('td', undefined, 'stick'), prodRow = !!FROM_LANGFUSE[r.source];  // read from Langfuse: not stored on this dashboard
    const title = el('span', undefined, 'ct'); title.append(document.createTextNode(r.title));
    if (prodRow) title.append(el('span', FROM_LANGFUSE[r.source], 'tag srcbadge'));
    s.append(title);
    const meta = el('span', undefined, 'cid');
    meta.append(document.createTextNode((runNo[r.id] ? 'Run ' + runNo[r.id] + ' · ' : '') + r.id + ' · ' + when(r.updated / 1000) + (prodRow ? ' · ' + calls(r.turns, 'turn') : '')));
    // this dashboard's own view of the chat (a production chat is not stored here, so it has none), and the same session in Langfuse
    const traces = r.langfuse || r.url;  // `url`: what a dashboard server that has not been restarted yet still sends for production
    [prodRow ? null : ['Open', '/timeline/' + r.id], traces ? ['Open in Langfuse ↗', traces] : null].filter(Boolean).forEach(([text, href]) => {
      const a = el('a', text); a.href = href; a.target = '_blank'; a.rel = 'noopener'; meta.append(document.createTextNode(' · '), a);
    });
    s.append(meta);
    s.append(noteBlock(r));
    tr.append(s); evals.forEach(e => tr.append(chip(r, e))); body.append(tr);
  });
  if (typing && typing.isConnected) typing.focus({ preventScroll: true });
  $('#count').textContent = list.length + ' of ' + shown().length + ' sessions';
  const empty = $('#empty'); empty.hidden = list.length > 0; empty.textContent = 'No session matches.';
  if (openCell) renderDrawer();
}

// ---- the drawer: what one eval checked in one session ----
function openDrawer(sid, evalId, trigger) { openCell = { sid, evalId }; lastFocus = trigger; renderDrawer(); }
function closeDrawer() { openCell = null; $('#drawer').hidden = true; $('#scrim').hidden = true; if (lastFocus && document.contains(lastFocus)) lastFocus.focus(); }
function renderDrawer() {
  const r = rows.find(x => x.id === openCell.sid), e = evalOf(openCell.evalId), d = $('#drawer');
  if (!r || !e) { closeDrawer(); return; }
  const c = r.cells[e.id], wasHidden = d.hidden;
  d.replaceChildren();
  const top = el('div', undefined, 'dtop'), who = el('div');
  who.append(el('div', 'EVAL ' + e.num + ' · ' + e.title, 'eyebrow'), el('h2', r.title, 'dh'), el('div', (runNo[r.id] ? 'Run ' + runNo[r.id] + ' · ' : '') + r.id, 'cid'));
  const x = el('button', '×', 'dclose'); x.type = 'button'; x.setAttribute('aria-label', 'Close details'); x.addEventListener('click', closeDrawer);
  top.append(who, x); d.append(top);
  d.querySelector('h2').id = 'dtitle';
  const bar = el('div', undefined, 'dbar');
  if (c.state === 'done') {
    bar.append(el('span', labelOf(e, c.verdict), 'badge ' + (TONE[c.verdict] || '')), el('span', calls(c.count, e.unit || undefined) + ' · run ' + when(c.ran_at), 'cid'));
    const again = el('button', 'Run again', 'linkbtn'); again.type = 'button'; again.addEventListener('click', () => run(e.id, [r.id])); bar.append(again);
  } else bar.append(el('span', c.state === 'not_run' ? 'Not run yet' : 'Running…', 'badge busy'));
  d.append(bar);
  if (e.scope) d.append(el('div', e.scope, 'dscope'));
  if (c.error) d.append(el('div', 'Last run failed: ' + c.error, 'evline why'));
  if (c.state === 'done') {
    if (!c.items.length) d.append(el('div', e.empty || 'This session never called the scout agent, so there is nothing to check.', 'muted'));
    if (c.items.length && c.items.every(it => it.kind === 'turn')) { turnCards(d, c.items); d.hidden = false; $('#scrim').hidden = false; if (wasHidden) x.focus(); return; }
    c.items.forEach(it => {
      const card = el('div', undefined, 'evcall ' + it.verdict);
      card.append(el('div', it.heading + ' · ' + (LABEL[it.verdict] || it.verdict), 'evh'));
      card.append(el('div', it.label, 'dlabel'), el('div', it.text, 'bubble big'));
      it.lines.forEach(t => card.append(el('div', t, 'evline')));
      (it.why || []).forEach(t => card.append(el('div', t, 'evline why')));
      if (it.memory) { const m = el('details', undefined, 'mem'); m.append(el('summary', it.memory_label || 'What the coordinator remembered at that moment'), el('pre', it.memory)); card.append(m); }
      d.append(card);
    });
  }
  d.hidden = false; $('#scrim').hidden = false;
  if (wasHidden) x.focus();
}
// A turn-level eval (Eval 3): one card per checked turn, in the order of the chat. What failed is shown in full; why a hand-off passed is folded.
function turnCards(d, items) {
  const failed = items.filter(it => it.verdict === 'fail').map(it => it.turn);
  d.append(el('p', failed.length ? `${failed.length} of ${items.length} checked turns failed: turn ${failed.join(', turn ')}.` : `All ${items.length} checked turns passed.`,
              'tsum ' + (failed.length ? 'fail' : 'pass')));
  items.forEach(it => {
    const card = el('article', undefined, 'tcard ' + it.verdict), top = el('div', undefined, 'thead');
    top.append(el('span', 'Turn ' + it.turn, 'tno'), el('span', LABEL[it.verdict] || it.verdict, 'badge ' + (TONE[it.verdict] || '')));
    const said = el('div', undefined, 'tsaid'); said.append(el('div', it.said_label, 'tlabel'), el('q', it.said));
    card.append(top, said);
    it.handoffs.forEach(h => {
      const box = el('div', undefined, 'thand ' + h.verdict), head = el('div', undefined, 'thandhead');
      head.append(el('span', '→ ' + h.to, 'tto'), el('span', h.verdict === 'pass' ? '✓ Passed on correctly' : '✗ ' + (h.problem ? cap(h.problem) : 'Failed'), 'tverdict ' + h.verdict));
      box.append(head, el('div', h.text, 'ttext'));
      if (h.search || h.search_note) box.append(el('div', 'Search: ' + (h.search || h.search_note), 'tmeta'));
      if (h.verdict === 'fail') box.append(el('div', h.why, 'twhy'));
      else if (h.why) { const w = el('details', undefined, 'twhyok'); w.append(el('summary', 'Why it passed'), el('div', h.why)); box.append(w); }
      card.append(box);
    });
    (it.relays || []).forEach(t => card.append(el('div', 'Not checked: ' + t, 'trelay')));
    if (it.memory) { const m = el('details', undefined, 'mem'); m.append(el('summary', it.memory_label || 'What the judge read'), el('pre', it.memory)); card.append(m); }
    d.append(card);
  });
}
const cap = t => t.charAt(0).toUpperCase() + t.slice(1);
document.addEventListener('keydown', ev => { if (ev.key === 'Escape' && openCell) closeDrawer(); });
$('#scrim').addEventListener('click', closeDrawer);

// The run number is the one on the All runs page: runs (test runs and app chats) newest first, the oldest is 1.
async function runNumbers() {
  let runs = [];
  try { runs = await (await fetch('/api/runs')).json(); } catch (e) { runs = []; }
  try { runs = runs.concat(await (await fetch('/api/app-runs')).json()).sort((x, y) => new Date(y.at) - new Date(x.at)); } catch (e) { /* the app is offline: test runs only */ }
  runNo = {}; runs.forEach((r, i) => { if (r.chat_id) runNo[r.chat_id] = runs.length - i; });
}
async function load(refresh = false) {
  const [d] = await Promise.all([fetch('/api/eval/sessions' + (refresh === true ? '?refresh=1' : '')).then(r => r.json()), runNumbers()]);
  evals = d.evals; rows = d.rows; prod = d.production || {}; auto = d.auto || {}; draw();
  // while anything is waiting or running (or the production list is still being read), look again every few seconds
  clearTimeout(timer);
  if (prod.loading || rows.some(r => evals.some(e => ['queued', 'running'].includes(r.cells[e.id].state)))) timer = setTimeout(load, prod.loading ? 1500 : 3000);
}
$('#search').addEventListener('input', e => { query = e.target.value; draw(); });
sources(); filters(); load();
})();
