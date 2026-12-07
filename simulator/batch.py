"""The background fake user: the routing test cases, run against the app's API without a browser, several at once.

converse(case, send, thread_id)   sends the case's message, answers questions with the case's replies, and keeps the chat log
check(case, events, unanswered)   did the coordinator call the agents the case expects, in that order
send_to_app(...)                  one request to the app's /api/chat, read as its stream of events
run_batch(cases, work, parallel)  runs the cases, `parallel` of them at a time
traces_ready(...)                 waits until Langfuse holds the whole chat, so the evals can read it

Saving the runs and starting the evals is server.py's job.
"""
import asyncio
import json

import httpx

AGENTS = ('scout_agent', 'answer_agent')
MAX_TURNS = 8  # no chat of a test case needs more requests than this
POSITION = {'lat': 12.9352, 'lng': 77.6245, 'accuracy_m': 35}  # the same fake position as the browser's fake device (sim.js)


def route_of(events: list[dict]) -> list[str]:
    """The agents the coordinator called, in order. Calling the same one again (after a question) counts once."""
    route = []
    for e in events:
        if e.get('type') == 'tool_call' and e.get('name') in AGENTS and route[-1:] != [e['name']]:
            route.append(e['name'])
    return route


def check(case: dict, events: list[dict], unanswered: str | None) -> dict:
    """{'passed', 'outcome', 'checks', 'route', 'reply'}. 'error' means something broke (the app, the model's limit, the
    place search), so the run says nothing about the routing; 'failed' means the coordinator took another path."""
    want, route = case['expect']['route'], route_of(events)
    checks = []

    def add(ok, label, detail=''):
        checks.append({'ok': bool(ok), 'label': label, 'detail': '' if ok else str(detail)[:200]})

    def reports(name):
        return [e['data'] for e in events if e.get('type') == 'tool_result' and e.get('name') == name and isinstance(e.get('data'), dict)]

    error = next((e for e in events if e.get('type') == 'error'), None)
    add(error is None, 'The chat finished without an error', error and error.get('message'))
    if unanswered is not None:
        add(False, 'Every question had an answer in the test case', unanswered)
    scout, answers = reports('scout_agent'), reports('answer_agent')
    status = scout[-1].get('status') if scout else None
    add(status == 'ready', 'The search finished: scout_agent said ready', f'last report: {status or "none"}')
    add(route == want, 'Route was ' + ' → '.join(want), 'got ' + (' → '.join(route) or 'no agent'))
    if 'answer_agent' in want:
        said = answers[-1].get('status') if answers else None
        add(said == 'answered', 'answer_agent gave an answer', 'it was not called' if said is None else f'it reported {said}')
    passed = all(c['ok'] for c in checks)
    broke = error is not None or status == 'failed' or any(a.get('status') == 'failed' for a in answers)
    reply = next((e.get('text') for e in reversed(events) if e.get('type') == 'message'), None)
    return {'passed': passed, 'outcome': 'passed' if passed else 'error' if broke else 'failed', 'checks': checks, 'route': route, 'reply': reply}


async def converse(case: dict, send, thread_id: str) -> dict:
    """Play one case. `send(body)` is one request to the app, as an async stream of its events. Returns the chat log in the
    shape the chat page saves, every event, how many requests were made, and the question left without an answer (or None)."""
    replies = list(case.get('replies') or [])
    log, events, turns, unanswered = [{'u': case['first']}], [], 0, None
    body = {'thread_id': thread_id, 'message': case['first']}
    while body:
        turns += 1
        fresh = []
        async for event in send(body):
            fresh.append(event)
        if not any(e.get('type') in ('done', 'error') for e in fresh):
            fresh.append({'type': 'error', 'message': 'The reply stopped before it was finished.'})
        events += fresh
        log += [{'ev': e} for e in fresh]
        body = None
        done = next((e for e in reversed(fresh) if e.get('type') == 'done'), {})
        if any(e.get('type') == 'error' for e in fresh) or not done.get('waiting'):
            break
        pause = next((e for e in reversed(fresh) if e.get('type') in ('interrupt', 'browser')), {})
        if turns >= MAX_TURNS:
            unanswered = pause.get('question') or 'the app was still asking'
        elif pause.get('type') == 'browser':
            device = case.get('position')
            answer = {'location': POSITION} if device == 'granted' else {'location_error': 'timeout' if device == 'timeout' else 'denied'}
            body = {'thread_id': thread_id, **answer}
        elif replies:
            text = replies.pop(0)
            log.append({'u': text})
            body = {'thread_id': thread_id, 'message': text}
        else:
            unanswered = pause.get('question') or 'the app is still waiting'
    return {'log': log, 'events': events, 'turns': turns, 'unanswered': unanswered}


async def send_to_app(base_url: str, body: dict, headers, transport=None):
    """The events of one /api/chat request. `headers(fresh)` gives the sign-in headers; fresh=True signs in again. Whatever
    goes wrong comes out as the app's own error events, so the chat log reads the same as on the page."""
    def failed(message):
        return [{'type': 'error', 'message': message}, {'type': 'done', 'waiting': False}]

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=300), transport=transport) as client:
            for second_try in (False, True):
                async with client.stream('POST', base_url + '/api/chat', json=body, headers=await headers(second_try)) as reply:
                    if reply.status_code == 401 and not second_try:  # the session ended, for example the app was restarted
                        continue
                    if reply.status_code != 200:
                        try:
                            message = json.loads(await reply.aread())['error']
                        except (ValueError, KeyError, TypeError):
                            message = f'The app answered {reply.status_code}.'
                        for event in failed(message):
                            yield event
                        return
                    buffer = ''
                    async for text in reply.aiter_text():  # split as the page does: a blank line ends an event
                        *parts, buffer = (buffer + text).split('\n\n')
                        for part in parts:
                            line = next((l for l in part.split('\n') if l.startswith('data: ')), None)
                            try:
                                if line:
                                    yield json.loads(line[6:])
                            except ValueError:
                                continue
                    return
    except httpx.HTTPError as error:
        for event in failed(f'The app under test is not reachable ({type(error).__name__}).'):
            yield event


async def run_batch(cases: list, work, parallel: int) -> None:
    """work(case) for every case, `parallel` at a time. A case that crashes does not stop the others."""
    gate = asyncio.Semaphore(max(1, parallel))

    async def one(case):
        async with gate:
            await work(case)

    await asyncio.gather(*(one(c) for c in cases), return_exceptions=True)


async def traces_ready(session_id: str, turns: int, fetch, tries: int = 30, pause: float = 10.0) -> bool:
    """True once Langfuse holds the chat: one "Coordinator" run per request, and no new observation since the last look.
    `fetch(session_id)` returns the session's observations (it blocks, so it runs in a thread)."""
    seen = None
    for _ in range(tries):
        try:
            found = await asyncio.to_thread(fetch, session_id)
        except Exception:  # Langfuse busy or unreachable for a moment: look again
            found = []
        if sum(o.get('name') == 'Coordinator' for o in found) >= turns and len(found) == seen:
            return True
        seen = len(found)
        await asyncio.sleep(pause)
    return False
