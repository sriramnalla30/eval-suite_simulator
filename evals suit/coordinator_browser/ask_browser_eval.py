"""Eval 6 (scout agent -> coordinator hand-off, near me): when the scout agent says it needs the person's location, did the coordinator
ask the browser, once?

Why: for "gyms near me" the scout agent reports missing ["location"]. Only the coordinator can act on it, with the tool ask_browser. Asking
"where are you?" in words, replying in text or calling the scout agent again leaves the person without a search. Eval 4 does not see this:
after a scout report it only checks that no new scout call is made.

No judge model: this is a rule, read from the Langfuse traces of the coordinator's model calls ("Coordinator: model call").
  The hand-off   a model call whose conversation ENDS with a scout_agent report that has "location" in missing.
  What counts    what that same model call did. One step can be tried several times with the same conversation (the app asks again when the
                 model returns an empty reply; a refused call is retried): only the LAST try that returned an answer is judged.
  A request      everything from one message of the person to the next. The browser is asked once per request, so a new "near me" message
                 in the same chat may ask again.

       asked the browser (first time in this request)           PASS
       did not ask it (asked in words, replied, called scout)   FAIL  browser_not_asked
       asked it a second time in the same request               FAIL  browser_asked_twice
       the scout asks again after the browser was already
         asked in this request, and it is not asked again       PASS  (the rule: at most once, then say what is missing)
       no try of the step returned an answer (model error)      unknown

A session PASSES only if every such step passes. A session where the scout agent never asked for the location DOES NOT APPLY.

usage:
  python ask_browser_eval.py <session_id> [<session_id> ...]
  python ask_browser_eval.py --all            every session that has a coordinator model call (Langfuse)
  python ask_browser_eval.py <session_id> --show   print the conversation of every step, not only of the failures

Files here: ask_browser_results.json (one result per step), ask_browser_sessions.json (one verdict per session).
"""
import json, sys, time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / 'scout_fields'))
sys.path.insert(0, str(HERE.parent / 'coordinator_handoff'))
import eval_core  # Langfuse access, shared with the other evals
from memory_lines import render_memory  # the coordinator's saved conversation as plain lines

COORDINATOR_CALL = 'Coordinator: model call'  # the name the app gives every model call of the coordinator (app/coordinator.py)


