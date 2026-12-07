"""Simulator: a fake user that drives the real Scout chat page.

    python server.py            ->  http://127.0.0.1:8100

/            the test-case dashboard (5 happy-flow cases, 5 ambiguity cases), with Run all per group
/api/batch   background runs of the routing cases, several at once, with the evals started after each (batch.py)
/runs        every run in order, with totals; each row opens its saved chat (/chat/<id>)
/timeline/<id> a saved chat as who-said-what steps, turn by turn
/run/<id>    the chat page, an exact copy of the app's UI (ui/), with sim.js typing as the fake user
/api/chat    forwarded to the app under test (APP_URL, default http://127.0.0.1:8000)
/api/chats   the simulator's own history, so test chats never mix into the app's history
"""
import asyncio
import hashlib
import json
import os
import queue
import re
import sys
import threading
import time
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

import batch
import store

HERE = Path(__file__).resolve().parent
APP_URL = os.getenv('APP_URL', 'http://127.0.0.1:8000').rstrip('/')
APP_EMAIL, APP_PASSWORD = os.getenv('APP_EMAIL', ''), os.getenv('APP_PASSWORD', '')  # the account the simulator signs in as (start.ps1 takes the first SEED_USERS pair from the app's .env)
ID = re.compile(r'^[A-Za-z0-9_-]{8,64}$')
CASE_ID = re.compile(r'^[a-z]+-\d+$')
STATIC = {'/app.js': ('ui/app.js', 'text/javascript'), '/style.css': ('ui/style.css', 'text/css'), '/sim.js': ('sim.js', 'text/javascript'),
          '/dash.js': ('dash.js', 'text/javascript'), '/dash.css': ('dash.css', 'text/css'),
          '/runs.js': ('runs.js', 'text/javascript'), '/timeline.js': ('timeline.js', 'text/javascript'), '/timeline.css': ('timeline.css', 'text/css'), '/replay.js': ('replay.js', 'text/javascript'),
          '/evals.js': ('evals.js', 'text/javascript'), '/evals.css': ('evals.css', 'text/css')}

app = FastAPI(title='Scout simulator', docs_url=None, redoc_url=None)


def cases() -> list[dict]:
    return json.loads((HERE / 'cases.json').read_text('utf-8'))


def sse(event: dict) -> bytes:
    return f'data: {json.dumps(event)}\n\n'.encode()


_session = {'token': ''}


async def app_headers(extra: dict | None = None) -> dict:
    """The app only answers signed-in accounts: sign in as APP_EMAIL once and send the session token with every call to it."""
    if not _session['token'] and APP_EMAIL:
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                reply = await client.post(APP_URL + '/api/auth/login', json={'email': APP_EMAIL, 'password': APP_PASSWORD})
            if reply.status_code == 200:
                _session['token'] = reply.json()['token']
        except (httpx.HTTPError, ValueError, KeyError):
            pass
    return {**(extra or {}), **({'Authorization': 'Bearer ' + _session['token']} if _session['token'] else {})}


@app.middleware('http')
async def no_store(request: Request, call_next):
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.get('/api/cases')
def api_cases():
    results, out, files = store.load_results(), [], None
    for case in cases():
        row = {**case, 'last': results.get(case['id'])}
        chat_id = (row['last'] or {}).get('chat_id')
        if chat_id and case.get('expect', {}).get('route'):  # a background case: its card also shows the evals of that chat
            files = files or _eval_files()
            row['evals'] = [_eval_of(ev, chat_id, files) for ev in EVALS]
        out.append(row)
    return out


@app.get('/api/app-status')
async def app_status():
    try:
        async with httpx.AsyncClient(timeout=4) as client:
            health = (await client.get(APP_URL + '/api/health')).json()
        return {'online': True, 'url': APP_URL, 'model': health.get('model')}
    except (httpx.HTTPError, ValueError):
        return {'online': False, 'url': APP_URL}


@app.post('/api/results/{case_id}')
async def api_result(case_id: str, request: Request):
    case = next((c for c in cases() if c['id'] == case_id), None) if CASE_ID.match(case_id) else None
    if case is None:
        return JSONResponse({'error': 'Unknown case.'}, status_code=404)
    body = await request.json()
    store.save_run({'run_id': uuid.uuid4().hex[:12], 'case_id': case_id, 'title': case['title'], 'group': case['group'],
                    'passed': bool(body.get('passed')), 'outcome': str(body.get('outcome', ''))[:40], 'checks': body.get('checks', [])[:30],
                    'seconds': body.get('seconds'), 'chat_id': str(body.get('chat_id', ''))[:64], 'at': body.get('at')})
    return {'ok': True}


@app.get('/api/runs')
def api_runs():
    return list(reversed(store.load_runs()))  # newest first


# ---- the chat page talks to these, exactly as it does on the real app ----
@app.post('/api/chat')
async def chat(request: Request):
    client = httpx.AsyncClient(timeout=None)
    try:
        upstream = await client.send(client.build_request('POST', APP_URL + '/api/chat', content=await request.body(), headers=await app_headers({'Content-Type': 'application/json'})), stream=True)
    except httpx.HTTPError:
        await client.aclose()
        message = f'The app under test is not reachable at {APP_URL}. Start it, then run the case again.'
        return StreamingResponse(iter([sse({'type': 'error', 'message': message}), sse({'type': 'done', 'waiting': False})]), media_type='text/event-stream')

    async def pump():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()
    return StreamingResponse(pump(), status_code=upstream.status_code, media_type=upstream.headers.get('content-type', 'text/event-stream'))


@app.get('/api/thread/{thread_id}')
async def thread(thread_id: str):
    if not ID.match(thread_id):
        return JSONResponse({'error': 'Bad thread id.'}, status_code=400)
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            return Response((await client.get(f'{APP_URL}/api/thread/{thread_id}', headers=await app_headers())).content, media_type='application/json')
    except httpx.HTTPError:
        return {'exists': False, 'waiting': False}


@app.get('/api/app-chats')
@app.get('/api/app-chats/{chat_id}')
async def app_chats(chat_id: str = ''):
    """Chats typed straight into the app (read only), so the dashboard can show them next to the test runs."""
    if chat_id and not ID.match(chat_id):
        return JSONResponse({'error': 'Bad chat id.'}, status_code=400)
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            upstream = await client.get(f'{APP_URL}/api/chats' + (f'/{chat_id}' if chat_id else ''), headers=await app_headers())
        return Response(upstream.content, status_code=upstream.status_code, media_type='application/json')
    except httpx.HTTPError:
        return [] if not chat_id else JSONResponse({'error': 'App not reachable.'}, status_code=502)


