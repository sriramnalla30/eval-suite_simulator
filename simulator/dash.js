(() => {
const $ = s => document.querySelector(s);
const el = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; };
const NAMES = { business_type: 'the type of place', area: 'the area', city: 'the city', location: 'where the person is' };
const DEVICE = { granted: 'taps Allow: the device gives its position at once', denied: 'blocks location access', timeout: 'never finds the person: the page offers its button, a second try fails too',
                 silent: 'ignores the popup: it never answers' };
const list = a => a.map(x => NAMES[x] || x).join(' and ');

function expectation(c) {
  const e = c.expect;
  if (e.browser && (e.firstMissing || []).includes('location')) {
    const tail = e.aroundYou ? 'The search runs around the person: no question, no area, no city.' : e.asks ? 'The scout agent then asks for the area and city in words.' : 'The typed answer names the place, so the search runs there.';
    return 'Scout agent says it needs where the person is, so the coordinator asks the browser (once). ' + tail;
  }
  if (e.browser) return 'Scout agent first reports it needs the location and the coordinator asks the browser (once). The device does not give it, so the scout agent asks for ' + list(e.firstMissing) + ' in words' + (e.asks > 1 ? ', asks again after a partial answer, and says ready after the second.' : ', and says ready after the answer.');
  if (!e.firstMissing) return 'Scout agent says ready on the first message. The coordinator asks nothing and prints the search arguments.';
  const ask = 'Scout agent says it is missing ' + list(e.firstMissing) + ', so the coordinator asks';
  return ask + (e.questionMentions ? ' for another spelling or a nearby landmark' : '') + (e.asks > 1 ? '. The first answer is not enough, so it asks again, and says ready after the second.' : '. After the answer it says ready.');
}
function ago(t) {
  const m = Math.round((Date.now() - new Date(t).getTime()) / 60000);
  return m < 1 ? 'just now' : m < 60 ? m + ' min ago' : m < 1440 ? Math.round(m / 60) + ' h ago' : new Date(t).toLocaleDateString();
}

function card(c) {
  const box = el('article', undefined, 'card'), top = el('div', undefined, 'top');
  const last = c.last, badge = el('span', last ? (last.passed ? 'Passed' : last.outcome === 'error' ? 'Errored' : 'Failed') : 'Not run yet', 'badge' + (last ? (last.passed ? ' pass' : last.outcome === 'error' ? ' error' : ' fail') : ''));
  top.append(el('span', c.id.toUpperCase(), 'tag'), badge);
  const say = el('div', undefined, 'say'); say.append(el('small', 'The fake user types'));
  say.append(el('div', c.first, 'bubble'));
  if (c.position) say.append(el('small', 'The fake device'), el('div', DEVICE[c.position] || c.position, 'bubble reply'));
  c.replies.forEach(r => { say.append(el('small', 'then answers')); say.append(el('div', r, 'bubble reply')); });
  const exp = el('div', undefined, 'expect'); exp.append(el('small', 'Expected'), el('p', expectation(c)));
  if (c.target) exp.append(el('small', 'Hunts this failure'), el('p', c.target));
  box.append(top, el('h3', c.title), el('p', c.persona, 'persona'), say, exp);
  if (last) {
    const l = el('div', undefined, 'last'); l.append(el('span', `Last run ${ago(last.at)}${last.seconds ? ' · ' + last.seconds + ' s' : ''}`));
    const bad = (last.checks || []).filter(k => !k.ok);
    if (bad.length) { const ul = el('ul'); bad.forEach(k => ul.append(el('li', k.label + (k.detail ? ': ' + k.detail : '')))); l.append(ul); }
    box.append(l);
  }
  const act = el('div', undefined, 'actions'), run = el('a', 'Run ', 'run'); run.href = '/run/' + c.id; run.append(el('span', '↗'));
  run.setAttribute('aria-label', 'Run test case ' + c.title); act.append(run); box.append(act);
  return box;
}

// ---- Coordinator routing: these cases run in the background (/api/batch), several at once, so their cards update in place ----
const VERDICT = { pass: ['Pass', 'pass'], fail: ['Fail', 'fail'], review: ['Review', 'error'], unknown: ['Not fully checked', 'error'], na: ['N/A', ''], no_calls: ['No scout call', ''] };
const AGAIN_MS = 2000;
const drawn = new Map(), openReplies = new Set();  // case id -> what its card was drawn from and the card; replies the reader opened
let batch = { running: false, cases: {} }, routing = [], timer = null, starting = false;

const agents = route => route && route.length ? route.join(' → ') : 'no agent';
function evalChip(e) {
  const [text, tone] = e.state === 'queued' ? ['Waiting', 'busy'] : e.state === 'running' ? ['Running', 'busy'] : e.state === 'done' ? (e.label ? [e.label, ''] : VERDICT[e.verdict] || [e.verdict, '']) : [e.error ? 'Could not run' : 'Not run', e.error ? 'error' : ''];
  const chip = el('li', undefined, 'chipline'); chip.append(el('span', `${e.num}. ${e.title}`), el('span', text, 'badge ' + tone));
  if (e.error) chip.title = e.error;
  return chip;
}
function evalNote(c, live) {
  const own = live && c.last && live.chat_id === c.last.chat_id ? live.evals : null;
  if (own && own.startsWith('not run')) return 'Evals ' + own;
  if (own === 'waiting for the traces') return 'Evals start when the chat reaches Langfuse…';
  if (c.evals && c.evals.every(e => e.state === 'not_run' && !e.error)) return c.last.outcome === 'error' ? 'Evals not run: the chat errored' : 'Evals not run for this chat';
  return '';
}

function routingCard(c, live) {
  const box = el('article', undefined, 'card'), top = el('div', undefined, 'top'), busy = live && live.state !== 'done', last = busy ? null : c.last;
  const state = busy ? (live.state === 'running' ? ['Running…', 'busy'] : ['Waiting', 'busy']) : !last ? ['Not run yet', ''] : last.passed ? ['Passed', 'pass'] : last.outcome === 'error' ? ['Errored', 'error'] : ['Failed', 'fail'];
  top.append(el('span', c.id.toUpperCase(), 'tag'), el('span', state[0], 'badge ' + state[1]));
  const say = el('div', undefined, 'say'); say.append(el('small', 'The fake user types'), el('div', c.first, 'bubble'));
  c.replies.forEach(r => say.append(el('small', 'if asked, answers'), el('div', r, 'bubble reply')));
  const exp = el('div', undefined, 'expect'); exp.append(el('small', 'Expected'), el('p', agents(c.expect.route)));
  box.append(top, el('h3', c.title), say, exp);
  if (last) {
    const l = el('div', undefined, 'last'); l.append(el('span', `Last run ${ago(last.at)}${last.seconds != null ? ' · ' + last.seconds + ' s' : ''}`));
    if (last.route) l.append(el('div', 'Agents called: ' + agents(last.route), 'called'));
    const bad = (last.checks || []).filter(k => !k.ok);
    if (bad.length) { const ul = el('ul'); bad.forEach(k => ul.append(el('li', k.label + (k.detail ? ': ' + k.detail : '')))); l.append(ul); }
    if (last.reply) {
      const more = el('details'); more.open = openReplies.has(c.id); more.append(el('summary', 'What the person got'), el('p', last.reply));
      more.addEventListener('toggle', () => openReplies[more.open ? 'add' : 'delete'](c.id)); l.append(more);
    }
    box.append(l);
    const note = evalNote(c, live);
    if (note) box.append(el('p', note, 'evalnote'));
    else if (c.evals) { const ul = el('ul', undefined, 'evals'); c.evals.forEach(e => ul.append(evalChip(e))); box.append(ul); }
  }
  const act = el('div', undefined, 'actions'), run = el('button', busy ? 'Running…' : 'Run', 'run'); run.type = 'button'; run.disabled = batch.running || starting;
  run.setAttribute('aria-label', 'Run test case ' + c.title); run.addEventListener('click', () => startBatch([c.id])); act.append(run);
  if (last && last.chat_id) [['Open chat', '/chat/'], ['Timeline', '/timeline/']].forEach(([text, path]) => { const a = el('a', text, 'open'); a.href = path + last.chat_id; act.append(a); });
  box.append(act);
  return box;
}

function drawRouting() {
  const holder = $('#routing .cards');
  routing.forEach(c => {
    const live = batch.cases[c.id];
    const key = JSON.stringify([c, live && [live.state, live.chat_id, live.evals], batch.running, starting, c.last && ago(c.last.at)]);
    const old = drawn.get(c.id);
    if (old && old.key === key) return;  // unchanged cards stay as they are, so nothing flickers or loses focus
    const node = routingCard(c, live);
    if (old) old.node.replaceWith(node); else holder.append(node);
    drawn.set(c.id, { key, node });
  });
  const button = $('#run-routing'), here = Object.values(batch.cases);
  button.disabled = batch.running || starting || !routing.length;
  button.textContent = starting ? 'Starting…' : batch.running ? `Running ${here.length}…` : `Run all ${routing.length}`;
  if (starting) return note('Starting the run…');  // the server first checks the app and signs in, which takes a moment
  if (!here.length) return;
  const done = here.filter(x => x.state === 'done'), n = o => done.filter(x => x.outcome === o).length;
  note(`${batch.running ? 'Running' : 'Last run'}: ${done.length} of ${here.length} finished · ${n('passed')} passed · ${n('failed')} failed · ${n('error')} errored` + (n('error') > 1 && batch.parallel > 1 ? ' — try fewer at once' : ''));
}
function note(text, bad) { const p = $('#batchnote'); p.hidden = !text; p.textContent = text || ''; p.classList.toggle('bad', !!bad); }

async function refreshRouting() {
  clearTimeout(timer);
  let again = false;
  try {
    const [cases, state] = await Promise.all(['/api/cases', '/api/batch'].map(async url => { const r = await fetch(url); if (!r.ok) throw Error(url); return r.json(); }));
    routing = cases.filter(c => c.group === 'routing'); batch = state; drawRouting();
    again = state.running || Object.values(state.cases).some(x => x.evals === 'waiting for the traces') || routing.some(c => (c.evals || []).some(e => e.state === 'queued' || e.state === 'running'));
  } catch (e) { note('Could not reach the simulator, or it is an older version: restart it (start.ps1) and reload this page.', true); again = batch.running; }
  if (again) timer = setTimeout(refreshRouting, AGAIN_MS);
}

async function startBatch(ids) {
  if (starting || batch.running) return;
  starting = true; note(''); drawRouting();
  let problem = '';
  try {
    const reply = await fetch('/api/batch', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ group: 'routing', ...(ids ? { ids } : {}), parallel: +$('#parallel').value, evals: $('#with-evals').checked }) });
    if (!reply.ok) problem = (await reply.json().catch(() => ({}))).error || 'The simulator refused to start the run.';
  } catch (e) { problem = 'Could not reach the simulator.'; }
  starting = false;
  await refreshRouting();
  if (problem) note(problem, true);
}
$('#run-routing').addEventListener('click', () => startBatch());

