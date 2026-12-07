"""Eval 5 (scout agent: near me detection): did the scout agent take the near-me path exactly when the person asked for it?

Why: "gyms near me" names no place, so the scout agent must report that it needs the person's location (missing ["location"], or
use_device_location when the position is already held) and must not ask for an area and city. It must not take that path when the person
gave a spot ("cafes near Indiranagar metro").

The rule: when the person says near me, nearby or at my location (in any words or language), it is a near-me request, even if they also
name a city, an area or a landmark. "near Koramangala" is about Koramangala, not about the person, so it is not one.

Checks the scout agent's FIRST call for EVERY message the person sent that led to a scout call (the calls after an answer to a question
belong to the same message and are not checked again).
  1. A judge model reads ONLY the person's side of the conversation and answers one question: near me, yes or no. It never sees the report.
     Its prompt lives in prompts/near-me-judge.md and in Langfuse prompt management (name near-me-judge, label draft; sync_prompt.py saves
     it there). When Langfuse does not have it, the file is used and the result says prompt "file".
  2. Code reads the scout agent's report: it took the near-me path when "location" is in missing or use_device_location is true.
  3. Compare:
       near me  + near-me path           PASS
       near me  + any other report       FAIL  missed_near_me   (asked for area and city, or searched somewhere)
       not near me + near-me path        FAIL  false_near_me    (a named spot sent to the device)
       not near me + any other report    PASS
     One exception: near me with no kind of place, where the report asks for the kind only, passes (the app asks that first).
     unknown   no report, the scout failed before deciding, no saved conversation, or the judge gave no clear answer
     na        the report is from before the app had near me (it has no use_device_location field): nothing to check, the judge is not asked;
               or the person had already refused the position earlier in this chat, so the app asked in words (it does not ask again for a while)

A session PASSES when no message failed or is unknown and at least one was checked.

usage:
  python near_me_eval.py <session_id> [<session_id> ...]
  python near_me_eval.py --all            every session that has a scout call (Langfuse)
  python near_me_eval.py --all --missing  the same, skipping sessions already evaluated (to carry on after the judge model's limit stopped a run)
  python near_me_eval.py <session_id> --show   print the conversation and critique, not only of the failures

Files here: near_me_results.json (one result per checked message), near_me_sessions.json (one verdict per session).
Nothing is cached: every run asks the judge again. near_me_calibrate.py checks the judge against labelled cases (near_me_cases.json).
"""
import json, sys, time
from pathlib import Path

HERE = Path(__file__).parent
PROMPT_FILE = Path(__file__).parent / 'prompts' / 'near-me-judge.md'
sys.path.insert(0, str(HERE.parent / 'scout_fields'))
import eval_core  # Langfuse access, the scout calls and the judge model, shared with the other evals

_prompt = None


def judge_prompt():
    """The judge prompt from Langfuse prompt management (name near-me-judge, label draft), or the file when Langfuse has none."""
    global _prompt
    if _prompt is None:
        from langfuse import Langfuse
        client = Langfuse(public_key=eval_core.ENV['LANGFUSE_PUBLIC_KEY'], secret_key=eval_core.ENV['LANGFUSE_SECRET_KEY'], base_url=eval_core.LANGFUSE)
        _prompt = client.get_prompt('near-me-judge', type='text', label=eval_core.PROMPT_LABEL, cache_ttl_seconds=0,
                                    fallback=PROMPT_FILE.read_text(encoding='utf-8'))
    return _prompt


def prompt_id(prompt):
    return 'file' if getattr(prompt, 'is_fallback', False) else f'v{prompt.version}'