def judge(log: list) -> list[dict]:
    """A chat typed in the app has no test case, so it is judged on what every chat should do."""
    evs = [i['ev'] for i in log if isinstance(i, dict) and 'ev' in i]
    scout = lambda e: (e.get('type') == 'sub' and e.get('kind') == 'result') or (e.get('type') == 'tool_result' and e.get('name') in ('scout_agent', 'parser_agent'))
    error = next((e for e in evs if e.get('type') == 'error'), None)
    asked, heard, last = 0, True, None  # every question to the person must follow a scout report that needed input
    for e in evs:
        if scout(e):
            last = (e.get('data') or {}).get('status')
        elif e.get('type') == 'tool_call' and e.get('name') in ('scout_agent', 'parser_agent'):
            asked += 1
        elif e.get('type') in ('interrupt', 'browser'):  # a question in words, or the request for the person's position
            heard, last = heard and last == 'needs_input', None
    final = [e for e in evs if e.get('type') in ('message', 'interrupt', 'browser')]
    reports = [(e.get('data') or {}).get('status') for e in evs if scout(e)]
    ended = bool(final) and (final[-1]['type'] in ('interrupt', 'browser') or (bool(reports) and reports[-1] == 'ready'))
    return [{'ok': error is None, 'label': 'The coordinator answered without an error', 'detail': error and str(error.get('message', ''))[:80]},
            {'ok': asked > 0, 'label': 'The scout agent was asked'},
            {'ok': heard, 'label': 'Every question to the person, and every request for their location, came from the scout agent'},
            {'ok': ended, 'label': 'The chat ended with a ready scout report, a question to the person, or a request for their location'}]


@app.get('/api/app-runs')
async def app_runs():
    """The chats typed into the app, shaped like test runs so the dashboard and the replay page treat them the same."""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            listing = (await client.get(f'{APP_URL}/api/chats', headers=await app_headers())).json()
    except (httpx.HTTPError, ValueError):
        return []
    out = []
    async with httpx.AsyncClient(timeout=10) as client:
        for c in listing:
            try:
                log = (await client.get(f'{APP_URL}/api/chats/{c["id"]}', headers=await app_headers())).json().get('log', [])
            except (httpx.HTTPError, ValueError):
                log = []
            checks = judge(log)
            passed = all(k['ok'] for k in checks)
            out.append({'run_id': c['id'], 'case_id': c['id'], 'title': c['title'], 'group': 'app', 'passed': passed,
                        'outcome': 'passed' if passed else 'error' if not checks[0]['ok'] else 'failed', 'checks': checks,
                        'seconds': None, 'chat_id': c['id'], 'at': c['updated']})
    return out


@app.get('/api/chats')
async def chats_list():
    mine = store.list_chats()  # test chats, plus the app's own chats so the replay page can open them too
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            theirs = (await client.get(f'{APP_URL}/api/chats', headers=await app_headers())).json()
    except (httpx.HTTPError, ValueError):
        theirs = []
    known = {c['id'] for c in mine}
    return sorted(mine + [c for c in theirs if c['id'] not in known], key=lambda c: c['updated'], reverse=True)


@app.get('/api/chats/{chat_id}')
async def chats_get(chat_id: str):
    chat = store.load_chat(chat_id) if ID.match(chat_id) else None
    if chat is None and ID.match(chat_id):  # not a test chat: it may be one typed in the app
        reply = await app_chats(chat_id)
        return reply if getattr(reply, 'status_code', 200) == 200 else JSONResponse({'error': 'Chat not found.'}, status_code=404)
    return chat or JSONResponse({'error': 'Chat not found.'}, status_code=404)


@app.put('/api/chats/{chat_id}')
async def chats_put(chat_id: str, request: Request):
    try:
        body = await request.json()
        title, updated, log = str(body['title']), float(body['updated']), body['log']
        if not ID.match(chat_id) or not isinstance(log, list):
            raise ValueError('bad chat')
        store.save_chat(chat_id, title, updated, log)
    except (ValueError, KeyError, TypeError):
        return JSONResponse({'error': 'Send {title, updated, log} for a valid chat id.'}, status_code=400)
    return {'ok': True}


@app.delete('/api/chats/{chat_id}')
def chats_delete(chat_id: str):
    if not ID.match(chat_id):
        return JSONResponse({'error': 'Bad chat id.'}, status_code=400)
    store.delete_chat(chat_id)
    return {'ok': True}


# ---- pages ----
# ---- Eval 1 (scout agent: stated details reported as missing): the person labels each scout call pass / fail ----
EVAL_DIR = HERE.parent / 'evals suit' / 'scout_fields'
LABEL_OK = {'pass', 'fail', 'unsure'}
REPORT_KEYS = ('status', 'business_type', 'area', 'city', 'missing', 'question')


def _read(name: str, default):
    try:
        return json.loads((EVAL_DIR / name).read_text('utf-8'))
    except (OSError, ValueError):
        return default