async function load() {
  refreshRouting();
  try {
    const cases = await (await fetch('/api/cases')).json();
    ['happy', 'ambiguity', 'edge'].forEach(g => {
      const holder = $('#' + g + ' .cards'), group = cases.filter(c => c.group === g); holder.replaceChildren(); group.forEach(c => holder.append(card(c)));
      const head = $('#' + g + ' .ghead'); head.querySelectorAll('.runall').forEach(x => x.remove());
      if (group.length) {  // one click runs the group's cases one after another in the run page
        const all = el('a', `Run all ${group.length} `, 'runall'); all.append(el('span', '↗'));
        all.href = `/run/${group[0].id}?queue=${group.slice(1).map(c => c.id).join(',')}&n=1&of=${group.length}`;
        all.setAttribute('aria-label', `Run all ${group.length} ${g === 'happy' ? 'happy flow' : g === 'edge' ? 'edge case' : 'ambiguity'} test cases, one after another`); head.append(all);
      }
    });
  } catch (e) { $('#happy .cards').textContent = 'Could not load the test cases.'; }
  try {
    const s = await (await fetch('/api/app-status')).json(), box = $('#status');
    box.className = 'status ' + (s.online ? 'on' : 'off');
    box.querySelector('span').textContent = s.online ? `App under test online · ${s.url}${s.model ? ' · ' + s.model : ''}` : `App under test not reachable at ${s.url}. Start it before running a case.`;
  } catch (e) { /* the status chip keeps its first text */ }
}
load();
window.addEventListener('pageshow', e => { if (e.persisted) load(); });
})();