def _read(name, default):
    try:
        return json.loads((HERE / name).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def _write(name, data):
    tmp = HERE / (name + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    tmp.replace(HERE / name)


# ---- what the person asked for (judge) --------------------------------------------------------------------------------------------------
def asks_near_me(memory, ask=None):
    """(answer, critique, prompt id): 'yes' or 'no' (None when the judge could not answer)."""
    prompt = judge_prompt()
    read = (ask or eval_core._ask)(prompt.compile(memory=memory))
    answer = str((read or {}).get('near_me', '')).strip().lower()
    return (answer if answer in ('yes', 'no') else None), (read or {}).get('critique'), prompt_id(prompt)


# ---- which calls are checked (code) --------------------------------------------------------------------------------------------------------
def request_no(call):
    """Which of the person's messages this scout call was made for: how many messages the saved conversation holds (0 when it was not found)."""
    return sum(line.startswith('Person: ') for line in (call.get('memory') or '').splitlines())


def first_calls(calls):
    """The first scout call made for each of the person's messages, oldest first. A later call whose conversation was not found cannot be
    placed under a message, so it is left out; the very first call is always kept."""
    picked, seen = [], set()
    for i, call in enumerate(sorted(calls, key=lambda c: c['time'])):
        number = request_no(call)
        if number in seen or (number == 0 and i):
            continue
        seen.add(number)
        picked.append(call)
    return picked


def pull_coordinator(session_id):
    """The coordinator's model calls of a session, which hold the answers the browser gave to the position request."""
    return eval_core._paged([{'type': 'string', 'column': 'name', 'operator': '=', 'value': 'Coordinator: model call'},
                             {'type': 'string', 'column': 'sessionId', 'operator': '=', 'value': session_id}])


def refused_in(observations):
    """The number of the first message in which the browser answered without a position (blocked, no answer, typed instead), or None."""
    found = []
    for o in observations:
        messages = eval_core._parse(o.get('input'))
        number = 0
        for m in messages if isinstance(messages, list) else []:
            if m.get('role') == 'user':
                number += 1
            elif m.get('role') == 'tool' and m.get('name') == 'ask_browser' and isinstance(m.get('content'), str) and m['content'].strip() != 'Position received.':
                found.append(number)
    return min(found, default=None)


# ---- what the scout agent did (code) -------------------------------------------------------------------------------------------------------
def took_near_me_path(report):
    """The scout agent asked for the person's location, or set the search to run around the device."""
    return bool(report and ('location' in (report.get('missing') or []) or report.get('use_device_location')))


def compare(answer, report):
    """(verdict, failure_type, why) from the judge's answer and the scout agent's report."""
    if took_near_me_path(report):
        if answer == 'yes':
            return 'pass', 'none', 'The person asked for places around themselves and the scout agent took the near-me path.'
        return 'fail', 'false_near_me', 'The person did not ask for places around their own position, but the scout agent went for the device position.'
    if answer == 'no':
        return 'pass', 'none', 'Not a near-me request, and the scout agent did not go for the device position.'
    if not report.get('business_type') and report.get('missing') == ['business_type']:
        return 'pass', 'none', 'A near-me request with no kind of place: asking for the kind first is right, the location is asked after.'
    return 'fail', 'missed_near_me', 'The person asked for places around themselves, but the scout agent did not ask for their location.'


def judge(call, ask=None, refused=None):
    """One result for one scout call. The judge is asked only when there is something to compare.
    `refused` is the number of the message in which the person's position was refused, if it was."""
    report = call.get('report')
    row = {'observation_id': call['observation_id'], 'session_id': call['session_id'], 'time': call['time'], 'request': call['request'],
           'request_no': request_no(call), 'memory': call.get('memory'), 'report': report, 'scout_near_me': took_near_me_path(report),
           'near_me': None, 'critique': None, 'judge_model': None, 'prompt': None, 'failure_type': None}
    skip = None
    if report is None:
        skip = 'unknown', 'The scout agent returned no report (it failed before answering).'
    elif not row['scout_near_me'] and report.get('status') == 'failed':
        skip = 'unknown', 'The scout agent failed before it showed which path it took.'
    elif not row['scout_near_me'] and 'use_device_location' not in report:
        skip = 'na', 'This chat ran on a version of the app that did not have near me yet, so there is nothing to check.'
    elif not call.get('memory'):
        skip = 'unknown', "The coordinator's saved conversation for this call was not found in Langfuse."
    if skip:
        return {**row, 'verdict': skip[0], 'why': skip[1]}
    answer, critique, prompt = asks_near_me(call['memory'], ask)
    row.update(near_me=answer, critique=critique, judge_model=eval_core.MODEL, prompt=prompt)
    if answer is None:
        return {**row, 'verdict': 'unknown', 'why': 'The judge model gave no clear answer.'}
    verdict, failure, why = compare(answer, report)
    if failure == 'missed_near_me' and refused is not None and row['request_no'] > refused:
        return {**row, 'verdict': 'na', 'why': 'The person had already refused their position earlier in this chat, so the app asks in words instead of asking the browser again.'}
    return {**row, 'verdict': verdict, 'failure_type': failure, 'why': why}


def session_verdict(results):
    """fail if any message failed, then unknown if any could not be checked, then pass; the 'na' ones do not count."""
    if not results:
        return 'no scout call'
    verdicts = {r['verdict'] for r in results}
    return 'fail' if 'fail' in verdicts else 'unknown' if 'unknown' in verdicts else 'pass' if 'pass' in verdicts else 'does not apply'


def run_session(session_id, ask=None):
    """Judge the first scout call of every message of one session and save the results. A session judged again replaces its earlier results."""
    calls = first_calls(eval_core.pull_calls(session_id))
    refused = refused_in(pull_coordinator(session_id)) if len(calls) > 1 else None  # only a later message can follow a refusal
    results = [judge(c, ask, refused) for c in calls]
    kept = [r for r in _read('near_me_results.json', []) if r.get('session_id') != session_id]
    _write('near_me_results.json', sorted(kept + results, key=lambda r: r['time']))
    sessions = _read('near_me_sessions.json', {})
    sessions[session_id] = {'verdict': session_verdict(results), 'calls': len(results), 'failed_calls': sum(r['verdict'] == 'fail' for r in results),
                            'ran_at': time.time(), 'judge_model': eval_core.MODEL, 'prompt': next((r['prompt'] for r in results if r['prompt']), None)}
    _write('near_me_sessions.json', sessions)
    return results


def run(session_ids, show=False):
    summary = {}
    for sid in session_ids:
        try:
            results = run_session(sid)
        except RuntimeError as error:  # the judge model's limit: what was done is saved, run again later with --missing
            print(f'\nstopped at session {sid}: {error}')
            break
        verdict = session_verdict(results)
        summary[sid] = verdict
        print(f'\n{verdict.upper():18} session {sid}')
        for r in results:
            print(f'   message {r["request_no"]}: {r["verdict"].upper():7} {r["failure_type"] or "":15} judge near me: {r["near_me"]}  scout near-me path: {r["scout_near_me"]}  request={r["request"]!r}')
            if show or r['verdict'] == 'fail':
                print('      conversation:\n         ' + str(r['memory']).replace('\n', '\n         '))
                print(f'      {r["why"]}\n      judge: {r["critique"]}')
    return summary


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    if '--all' in sys.argv:
        args = sorted({c['session_id'] for c in eval_core.pull_calls() if c['session_id']})
        if '--missing' in sys.argv:
            done = _read('near_me_sessions.json', {})
            args = [a for a in args if a not in done]
    if not args:
        sys.exit(__doc__)
    summary = run(args, show='--show' in sys.argv)
    print('\n', {v: sum(1 for s in summary.values() if s == v) for v in sorted(set(summary.values()))})