def _key(request, report: dict) -> str:
    text = json.dumps([request, {k: report.get(k) for k in REPORT_KEYS}], ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(text.encode('utf-8')).hexdigest()[:12]


@app.get('/api/eval/scout-fields')
def eval_scout_fields():
    """Scout calls with a report, identical ones merged. The eval's own verdict is sent only for items already labelled,
    so the person labels first and is not steered by it."""
    labels = _read('labels.json', {})
    results = {r['observation_id']: r for r in _read('eval_results.json', [])}
    items, no_report = {}, 0
    for c in _read('scout_calls.json', []):
        if not isinstance(c.get('report'), dict):
            no_report += 1
            continue
        key = _key(c['request'], c['report'])
        item = items.setdefault(key, {'key': key, 'request': c['request'], 'report': {k: c['report'].get(k) for k in REPORT_KEYS},
                                      'count': 0, 'sessions': [], 'eval': results.get(c['observation_id'])})
        item['count'] += 1
        if c['session_id'] and c['session_id'] not in item['sessions']:
            item['sessions'].append(c['session_id'])
    out = []
    for item in items.values():
        label = labels.get(item['key'])
        item['label'] = label
        if not label:
            item['eval'] = None
        elif item['eval']:
            item['eval'] = {k: item['eval'].get(k) for k in ('verdict', 'failures', 'notes', 'reference')}
        out.append(item)
    return {'items': out, 'no_report': no_report, 'ran': bool(results)}


@app.post('/api/eval/scout-fields/label')
async def eval_scout_fields_label(request: Request):
    body = await request.json()
    key, label, note = str(body.get('key', '')), body.get('label'), str(body.get('note', ''))[:500]
    if not re.match(r'^[0-9a-f]{12}$', key) or (label is not None and label not in LABEL_OK):
        return JSONResponse({'error': 'Bad label.'}, status_code=400)
    labels = _read('labels.json', {})
    if label is None:
        labels.pop(key, None)
    else:
        labels[key] = {'label': label, 'note': note, 'at': time.time()}
    tmp = EVAL_DIR / 'labels.json.tmp'
    tmp.write_text(json.dumps(labels, ensure_ascii=False, indent=1), 'utf-8')
    tmp.replace(EVAL_DIR / 'labels.json')
    return {'ok': True}


# ---- Eval dashboard: one row per session, one column per eval. To add an eval: write its drawer-items function and runner, then add one line to EVALS. ----
HANDOFF_DIR = HERE.parent / 'evals suit' / 'coordinator_handoff'
ASK_DIR = HERE.parent / 'evals suit' / 'coordinator_ask'
SCOUT_CALL_DIR = HERE.parent / 'evals suit' / 'coordinator_scout_call'
NEAR_ME_DIR = HERE.parent / 'evals suit' / 'scout_near_me'
BROWSER_DIR = HERE.parent / 'evals suit' / 'coordinator_browser'
ANSWER_CALL_DIR = HERE.parent / 'evals suit' / 'coordinator_answer_call'
HELPFUL_DIR = HERE.parent / 'evals suit' / 'session_helpful'  # Eval 2 since 3 Dec 2026: the whole chat, one verdict per session (coordinator_ask was the per-message one)
EVAL_QUEUE: queue.Queue = queue.Queue()  # the lane of the evals that share the judge model of the app's .env (1, 3, 4, 5, 7)
# Each lane runs one eval at a time, and the lanes run side by side: a judge model that is busy or at its limit holds back only its own lane.
EVAL_LANES: dict[str, queue.Queue] = {'rules': queue.Queue(), 'own_judge': queue.Queue(), 'handoff_judge': queue.Queue()}  # rule-only evals (no model); evals with their own judge (2)
EVAL_STATE: dict[str, str] = {}  # 'eval id:session id' -> 'queued' | 'running' | 'error: ...'; absent when idle
EVAL_ERRORS: dict[str, tuple[float, int]] = {}  # 'eval id:session id' -> (when its last run failed, how many runs in a row failed)


def _read_in(folder: Path, name: str, default):
    try:
        return json.loads((folder / name).read_text('utf-8'))
    except (OSError, ValueError):
        return default


def _run_scout_fields(sid: str):
    import eval_core
    eval_core.run_session(sid)


def _run_handoff(sid: str):
    import handoff_eval
    handoff_eval.run_session(sid)


def _run_ask(sid: str):
    import ask_eval
    ask_eval.run_session(sid)


def _run_scout_call(sid: str):
    import scout_call_eval
    scout_call_eval.run_session(sid)


def _run_near_me(sid: str):
    import near_me_eval
    near_me_eval.run_session(sid)


def _run_ask_browser(sid: str):
    import ask_browser_eval
    ask_browser_eval.run_session(sid)


def _run_answer_call(sid: str):
    import answer_call_eval
    answer_call_eval.run_session(sid)


def _run_helpful(sid: str):
    import helpful_eval
    helpful_eval.run_session(sid)


def _verdict(calls: list[dict]) -> str:
    verdicts = {c['verdict'] for c in calls}
    if not calls:
        return 'no_calls'
    if verdicts == {'na'}:
        return 'na'
    # a pass needs every call checked: one call without a result keeps the session at "unknown"
    return 'fail' if 'fail' in verdicts else 'review' if 'review' in verdicts else 'unknown' if 'unknown' in verdicts else 'pass'


def _val(v):
    return 'null' if v in (None, '') else ', '.join(v) if isinstance(v, list) and v else '[ ]' if isinstance(v, list) else str(v)


def _items_scout_fields(calls: list[dict]) -> list[dict]:
    """One drawer item per scout call, in the shape every eval uses: verdict, heading, the text, lines of detail, reasons."""
    items = []
    for i, c in enumerate(calls, 1):
        r, ref = c.get('report'), c.get('reference')
        lines = [('Scout agent reported: business_type %s · area %s · city %s · missing %s · %s' % (_val(r.get('business_type')), _val(r.get('area')), _val(r.get('city')), _val(r.get('missing')), r.get('status')))
                 if r else 'The scout agent returned no report (it failed before answering).']
        if ref:
            lines.append('The person gave: business_type %s · area %s · city %s' % (_val(ref.get('business_type')), _val(ref.get('area')), _val(ref.get('city'))))
        if c.get('fields'):
            lines.append('Per detail: ' + ' · '.join(f'{k} {v}' for k, v in c['fields'].items()))
        items.append({'verdict': c['verdict'], 'heading': 'First scout call' + (f' ({", ".join(c["failures"])})' if c.get('failures') else ''),
                      'label': 'Message the coordinator sent to the scout agent', 'text': c['request'], 'lines': lines, 'why': list(c.get('notes') or []),
                      'memory': c.get('memory'), 'memory_label': "The conversation the extractor read (only the person's side)"})
    return items


HANDOFF_PROBLEMS = {'dropped': 'left something out', 'altered': 'changed', 'invented': 'added something', 'stale': 'kept an old value', 'wrong_search': 'wrong search'}
AGENT_NAMES = {'scout_agent': 'Scout agent', 'answer_agent': 'Answer agent'}


def _items_handoff(calls: list[dict]) -> list[dict]:
    """Eval 3: one card per turn that had a hand-off, in the order of the chat. A card shows what the person said and each hand-off the
    Coordinator wrote, with its verdict; why it failed is shown, why it passed is folded away (the page draws it, kind "turn")."""
    items = []
    for c in sorted((c for c in calls if isinstance(c.get('turn'), int)), key=lambda c: c['turn']):  # results of the old version have no turn
        said = {'answer': "The person answered the app's question", 'device': "The person's device answered the location request"}.get(c.get('kind'), 'The person wrote')
        handoffs = [{'to': AGENT_NAMES.get(h['agent'], h['agent']), 'text': h.get('text') or '', 'verdict': h['verdict'],
                     'problem': HANDOFF_PROBLEMS.get(h.get('problem')) if h.get('problem') not in (None, 'none') else None, 'why': h.get('why') or '',
                     'search': ', '.join(h.get('searches') or []) if h['agent'] == 'answer_agent' else None,
                     'search_note': 'left out: the newest search' if h['agent'] == 'answer_agent' and not h.get('search_ids') else None}
                    for h in c.get('handoffs') or []]
        relays = [f"The app passed the {'answer' if r.get('from') == 'answer_agent' else 'scout'} agent's own "
                  f"{'request' if r.get('from') == 'answer_agent' else 'question'} to the {'scout' if r.get('agent') == 'scout_agent' else 'answer'} agent: \"{r.get('text')}\""
                  for r in c.get('relays') or []]
        failed = [h for h in handoffs if h['verdict'] == 'fail']
        items.append({'kind': 'turn', 'turn': c['turn'], 'verdict': c['verdict'], 'said_label': said, 'said': c.get('said') or '', 'handoffs': handoffs, 'relays': relays,
                      'needed': c.get('needed') or '', 'memory': c.get('memory'), 'memory_label': 'What the judge read for this turn',
                      # the shape every eval's drawer item has, for anything that does not draw turn cards
                      'heading': f'Turn {c["turn"]}', 'label': said, 'text': c.get('said') or '',
                      'lines': [f'{h["to"]}: "{h["text"]}" · {h["verdict"]}' for h in handoffs], 'why': [h['why'] for h in failed]})
    return items


def _items_ask(calls: list[dict]) -> list[dict]:
    """One drawer item per message the coordinator sent to the person."""
    names = {'off_topic': 'about something else', 'asks_known': 'asks what the person already said', 'unhelpful': 'does not help', 'no_results': 'does not show the results',
             'unanswered': 'leaves part of the request unanswered'}
    heads = {'ask': 'Question to the person', 'reply': 'Reply to the person'}
    items = []
    for c in calls:
        fails = f' ({", ".join(c["failures"])})' if c.get('failures') else ''
        lines = []
        if c.get('outcome'):
            lines.append('The scout agent had finished its search: ' + ('it found places' if c['outcome'] == 'results' else 'it reported a problem'))
        if c.get('scores'):
            lines.append('Chance of yes from the Decisions API (a yes is a problem): ' + ' · '.join(f'{names.get(k, k)} {round(v * 100)}%' for k, v in c['scores'].items()))
        items.append({'verdict': c['verdict'], 'heading': heads.get(c.get('channel'), 'Message') + fails, 'label': 'What the coordinator said to the person', 'text': c['message'],
                      'lines': lines, 'why': list(c.get('notes') or []), 'memory': c.get('memory'), 'memory_label': 'The conversation when it was written'})
    return items


def _items_helpful(calls: list[dict]) -> list[dict]:
    """Eval 2 has one result per session: the judge's verdict on the whole chat, its problems turn by turn, and what it read."""
    names = {'wrong': 'wrong', 'incomplete': 'incomplete', 'invented': 'invented', 'off_request': 'not what was asked', 'asks_known': 'asks what was already said',
             'unhelpful': 'unhelpful'}
    items = []
    for c in calls:
        kinds = sorted({p['type'] for p in c.get('problems') or []})
        lines = [f'Turn {p["turn"]} · {names.get(p["type"], p["type"])}: {p["what"]}' for p in c.get('problems') or []]
        lines.append(f'{c.get("turns", 0)} turns · judge {c.get("judge_model")} · prompt {c.get("prompt")}' + (f' · {c["environment"]}' if c.get('environment') else ''))
        items.append({'verdict': c['verdict'], 'heading': 'The whole chat' + (f' ({", ".join(names.get(k, k) for k in kinds)})' if kinds else ''),
                      'label': "The judge's critique", 'text': c.get('critique') or '', 'lines': lines,
                      'why': ['Checked: ' + x for x in c.get('checks') or []],  # the judge's working: what it compared with the data
                      'memory': c.get('conversation'), 'memory_label': 'What the judge read: the conversation as the person saw it, and the data behind every list'})
    return items


def _items_scout_call(calls: list[dict]) -> list[dict]:
    """One drawer item per coordinator model call: what it was reacting to, whether it should have called the scout agent, and what it did."""
    reacting = {'person_message': "the person's message", 'person_answer': "the person's answer to a question or to the location request", 'scout_report': "the scout agent's report",
                'browser_answer': "the browser's answer to the location request", 'answer_report': "the answer agent's result"}
    names = {'not_called': 'did not call the scout agent', 'called_wrongly': 'called the scout agent when it should not'}
    items = []
    for i, c in enumerate(calls, 1):
        if c['trigger'] == 'scout_report':
            latest = f'status {c["latest"]}'
        elif c['trigger'] == 'answer_report':
            latest = 'an answer' if c['latest'] else 'no answer'
        else:
            latest = f'"{c["latest"]}"'
        should = {'yes': 'Yes', 'no': 'No'}.get(c.get('expected'), 'Not judged' if c['verdict'] == 'na' else 'Could not be decided')
        by = 'by rule' if c.get('source') == 'rule' else 'by the judge model'
        fails = f' ({names.get(c["failure_type"], c["failure_type"])})' if c.get('failure_type') not in (None, 'none') else ''
        items.append({'verdict': c['verdict'], 'heading': f'Model call {i}{fails}', 'label': 'What the coordinator did', 'text': c['did'],
                      'lines': [f'It was reacting to {reacting.get(c["trigger"], "something else")}: {latest}',
                                f'Should it call the scout agent here? {should} ({by})',
                                'Did it call the scout agent? ' + ('Yes' if c['called_scout'] else 'No') + ' (read from the Langfuse trace)'],
                      'why': [c['critique']] if c.get('critique') else [], 'memory': c.get('memory'), 'memory_label': 'The conversation the coordinator had at that moment'})
    return items


def _items_near_me(calls: list[dict]) -> list[dict]:
    """One drawer item per message the person sent that reached the scout agent: what the person asked for, and which path the scout took."""
    names = {'missed_near_me': 'did not ask for the location', 'false_near_me': 'went for the device location'}
    items = []
    for c in calls:
        r, near = c.get('report'), c.get('near_me')
        heading = f'Message {c["request_no"]}' + {'yes': ': near-me request', 'no': ': not a near-me request'}.get(near, '')
        if c.get('failure_type') not in (None, 'none'):
            heading += f' ({names.get(c["failure_type"], c["failure_type"])})'
        lines = ['Did the person ask for places near them? ' + {'yes': 'Yes (judge model)', 'no': 'No (judge model)'}.get(near, 'Not checked'),
                 f'Did the scout agent take the near-me path? {"Yes" if c.get("scout_near_me") else "No"} (read from its report)',
                 ('Scout agent reported: %s · business_type %s · area %s · city %s · missing %s · use_device_location %s'
                  % (r.get('status'), _val(r.get('business_type')), _val(r.get('area')), _val(r.get('city')), _val(r.get('missing')), _val(r.get('use_device_location'))))
                 if r else 'The scout agent returned no report (it failed before answering).']
        items.append({'verdict': c['verdict'], 'heading': heading, 'label': 'Message the coordinator sent to the scout agent', 'text': c['request'], 'lines': lines,
                      'why': [t for t in (c.get('why'), c.get('critique')) if t], 'memory': c.get('memory'), 'memory_label': "The conversation the judge read (only the person's side)"})
    return items


def _items_ask_browser(calls: list[dict]) -> list[dict]:
    """One drawer item per step where the scout agent asked for the location (and one for a second browser request in the same message)."""
    names = {'browser_not_asked': 'did not ask the browser', 'browser_asked_twice': 'asked the browser twice'}
    items = []
    for c in calls:
        r = c.get('report')
        fails = f' ({names.get(c["failure_type"], c["failure_type"])})' if c.get('failure_type') not in (None, 'none') else ''
        lines = [f'The scout agent had just reported: {r.get("status")} · business_type {_val(r.get("business_type"))} · missing {_val(r.get("missing"))}'] if r else []
        lines.append(f'Did it call ask_browser? {"Yes" if c["asked_browser"] else "No"} (read from the Langfuse trace, no judge model)')
        if c.get('tries', 1) > 1:
            lines.append(f'The model was tried {c["tries"]} times at this step; the last answer is the one checked')
        items.append({'verdict': c['verdict'], 'heading': f'Message {c["request_no"]}{fails}', 'label': 'What the coordinator did', 'text': c['did'], 'lines': lines,
                      'why': [c['why']] if c.get('why') else [], 'memory': c.get('memory'), 'memory_label': 'The conversation the coordinator had at that moment'})
    return items


def _items_answer_call(calls: list[dict]) -> list[dict]:
    """One drawer item per coordinator model call: what it was reacting to, whether it should have called the answer agent, and what it did."""
    reacting = {'person_message': "the person's message", 'person_answer': "the person's answer to a question or to the location request", 'scout_report': "the scout agent's report",
                'browser_answer': "the browser's answer to the location request", 'answer_report': "the answer agent's result"}
    names = {'not_called': 'did not call the answer agent', 'called_wrongly': 'called the answer agent when it should not'}
    items = []
    for i, c in enumerate(calls, 1):
        trigger, latest = c['trigger'], c.get('latest')
        if trigger == 'scout_report':
            latest = f'status {latest}'
        elif trigger == 'answer_report':
            latest = 'an answer' if latest else 'no answer'
        else:
            latest = f'"{latest}"'
        should = {'yes': 'Yes', 'no': 'No', 'na': 'Does not apply'}.get(c.get('expected'), 'Could not be decided')
        by = 'by rule' if c.get('source') == 'rule' else 'by the judge model'
        fails = f' ({names.get(c["failure_type"], c["failure_type"])})' if c.get('failure_type') not in (None, 'none') else ''
        items.append({'verdict': c['verdict'], 'heading': f'Model call {i}{fails}', 'label': 'What the coordinator did', 'text': c['did'],
                      'lines': [f'It was reacting to {reacting[trigger]}: {latest}' if trigger in reacting else 'It was reacting to something else',
                                f'Should it call the answer agent here? {should} ({by})',
                                'Did it call the answer agent? ' + ('Yes' if c['called_answer'] else 'No') + ' (read from the Langfuse trace)'],
                      'why': [c['critique']] if c.get('critique') else [], 'memory': c.get('memory'), 'memory_label': 'The conversation the coordinator had at that moment'})
    return items


# Each eval: id, number in evals.md, title, subtitle, its folder, how to evaluate one session, its verdict-per-session file,
# its result-per-call file, and how results become drawer items. Optional: unit (what one result is called), empty (the drawer text when there is nothing),
# own_verdict (the eval saves its own verdict per session) and judge=False (a rule only: no judge model is called).
EVALS = [
    {'id': 'scout_fields', 'num': 1, 'title': 'Stated details', 'subtitle': "Scout agent reports the business, area and city from the person's first query",
     'scope': "Checks only the scout agent's first call of the session (the one for the person's first query)",
     'dir': EVAL_DIR, 'run': _run_scout_fields, 'runs_file': 'session_runs.json', 'results_file': 'eval_results.json', 'items': _items_scout_fields},
    {'id': 'helpful', 'num': 2, 'title': 'Helpful conversation', 'subtitle': 'The person got correct, complete and helpful help with what they asked, checked against the search data',
     'unit': 'session', 'own_verdict': True, 'lane': 'own_judge',  # its own key and model: not held back by the other evals' judge
     'scope': 'Judges the whole chat as the person saw it (what they typed, every list, question, reply and box) against the data behind every list. One verdict per session',
     'empty': 'No turn of this chat is in Langfuse, so there is nothing to judge.',
     'dir': HELPFUL_DIR, 'run': _run_helpful, 'runs_file': 'helpful_sessions.json', 'results_file': 'helpful_results.json', 'items': _items_helpful},
    {'id': 'handoff', 'num': 3, 'title': 'Hand-off arguments', 'subtitle': "Coordinator passes the person's words correctly to the scout agent and the answer agent",
     'unit': 'turn', 'own_verdict': True, 'lane': 'handoff_judge', 'labels': {'no_calls': 'No hand-off'},  # its own judge key and model, like Eval 2
     'scope': "Every turn where the Coordinator handed work to the scout agent or the answer agent: did it pass on what the person said, "
              "completely and unchanged? A turn passes when every hand-off in it passes; the chat passes when every checked turn passes. "
              "Turns without a hand-off are not checked",
     'empty': 'The Coordinator never handed work to the scout agent or the answer agent in this chat, so there is nothing to check.',
     'dir': HANDOFF_DIR, 'run': _run_handoff, 'runs_file': 'handoff_sessions.json', 'results_file': 'handoff_results.json', 'items': _items_handoff},
    {'id': 'scout_call', 'num': 4, 'title': 'Scout agent called', 'subtitle': 'Coordinator calls the scout agent whenever the person is searching for a place', 'unit': 'model call',
     'scope': 'Checks every model call of the coordinator: should it have called the scout agent at that point, and did it',
     'empty': 'No model call of the coordinator was found in Langfuse for this session, so there is nothing to check.', 'own_verdict': True,
     'dir': SCOUT_CALL_DIR, 'run': _run_scout_call, 'runs_file': 'scout_call_sessions.json', 'results_file': 'scout_call_results.json', 'items': _items_scout_call},
    {'id': 'near_me', 'num': 5, 'title': 'Near me detected', 'subtitle': 'Scout agent asks for the location exactly when the person asks for places near them', 'unit': 'message',
     'scope': "Checks the scout agent's first call for every message the person sent: did the person ask for places near them (judge model), and did the report ask for their location (code)",
     'empty': 'The scout agent was never called in this session, so there is nothing to check.', 'own_verdict': True,
     'dir': NEAR_ME_DIR, 'run': _run_near_me, 'runs_file': 'near_me_sessions.json', 'results_file': 'near_me_results.json', 'items': _items_near_me},
    {'id': 'ask_browser', 'num': 6, 'title': 'Browser asked', 'subtitle': 'Coordinator asks the browser once when the scout agent needs the location', 'unit': 'step',
     'scope': 'Checks every step where the scout agent asked for the location: did the coordinator call ask_browser, once. A rule, no judge model',
     'empty': 'The scout agent never asked for the location in this session, so this eval does not apply.', 'own_verdict': True, 'judge': False,
     'dir': BROWSER_DIR, 'run': _run_ask_browser, 'runs_file': 'ask_browser_sessions.json', 'results_file': 'ask_browser_results.json', 'items': _items_ask_browser},
    {'id': 'answer_call', 'num': 7, 'title': 'Answer agent called', 'subtitle': 'Coordinator calls the answer agent for a question about places already found, and only then', 'unit': 'model call',
     'scope': 'Checks every model call of the coordinator: should it have called the answer agent at that point, and did it. Not whether the answer is right',
     'empty': 'No model call of the coordinator was found in Langfuse for this session, so there is nothing to check.', 'own_verdict': True,
     'dir': ANSWER_CALL_DIR, 'run': _run_answer_call, 'runs_file': 'answer_call_sessions.json', 'results_file': 'answer_call_results.json', 'items': _items_answer_call},
]
EVAL_BY_ID = {e['id']: e for e in EVALS}


def lane_of(eval_id: str) -> str:
    ev = EVAL_BY_ID.get(eval_id, {})
    return 'rules' if ev.get('judge') is False else ev.get('lane', 'judge')


def lane_queue(lane: str) -> queue.Queue:
    return EVAL_QUEUE if lane == 'judge' else EVAL_LANES[lane]


def queued_total() -> int:
    return EVAL_QUEUE.qsize() + sum(q.qsize() for q in EVAL_LANES.values())


def _eval_worker(lane: str = 'judge'):
    """Runs one lane's queued (eval, session) pairs one at a time: a judge model allows only a few requests a minute."""
    while True:
        eval_id, sid = lane_queue(lane).get()
        key = f'{eval_id}:{sid}'
        EVAL_STATE[key] = 'running'
        try:
            for folder in {str(EVAL_BY_ID[eval_id]['dir']), str(EVAL_DIR)}:
                if folder not in sys.path:
                    sys.path.insert(0, folder)
            EVAL_BY_ID[eval_id]['run'](sid)
            EVAL_STATE.pop(key, None)
            EVAL_ERRORS.pop(key, None)
            finished(eval_id, sid)
        except Exception as error:
            EVAL_STATE[key] = f'error: {type(error).__name__} {str(error)[:140]}'
            EVAL_ERRORS[key] = failed_run(error, time.time(), EVAL_ERRORS.get(key))  # the auto-run tries a failed run again later


for _lane in ('judge', *EVAL_LANES):
    threading.Thread(target=_eval_worker, args=(_lane,), daemon=True).start()


def _cell(ev: dict, sid: str, runs: dict, by_session: dict) -> dict:
    state = EVAL_STATE.get(f"{ev['id']}:{sid}")
    if state in ('queued', 'running'):
        return {'state': state}
    evaluated = sid in runs  # only a Run from this dashboard counts
    cell = {'state': 'done' if evaluated else 'not_run'}
    if state:  # the last run failed
        cell['error'] = state
    if evaluated:
        calls = by_session.get(sid, [])
        info = runs.get(sid) or {}
        verdict = info.get('verdict') if ev.get('own_verdict') else _verdict(calls)  # some evals save their own verdict per session
        verdict = {'no scout call': 'no_calls', 'no hand-off': 'no_calls', 'no coordinator call': 'unknown', 'does not apply': 'na'}.get(verdict, verdict)
        cell.update(verdict=verdict, ran_at=info.get('ran_at'), count=len(calls), items=ev['items'](calls))
    return cell


# ---- Sessions from Langfuse: the deployed app's chats (environment "production": they live on its host and are lost when a free instance restarts)
# and every chat of the app on this computer, port 8000 (environment "development"). The evals read Langfuse too, so they run on these as they are. ----
PROD_ENV = os.getenv('EVAL_ENVIRONMENT', 'production')
ENVIRONMENTS = [e.strip() for e in os.getenv('EVAL_ENVIRONMENTS', f'{PROD_ENV},development').split(',') if e.strip()]
PROD_TTL = 60  # seconds before the list is read again; the read takes several seconds, so it runs in the background
PROD: dict = {'rows': [], 'at': 0.0, 'busy': False, 'error': None, 'host': '', 'project': ''}


def _langfuse_project(eval_core) -> str:
    """The id of the Langfuse project the keys belong to: every session's page lives under it. '' when it cannot be read."""
    try:
        request = urllib.request.Request(eval_core.LANGFUSE + '/api/public/projects', headers={'Authorization': eval_core.AUTH})
        return json.load(urllib.request.urlopen(request, timeout=30))['data'][0]['id']
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return ''


def _refresh_production():
    try:
        if str(EVAL_DIR) not in sys.path:
            sys.path.insert(0, str(EVAL_DIR))
        import eval_core
        PROD['host'] = eval_core.LANGFUSE
        PROD['project'] = PROD.get('project') or _langfuse_project(eval_core)  # it never changes, so it is read until it is known
        rows = [s for env in ENVIRONMENTS for s in eval_core.list_sessions(env)]  # each row says its environment
        PROD['rows'], PROD['error'] = sorted(rows, key=lambda s: s['updated'], reverse=True), None  # on a failure the last list stays
    except Exception as error:
        PROD['error'] = f'{type(error).__name__}: {str(error)[:140]}'
    finally:
        PROD['at'], PROD['busy'] = time.time(), False


def production_state(force: bool = False) -> dict:
    if not PROD['busy'] and (force or time.time() - PROD['at'] > PROD_TTL):
        PROD['busy'] = True
        threading.Thread(target=_refresh_production, daemon=True).start()
    return PROD


# ---- Auto-run: every chat that reaches Langfuse (production, and port 8000 as "development") is evaluated by itself once its whole trace is
# there: no turn still running and no new turn for AUTO_SETTLE seconds. A chat that gets a new turn later is evaluated again. Rule-only evals
# go first; an eval whose judge was busy or at its limit is tried again later. Chats older than the look-back are left for the Run buttons. ----
AUTO = os.getenv('AUTO_EVALS', '1') != '0'
AUTO_EVERY = int(os.getenv('AUTO_EVALS_EVERY', '60'))  # seconds between looks at Langfuse
AUTO_SETTLE = int(os.getenv('AUTO_EVALS_SETTLE', '90'))  # seconds with no new turn before a chat counts as complete
AUTO_SINCE = time.time() - float(os.getenv('AUTO_EVALS_LOOKBACK_HOURS', '24')) * 3600
AUTO_RETRY_AFTER, AUTO_RETRIES = 20 * 60, 3
AUTO_FILE = HERE / 'data' / 'auto_evals.json'  # 'eval id:session id' -> when that eval last finished on that chat (epoch seconds)
AUTO_STATE: dict = {'last': None, 'queued': 0, 'error': None}
AUTO_LOCK = threading.Lock()


def auto_order() -> list[dict]:
    return [e for e in EVALS if e.get('judge') is False] + [e for e in EVALS if e.get('judge') is not False]


def complete(session: dict, now: float) -> bool:
    """The whole chat is in Langfuse: it has turns, none still running, and nothing new for AUTO_SETTLE seconds."""
    return session.get('turns', 0) > 0 and not session.get('open') and now - max(session.get('ended') or 0, session.get('updated') or 0) >= AUTO_SETTLE


def due_evals(sessions: list[dict], ran_at, now: float, since: float, state: dict, errors: dict) -> list[tuple[str, str]]:
    """(eval id, session id) pairs to run now: the chat is complete and newer than `since`, the eval has not finished on it since its last
    turn (`ran_at(eval id, session id)`), it is not waiting or running, and if it failed, it waits AUTO_RETRY_AFTER and gives up after AUTO_RETRIES."""
    out = []
    for s in sessions:
        if s.get('updated', 0) < since or not complete(s, now):
            continue
        for ev in auto_order():
            key = f"{ev['id']}:{s['id']}"
            failed = errors.get(key)
            wait_until = failed and (failed[2] if len(failed) > 2 else failed[0] + AUTO_RETRY_AFTER)
            if ran_at(ev['id'], s['id']) >= s['updated'] or state.get(key) in ('queued', 'running') or                     (failed and (failed[1] > AUTO_RETRIES or now < wait_until)):
                continue
            out.append((ev['id'], s['id']))
    return out


DAILY_RESET_UTC_HOUR = 8  # the free Gemini limits reset at midnight Pacific time: 08:00 UTC in winter (07:00 in summer, so an hour late then)


def failed_run(error: Exception, now: float, before: tuple | None) -> tuple:
    """How the auto-run treats a failed run: (when it failed, failures so far, when to try again).
    A judge at its daily limit waits for the reset and does not use up a retry; any other failure counts and waits AUTO_RETRY_AFTER."""
    count = before[1] if before else 0
    if 'daily limit' in str(error):
        day = datetime.fromtimestamp(now, timezone.utc).replace(hour=DAILY_RESET_UTC_HOUR, minute=5, second=0, microsecond=0)
        reset = day if day.timestamp() > now else day + timedelta(days=1)
        return (now, count, reset.timestamp())
    return (now, count + 1, now + AUTO_RETRY_AFTER)


def finished(eval_id: str, sid: str, when: float | None = None) -> None:
    """Remember that an eval finished on a chat (any run: auto, a test run, a Run button), so the auto-run does not repeat it."""
    with AUTO_LOCK:
        done = _read_in(AUTO_FILE.parent, AUTO_FILE.name, {})
        done[f'{eval_id}:{sid}'] = when or time.time()
        AUTO_FILE.parent.mkdir(exist_ok=True)
        tmp = AUTO_FILE.with_suffix('.tmp')
        tmp.write_text(json.dumps(done, indent=1), 'utf-8')
        tmp.replace(AUTO_FILE)


def _auto_tick(now: float | None = None) -> int:
    now = now or time.time()
    _refresh_production()
    if PROD['error']:
        raise RuntimeError(PROD['error'])
    done = _read_in(AUTO_FILE.parent, AUTO_FILE.name, {})
    per_eval = _eval_files()

    def ran_at(eval_id, sid):  # the newest of: finished under this dashboard, and the eval's own record of the session
        return max(float(done.get(f'{eval_id}:{sid}') or 0), float((per_eval[eval_id][0].get(sid) or {}).get('ran_at') or 0))
    queued = sum(queue_eval(eval_id, sid) for eval_id, sid in due_evals(PROD['rows'], ran_at, now, AUTO_SINCE, EVAL_STATE, EVAL_ERRORS))
    AUTO_STATE.update(last=now, queued=AUTO_STATE['queued'] + queued, error=None)
    return queued


def _auto_loop():
    while True:
        try:
            _auto_tick()
        except Exception as error:
            AUTO_STATE['error'] = f'{type(error).__name__}: {str(error)[:140]}'
        time.sleep(AUTO_EVERY)


def _eval_files() -> dict:
    """eval id -> (its saved session verdicts, its saved results by session)."""
    per_eval = {}
    for ev in EVALS:
        by_session: dict[str, list] = {}
        for r in _read_in(ev['dir'], ev['results_file'], []):
            by_session.setdefault(r['session_id'], []).append(r)
        per_eval[ev['id']] = (_read_in(ev['dir'], ev['runs_file'], {}), by_session)
    return per_eval


def _eval_of(ev: dict, sid: str, files: dict) -> dict:
    """One eval's state and verdict for one chat, without the details the Evals page's drawer shows."""
    cell = _cell(ev, sid, *files[ev['id']])
    return {'id': ev['id'], 'num': ev['num'], 'title': ev['title'], 'state': cell['state'], 'verdict': cell.get('verdict'),
            **({'label': ev['labels'][cell['verdict']]} if cell.get('verdict') in (ev.get('labels') or {}) else {}),  # e.g. Eval 3's "No hand-off"
            **({'error': cell['error']} if 'error' in cell else {})}


@app.get('/api/eval/sessions')
async def eval_sessions(refresh: int = 0):
    chats = await chats_list()
    mine = {c['id'] for c in store.list_chats()}
    prod = production_state(bool(refresh))
    known = {c['id'] for c in chats}
    # a chat's "updated" is in milliseconds (the page writes Date.now())
    chats = chats + [{'id': s['id'], 'title': s['title'], 'updated': s['updated'] * 1000} for s in prod['rows'] if s['id'] not in known]
    on_prod = {s['id']: s for s in prod['rows']}
    per_eval = _eval_files()
    try:
        notes = store.load_notes()
    except (OSError, ValueError):
        notes = {}  # the page still loads; saving a note then says that the file cannot be read

    def row(c):
        s = on_prod.get(c['id'])
        # where it came from: this dashboard's own test runs, else the Langfuse environment (production, development = port 8000), else the app's history
        source = 'test' if c['id'] in mine else (s.get('environment') or PROD_ENV) if s else 'app'
        extra = {'source': source}
        if s:
            extra.update(turns=s['turns'], url=f"{prod['host']}/project/{s['project_id']}/sessions/{s['id']}")
        project = s['project_id'] if s else prod.get('project')
        if project:  # every chat, of this computer too, has its session in Langfuse (the chat's id is the session id)
            extra['langfuse'] = f"{prod['host']}/project/{project}/sessions/{c['id']}"
        return {'id': c['id'], 'title': c['title'], 'updated': c['updated'], **extra, 'note': notes.get(c['id'], ''),
                'cells': {ev['id']: _cell(ev, c['id'], *per_eval[ev['id']]) for ev in EVALS}}
    rows = sorted((row(c) for c in chats), key=lambda r: r['updated'], reverse=True)
    counts = {env: sum(s.get('environment') == env for s in prod['rows']) for env in ENVIRONMENTS}
    return {'evals': [{k: e.get(k) for k in ('id', 'num', 'title', 'subtitle', 'scope', 'unit', 'empty', 'judge', 'labels')} for e in EVALS], 'rows': rows, 'queue': queued_total(),
            'production': {'environment': PROD_ENV, 'count': counts.get(PROD_ENV, 0), 'counts': counts, 'loading': prod['at'] == 0 and prod['busy'],
                           'error': prod['error'], 'at': prod['at']},
            'auto': {'on': AUTO, 'every': AUTO_EVERY, 'settle': AUTO_SETTLE, 'since': AUTO_SINCE, 'last': AUTO_STATE['last'], 'queued': AUTO_STATE['queued'],
                     'error': AUTO_STATE['error'], 'environments': ENVIRONMENTS}}


NOTE_MAX = 10_000  # characters; the note box on the page has the same limit


@app.put('/api/notes/{session_id}')
async def notes_put(session_id: str, request: Request):
    """The person's own note on one session, saved by the Evals page as they type. A blank note removes it."""
    try:
        text = (await request.json())['text']
    except (ValueError, KeyError, TypeError):
        text = None
    if not ID.match(session_id) or not isinstance(text, str) or len(text) > NOTE_MAX:
        return JSONResponse({'error': f'Send {{"text": up to {NOTE_MAX} characters}} for a valid session id.'}, status_code=400)
    try:
        store.save_note(session_id, text)
    except (OSError, ValueError):
        return JSONResponse({'error': 'The notes file could not be read or written, so nothing was saved.'}, status_code=500)
    return {'ok': True}


def queue_eval(eval_id: str, sid: str) -> bool:
    """Put one eval of one session in the queue, unless it is already waiting or running."""
    key = f'{eval_id}:{sid}'
    if EVAL_STATE.get(key) in ('queued', 'running'):
        return False
    EVAL_STATE[key] = 'queued'
    lane_queue(lane_of(eval_id)).put((eval_id, sid))
    return True


@app.post('/api/eval/{eval_id}/run')
async def eval_run(eval_id: str, request: Request):
    """Queue one eval for the given sessions (the page sends one, or all the ones not yet run)."""
    if eval_id not in EVAL_BY_ID:
        return JSONResponse({'error': 'Unknown eval.'}, status_code=404)
    ids = [str(i) for i in (await request.json()).get('session_ids', [])][:200]
    if not ids or not all(ID.match(i) for i in ids):
        return JSONResponse({'error': 'Bad session id.'}, status_code=400)
    return {'queued': [sid for sid in ids if queue_eval(eval_id, sid)]}


# ---- background runs: the routing cases, several at once, without a browser (batch.py); the evals start after each one ----
TRACE_TRIES, TRACE_PAUSE = 30, 10.0  # how often, and how many seconds apart, Langfuse is asked for a finished chat
PARALLEL, MOST_PARALLEL = 3, 12
_TASKS: set = set()  # keeps the background tasks alive until they end


def empty_batch() -> dict:
    return {'running': False, 'group': None, 'parallel': 0, 'started': None, 'finished': None, 'cases': {}}


BATCH = empty_batch()  # the current or last background run; kept in memory only, the results themselves are saved like any run


async def app_ready() -> str | None:
    """None when the app under test answers and the simulator is signed in, else what is wrong."""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            (await client.get(APP_URL + '/api/health')).raise_for_status()
    except httpx.HTTPError:
        return f'The app under test is not reachable at {APP_URL}. Start it first.'
    if APP_EMAIL and 'Authorization' not in await app_headers():  # signs in once, before many cases would each try to
        return 'The simulator could not sign in to the app. Check APP_EMAIL and APP_PASSWORD.'
    return None


async def batch_headers(fresh: bool) -> dict:
    if fresh:
        _session['token'] = ''
    return await app_headers()


def session_observations(sid: str) -> list[dict]:
    """The names of everything Langfuse holds for one chat."""
    if str(EVAL_DIR) not in sys.path:
        sys.path.insert(0, str(EVAL_DIR))
    import eval_core
    return eval_core._paged([{'type': 'string', 'column': 'sessionId', 'operator': '=', 'value': sid}], fields='core,basic')


async def auto_evals(entry: dict, sid: str, turns: int, eval_ids: list[str]) -> None:
    """The evals read Langfuse, which receives a chat a little after it ends: queue them once the whole chat is there."""
    if await batch.traces_ready(sid, turns, session_observations, tries=TRACE_TRIES, pause=TRACE_PAUSE):
        for eval_id in eval_ids:
            queue_eval(eval_id, sid)
        entry['evals'] = 'queued'
    else:
        entry['evals'] = 'not run: the chat did not appear in Langfuse (is tracing on for the app under test?)'


def _background(work) -> None:
    task = asyncio.create_task(work)
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


async def _run_case(case: dict, eval_ids: list[str]) -> None:
    entry = BATCH['cases'][case['id']]
    thread_id, started = uuid.uuid4().hex, time.time()
    entry.update(state='running', chat_id=thread_id)
    played = {'log': [{'u': case['first']}], 'turns': 1}
    try:
        played = await batch.converse(case, lambda body: batch.send_to_app(APP_URL, body, batch_headers), thread_id)
        got = batch.check(case, played['events'], played['unanswered'])
    except Exception as error:
        got = {'passed': False, 'outcome': 'error', 'route': [], 'reply': None,
               'checks': [{'ok': False, 'label': 'The simulator could not finish the case', 'detail': f'{type(error).__name__}: {error}'[:200]}]}
    seconds = round(time.time() - started)
    try:
        store.save_chat(thread_id, case['title'], time.time() * 1000, played['log'][-300:])  # the page's own limit and clock (milliseconds)
        store.save_run({'run_id': uuid.uuid4().hex[:12], 'case_id': case['id'], 'title': case['title'], 'group': case['group'], 'seconds': seconds,
                        'chat_id': thread_id, 'at': datetime.now(timezone.utc).isoformat(), **got})
    except (OSError, ValueError):
        entry.update(state='done', passed=False, outcome='error', seconds=seconds, evals='not run: the result could not be saved')
        return
    if not eval_ids:
        evals = 'off'
    elif got['outcome'] == 'error':
        evals = 'not run: the chat errored'
    else:
        evals = 'waiting for the traces'
        _background(auto_evals(entry, thread_id, played['turns'], eval_ids))
    entry.update(state='done', seconds=seconds, evals=evals, **got)


async def _run_all(chosen: list[dict], eval_ids: list[str], parallel: int) -> None:
    try:
        await batch.run_batch(chosen, lambda case: _run_case(case, eval_ids), parallel)
    finally:
        BATCH.update(running=False, finished=time.time())


@app.post('/api/batch')
async def batch_start(request: Request):
    """Run test cases in the background: {"group": "routing", "ids": [...], "parallel": 3, "evals": true | false | [eval ids]}.
    Everything is optional. Only cases that say which agents to expect (expect.route) can run this way."""
    def refuse(message: str, status: int = 400):
        return JSONResponse({'error': message}, status_code=status)

    try:
        body = await request.json()
        group, ids, evals = str(body.get('group', 'routing')), body.get('ids'), body.get('evals', True)
        parallel = max(1, min(int(body.get('parallel', PARALLEL)), MOST_PARALLEL))
    except (ValueError, TypeError, AttributeError):
        return refuse('Send a JSON object; "parallel" is a number.')
    if evals is True or evals is False:
        eval_ids = [e['id'] for e in EVALS] if evals else []
    elif isinstance(evals, list) and all(e in [x['id'] for x in EVALS] for e in evals):
        eval_ids = evals
    else:
        return refuse('"evals" is true, false or a list of: ' + ', '.join(EVAL_BY_ID))
    eval_ids = sorted(eval_ids, key=lambda i: EVAL_BY_ID[i].get('judge') is not False)  # rules first: a slow judge model must not hold them back
    if ids is not None and not isinstance(ids, list):
        return refuse('"ids" is a list of case ids.')
    chosen = [c for c in cases() if c['group'] == group and c.get('expect', {}).get('route') and (ids is None or c['id'] in ids)]
    if not chosen:
        return refuse('No test case to run: this group or these ids have no case with an expected route.')
    if BATCH['running']:
        return refuse('A background run is still going. Wait for it to finish.', 409)
    BATCH['running'] = True  # taken before the first wait, so two requests cannot both start
    problem = await app_ready()
    if problem:
        BATCH['running'] = False
        return refuse(problem, 502)
    BATCH.update(group=group, parallel=parallel, started=time.time(), finished=None,
                 cases={c['id']: {'title': c['title'], 'state': 'waiting'} for c in chosen})
    _background(_run_all(chosen, eval_ids, parallel))
    return {'started': [c['id'] for c in chosen], 'parallel': parallel, 'evals': eval_ids}


@app.get('/api/batch')
async def batch_state():
    """The current or last background run, with each chat's eval results so far."""
    files = _eval_files()
    out = {}
    for case_id, entry in BATCH['cases'].items():
        results = {}
        for ev in EVALS if entry.get('chat_id') else []:
            cell = _cell(ev, entry['chat_id'], *files[ev['id']])
            results[ev['id']] = {'state': cell['state'], 'verdict': cell.get('verdict'), **({'error': cell['error']} if 'error' in cell else {})}
        out[case_id] = {**entry, 'results': results}
    return {**BATCH, 'cases': out, 'eval_queue': queued_total()}


def page(name: str) -> Response:
    html = (HERE / name).read_text('utf-8').replace('__APP_URL__', APP_URL)  # the link from the simulator to the app
    return Response(html, media_type='text/html; charset=utf-8')


def app_page(script: str) -> Response:
    html = (HERE / 'ui' / 'index.html').read_text('utf-8')  # the app's page, byte for byte, plus one script of ours
    return Response(html.replace('</head>', f'<script src="{script}"></script></head>', 1), media_type='text/html; charset=utf-8')


@app.get('/')
def dashboard():
    return page('dashboard.html')


@app.get('/evals')
def evals_page():
    return page('evals.html')


@app.get('/runs')
def runs():
    return page('runs.html')


@app.get('/run/{case_id}')
def run(case_id: str):
    if not CASE_ID.match(case_id) or case_id not in {c['id'] for c in cases()}:
        return JSONResponse({'error': 'Unknown test case.'}, status_code=404)
    return app_page('/sim.js')


@app.get('/chat/{chat_id}')
def saved_chat(chat_id: str):
    if not ID.match(chat_id):
        return JSONResponse({'error': 'Bad chat id.'}, status_code=400)
    return app_page('/replay.js')  # opens a saved test chat, read-only


@app.get('/timeline/{chat_id}')
def timeline(chat_id: str):
    if not ID.match(chat_id):
        return JSONResponse({'error': 'Bad chat id.'}, status_code=400)
    return page('timeline.html')  # who said what, step by step


@app.get('/{path:path}')
def static_file(path: str):
    route = '/' + path
    if route not in STATIC:
        return JSONResponse({'error': 'Not found'}, status_code=404)
    name, mime = STATIC[route]
    return Response((HERE / name).read_bytes(), media_type=f'{mime}; charset=utf-8')


if __name__ == '__main__':
    print(f'Scout simulator: http://127.0.0.1:8100   (app under test: {APP_URL})')
    if AUTO:
        threading.Thread(target=_auto_loop, daemon=True).start()
        print(f'Auto-run: every {AUTO_EVERY} s, chats in Langfuse {", ".join(ENVIRONMENTS)} are evaluated once complete ({AUTO_SETTLE} s quiet)')
    uvicorn.run(app, host='127.0.0.1', port=int(os.getenv('SIM_PORT', '8100')), log_level='warning')