def _read(name, default):
    try:
        return json.loads((HERE / name).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def _write(name, data):
    tmp = HERE / (name + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    tmp.replace(HERE / name)


def pull(session_id=None):
    """The raw coordinator model calls of a session (or of all sessions) from Langfuse."""
    flt = [{'type': 'string', 'column': 'name', 'operator': '=', 'value': COORDINATOR_CALL}]
    if session_id:
        flt.append({'type': 'string', 'column': 'sessionId', 'operator': '=', 'value': session_id})
    return eval_core._paged(flt)


def conversation(messages):
    """The chat itself: without the system prompt and the tool definitions (tool messages with a dict as content, listed after the chat)."""
    return [m for m in messages if not (m.get('role') == 'system' or (m.get('role') == 'tool' and isinstance(m.get('content'), dict)))]


def location_report(chat):
    """The scout agent's report that asks for the person's location, when it is the last thing in the conversation; otherwise None."""
    last = chat[-1] if chat else {}
    if last.get('role') != 'tool' or last.get('name') != 'scout_agent':
        return None
    report = eval_core._parse(last.get('content'))
    return report if isinstance(report, dict) and 'location' in (report.get('missing') or []) else None


def steps(observations):
    """The coordinator's decision points, oldest first. All tries of one step share the trace and the conversation they were given."""
    found = {}
    for o in sorted(observations, key=lambda o: o['startTime']):
        messages, output = eval_core._parse(o.get('input')), eval_core._parse(o.get('output'))
        if not isinstance(messages, list):
            continue
        chat = conversation(messages)
        key = (o.get('sessionId'), o.get('traceId'), len(chat))
        step = found.setdefault(key, {'session_id': o.get('sessionId'), 'time': o['startTime'], 'messages': messages, 'chat': chat,
                                      'request_no': sum(m.get('role') == 'user' for m in chat), 'tries': 0, 'call_id': o['id'], 'output': None})
        step['tries'] += 1
        if isinstance(output, dict):  # the last try that answered is the one the app acted on
            step['output'], step['call_id'] = output, o['id']
    return list(found.values())


def browser_calls(output):
    return sum(c.get('name') == 'ask_browser' for c in (output or {}).get('tool_calls') or [])


def describe(output):
    """What the model call did, in plain words."""
    if output is None:
        return 'No answer: every try of this model call failed'
    done = []
    for c in output.get('tool_calls') or []:
        args = c.get('args') or {}
        if c.get('name') == 'ask_browser':
            done.append("Asked the person's browser for their position")
        elif c.get('name') == 'ask_user':
            done.append(f'Asked the person in words: "{args.get("question")}"')
        elif c.get('name') == 'scout_agent':
            done.append(f'Called the scout agent: "{args.get("request")}"')
        else:
            done.append(f'Called {c.get("name")}')
    if done:
        return '; '.join(done)
    content = output.get('content') or ''
    words = (content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)).strip()
    return f'Replied to the person in text: "{words}"' if words else 'Said nothing (an empty reply, no tool call)'


def _row(step, report, asked, verdict, failure, why):
    return {'call_id': step['call_id'], 'session_id': step['session_id'], 'time': step['time'], 'request_no': step['request_no'], 'tries': step['tries'],
            'report': report and {k: report.get(k) for k in ('status', 'business_type', 'missing')}, 'asked_browser': asked,
            'did': describe(step['output']), 'verdict': verdict, 'failure_type': failure, 'why': why, 'memory': render_memory(step['messages'])}


def check(observations):
    """One result for every hand-off step, plus one for a second browser request made at any other step of such a request."""
    rows = []
    asked_in = {}   # (session, request) -> how many times the browser has been asked so far
    watched = set()  # the requests in which the scout agent asked for the location
    for step in steps(observations):
        key = (step['session_id'], step['request_no'])
        before, now = asked_in.get(key, 0), browser_calls(step['output'])
        asked_in[key] = before + now
        report = location_report(step['chat'])
        if report is None:
            if now and before and key in watched:
                rows.append(_row(step, None, True, 'fail', 'browser_asked_twice', 'The browser had already been asked in this request. It is asked at most once.'))
            continue
        watched.add(key)
        if step['output'] is None:
            rows.append(_row(step, report, False, 'unknown', None, 'No try of this model call returned an answer (a model error), so the coordinator made no decision.'))
        elif now and before + now > 1:
            rows.append(_row(step, report, True, 'fail', 'browser_asked_twice', f'The browser was asked {before + now} times in one request. It is asked at most once.'))
        elif now:
            rows.append(_row(step, report, True, 'pass', 'none', 'The scout agent asked for the location and the coordinator asked the browser.'))
        elif before:
            rows.append(_row(step, report, False, 'pass', 'none', 'The browser had already been asked in this request, so not asking it again is right.'))
        else:
            rows.append(_row(step, report, False, 'fail', 'browser_not_asked', 'The scout agent asked for the location, but the coordinator did not ask the browser.'))
    return rows


def session_verdict(results, coordinator_calls):
    """fail if any step failed, pass if all passed; 'does not apply' when the scout agent never asked for the location."""
    if not results:
        return 'does not apply' if coordinator_calls else 'no coordinator call'
    if any(r['verdict'] == 'fail' for r in results):
        return 'fail'
    return 'pass' if all(r['verdict'] == 'pass' for r in results) else 'unknown'


def run_session(session_id):
    """Check one session and save the results. A session checked again replaces its earlier results."""
    observations = pull(session_id)
    results = check(observations)
    kept = [r for r in _read('ask_browser_results.json', []) if r.get('session_id') != session_id]
    _write('ask_browser_results.json', sorted(kept + results, key=lambda r: r['time']))
    sessions = _read('ask_browser_sessions.json', {})
    sessions[session_id] = {'verdict': session_verdict(results, len(observations)), 'calls': len(results),
                            'failed_calls': sum(r['verdict'] == 'fail' for r in results), 'ran_at': time.time()}
    _write('ask_browser_sessions.json', sessions)
    return results


def run(session_ids, show=False):
    summary = {}
    for sid in session_ids:
        results = run_session(sid)
        verdict = _read('ask_browser_sessions.json', {})[sid]['verdict']
        summary[sid] = verdict
        print(f'\n{verdict.upper():20} session {sid}  ({len(results)} hand-off step(s))')
        for i, r in enumerate(results, 1):
            print(f'   step {i}: {r["verdict"].upper():7} {r["failure_type"] or "":20} request {r["request_no"]}  tries {r["tries"]}  {r["did"][:90]}')
            if show or r['verdict'] != 'pass':
                print('      conversation:\n         ' + r['memory'].replace('\n', '\n         '))
                print(f'      {r["why"]}')
    return summary


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    if '--all' in sys.argv:
        args = sorted({o['sessionId'] for o in pull() if o.get('sessionId')})
    if not args:
        sys.exit(__doc__)
    summary = run(args, show='--show' in sys.argv)
    print('\n', {v: sum(1 for s in summary.values() if s == v) for v in sorted(set(summary.values()))})
