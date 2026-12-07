"""Eval 4 (coordinator -> scout agent): at every step, did the coordinator call the scout agent when it should, and only then?

Why: the coordinator must hand every place search to the scout agent. In session 427742b37e884a4e980855e971ce2f74 the person had given the
business type, the area and the city, yet the coordinator asked them again and finally only replied in text. It never called the scout agent
again. Eval 3 judges the scout calls that were made, so a call that never happened is not seen by it. This eval looks for those.

For EVERY coordinator model call in a Langfuse session (the observations named "Coordinator: model call"):
  1. What the coordinator was reacting to is read from the conversation it was given (the model call's input in Langfuse). The LAST thing in it is
       person_message   the person's message          -> the judge model decides: does it call for a place search?
       person_answer    the person's answer to a question the coordinator relayed -> the judge model decides: does it continue a place search?
       scout_report     the scout agent's report had just come back -> the coordinator must relay it (ask the person, or reply), so no
                        new scout call is expected. Decided by rule, no model is asked.
       browser_answer   the person's browser answered the position request (near me): allowed, blocked or no answer -> the coordinator must
                        call the scout agent again, so a call is expected. Decided by rule, no model is asked. When the person typed a place
                        instead of answering, that is a person_answer (the words they typed) and the judge model decides, like for any answer.
       answer_report    the answer agent's result had come back. With words for the person, those are the reply (the app ends the turn there),
                        so no scout call is expected. Without words the call is NOT JUDGED (verdict na, it does not count). Decided by rule.
  2. What the coordinator did is read from the same model call's output in Langfuse: did it call scout_agent?
  3. Compare the two:
       should call + called          PASS
       should call + did not         FAIL  not_called      (it asked the person or replied in text instead of handing over)
       should not call + did not     PASS
       should not call + called      FAIL  called_wrongly  (a scout search for something that does not call for one, or a second search
                                                            where the coordinator had to relay the report)
A session PASSES only if every judged coordinator model call passes. One failing call fails the session.

Follow-ups and the answer agent. A question or follow-up about places already found ("which one opens earliest?") now belongs to the app's
answer_agent. Chats saved before the app had it sent such a follow-up to the scout agent. So each model call is judged by the rules of the app
that made it, read from the tools that call was offered (has_answer_agent):
       offered answer_agent         a follow-up about found places is NOT for the scout agent   prompt scout-call-judge
       not offered (older chats)    such a follow-up IS for the scout agent                     prompt scout-call-judge-before-answer-agent
This eval asks about the scout agent only. Whether answer_agent was called when it should be is not checked here (that is eval 7).

The judge sees the conversation up to that call and nothing the coordinator did afterwards, so it cannot lean on the coordinator's choice. It
answers one question ("should the coordinator call the scout agent now?") with a critique first. Its prompts live in prompts/ and in Langfuse
prompt management under the same names; sync_prompt.py saves them there. scout_call_calibrate.py checks the judge against labelled cases
(scout_call_cases.json).

usage:
  python scout_call_eval.py <session_id> [<session_id> ...]
  python scout_call_eval.py --all            every session that has a coordinator model call (Langfuse)
  python scout_call_eval.py --all --missing  the same, skipping sessions already evaluated (to carry on after the judge model's limit stopped a run)
  python scout_call_eval.py <session_id> --show   print the conversation and critique of every call, not only of the failures

Files here: scout_call_results.json (one result per coordinator model call), scout_call_sessions.json (one verdict per session).
Nothing is cached: every run asks the judge again.
"""
import json, sys, time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / 'scout_fields'))
sys.path.insert(0, str(HERE.parent / 'coordinator_handoff'))
import eval_core  # Langfuse access and the judge model, shared with the other evals
from memory_lines import render_memory, typed_text  # the coordinator's saved conversation as plain lines; the words a person typed to the browser request

COORDINATOR_CALL = 'Coordinator: model call'  # the name the app gives every model call of the coordinator (app/coordinator.py)
# The judge has one prompt per set of rules the coordinator ran on. Which one a model call gets is read from the tools it was offered.
JUDGE_PROMPT = 'scout-call-judge'  # offered answer_agent: a follow-up about places already found goes to it, not to the scout agent
OLD_JUDGE_PROMPT = 'scout-call-judge-before-answer-agent'  # chats saved before the answer agent: such a follow-up goes to the scout agent
_prompts = {}


def judge_prompt(name=JUDGE_PROMPT):
    """A judge prompt from Langfuse prompt management (label draft). Save the files in prompts/ there with sync_prompt.py."""
    if name not in _prompts:
        from langfuse import Langfuse
        client = Langfuse(public_key=eval_core.ENV['LANGFUSE_PUBLIC_KEY'], secret_key=eval_core.ENV['LANGFUSE_SECRET_KEY'], base_url=eval_core.LANGFUSE)
        _prompts[name] = client.get_prompt(name, type='text', label=eval_core.PROMPT_LABEL, cache_ttl_seconds=0)
    return _prompts[name]


def prompt_for(offered_answer_agent):
    """(prompt, its name in words for the results) for a model call that was, or was not, offered the answer agent."""
    if offered_answer_agent:
        prompt = judge_prompt(JUDGE_PROMPT)
        return prompt, f'v{prompt.version}'
    prompt = judge_prompt(OLD_JUDGE_PROMPT)
    return prompt, f'v{prompt.version} (rules from before the answer agent)'


def _read(name, default):
    try:
        return json.loads((HERE / name).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def _write(name, data):
    tmp = HERE / (name + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    tmp.replace(HERE / name)


def _text(content):
    return content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)


# ---- what the coordinator was reacting to -------------------------------------------------------------------------------------------------
def _definition(m):
    """True for a tool definition: Langfuse lists the tools a model call was offered in its input, after the chat, as tool messages with a dict as content."""
    return m.get('role') == 'tool' and isinstance(m.get('content'), dict)


def has_answer_agent(messages) -> bool:
    """True when that model call was offered the answer_agent tool. A chat saved before the app had the answer agent was not."""
    return any(_definition(m) and (m['content'].get('function') or {}).get('name') == 'answer_agent' for m in messages or [])


def trigger_of(messages):
    """(kind, latest) for the LAST thing in the conversation the coordinator was given.
    The system prompt and the tool definitions do not count (see _definition).
    kind and latest: person_message / person_answer with the person's words; scout_report with its status; answer_report with True when the
    answer agent returned words for the person and False when it did not; browser_answer with the browser's sentence; other with None."""
    for m in reversed(messages or []):
        role, content = m.get('role'), m.get('content')
        if role == 'system' or _definition(m):
            continue
        if role == 'user':
            return 'person_message', _text(content)
        if role == 'tool' and m.get('name') == 'ask_user':
            return 'person_answer', _text(content)
        if role == 'tool' and m.get('name') == 'ask_browser':  # near me: the answer to the browser's position request
            typed = typed_text(_text(content))
            return ('person_answer', typed) if typed is not None else ('browser_answer', _text(content).strip())
        if role == 'tool' and m.get('name') == 'scout_agent':
            report = eval_core._parse(content)
            return 'scout_report', report.get('status') if isinstance(report, dict) else None
        if role == 'tool' and m.get('name') == 'answer_agent':  # the app ends the turn when it holds words (RelayAnswer), so this is rare
            result = eval_core._parse(content)
            words = result.get('answer') if isinstance(result, dict) else None
            return 'answer_report', isinstance(words, str) and bool(words.strip())
        return 'other', None  # an assistant message last: the coordinator is continuing its own turn
    return 'other', None


# ---- what the coordinator did -------------------------------------------------------------------------------------------------------------
def action_of(output):
    """(called_scout, a plain description of what the model call did) from the model call's output in Langfuse."""
    calls = output.get('tool_calls') or []
    for c in calls:
        if c.get('name') == 'scout_agent':
            return True, f'Called the scout agent: "{(c.get("args") or {}).get("request")}"'
    for c in calls:
        if c.get('name') == 'answer_agent':
            return False, f'Called the answer agent: "{(c.get("args") or {}).get("question")}"'
    for c in calls:
        if c.get('name') == 'ask_user':
            return False, f'Asked the person: "{(c.get("args") or {}).get("question")}"'
    for c in calls:
        if c.get('name') == 'ask_browser':
            return False, "Asked the person's browser for their position"
    if calls:
        return False, 'Called ' + ', '.join(str(c.get('name')) for c in calls)
    text = _text(output.get('content') or '').strip()
    return False, f'Replied to the person in text: "{text}"' if text else 'Said nothing (an empty reply, no tool call)'


def pull_calls(session_id=None):
    """Every coordinator model call that has an output, oldest first, with what it was reacting to and what it did.
    A model call without an output (it failed and was retried) made no decision and is left out."""
    flt = [{'type': 'string', 'column': 'name', 'operator': '=', 'value': COORDINATOR_CALL}]
    if session_id:
        flt.append({'type': 'string', 'column': 'sessionId', 'operator': '=', 'value': session_id})
    calls = []
    for o in sorted(eval_core._paged(flt), key=lambda o: o['startTime']):
        inp, out = eval_core._parse(o.get('input')), eval_core._parse(o.get('output'))
        if not isinstance(inp, list) or not isinstance(out, dict):
            continue
        kind, latest = trigger_of(inp)
        called, did = action_of(out)
        calls.append({'call_id': o['id'], 'session_id': o.get('sessionId'), 'time': o['startTime'], 'trigger': kind, 'latest': latest,
                      'memory': render_memory(inp), 'did': did, 'called_scout': called, 'answer_agent': has_answer_agent(inp)})
    return calls


# ---- should it have called? ---------------------------------------------------------------------------------------------------------------
def not_judged(call):
    """True for an answer agent result without words: the coordinator is left to decide what to say, and this eval has no rule for that."""
    return call['trigger'] == 'answer_report' and not call['latest']


def expected_call(call, ask=None):
    """(answer, source, critique): 'yes' or 'no' (None when the call is not judged or the judge could not answer), who decided it, and why.
    A report that just came back is decided by rule; a person's words are decided by the judge model, with the rules of the app that made the
    call (call['answer_agent']: was it offered the answer agent)."""
    if not_judged(call):
        return None, 'rule', 'The answer agent returned no words. What the coordinator should do then is not judged here.'
    if call['trigger'] == 'answer_report':
        return 'no', 'rule', ('The answer agent had just returned its words, and they are the reply to the person. A scout search is not expected here.')
    if call['trigger'] == 'scout_report':
        return 'no', 'rule', (f'The scout agent had just reported (status {call["latest"]}). The coordinator\'s job now is to relay it: ask the person the '
                              'question the scout agent needs answered, or tell them what was found, or what went wrong. A new scout search is not expected here.')
    if call['trigger'] == 'browser_answer':
        return 'yes', 'rule', (f'The browser had just answered the position request ("{call["latest"]}"). The coordinator must now call the scout agent again: '
                               'it searches around the person when the position was allowed, or asks for the area and city in words when it was not.')
    if call['trigger'] not in ('person_message', 'person_answer'):
        return None, 'rule', 'The conversation does not end with the person or an agent, so there is nothing to decide.'
    prompt, label = prompt_for(call.get('answer_agent'))
    read = (ask or eval_core._ask)(prompt.compile(memory=call['memory'], latest=call['latest'], trigger=call['trigger']))
    answer = str((read or {}).get('should_call_scout', '')).strip().lower()
    return (answer if answer in ('yes', 'no') else None), f'judge {eval_core.MODEL}, prompt {label}', (read or {}).get('critique')


def verdict_of(expected, called):
    """(verdict, failure_type) from what was expected and what happened."""
    if expected is None:
        return 'unknown', None
    if expected == 'yes':
        return ('pass', 'none') if called else ('fail', 'not_called')
    return ('fail', 'called_wrongly') if called else ('pass', 'none')


def judge(call, ask=None):
    expected, source, critique = expected_call(call, ask)
    verdict, failure = ('na', None) if not_judged(call) else verdict_of(expected, call['called_scout'])
    return {**call, 'expected': expected, 'source': source, 'critique': critique, 'verdict': verdict, 'failure_type': failure}


def session_verdict(results):
    """pass only when every judged coordinator model call passed; one fail fails the session; a call the judge could not answer makes it
    unknown. A call that is not judged (verdict na) does not count."""
    if not results:
        return 'no coordinator call'
    judged = [r['verdict'] for r in results if r['verdict'] != 'na']
    if 'fail' in judged:
        return 'fail'
    if not judged:
        return 'does not apply'
    return 'pass' if all(v == 'pass' for v in judged) else 'unknown'


def run_session(session_id, ask=None):
    """Judge every coordinator model call of one session and save the results. Returns the per-call results."""
    results = [judge(c, ask) for c in pull_calls(session_id)]
    merged = {r['call_id']: r for r in _read('scout_call_results.json', [])}
    merged.update({r['call_id']: r for r in results})
    _write('scout_call_results.json', sorted(merged.values(), key=lambda r: r['time']))
    sessions = _read('scout_call_sessions.json', {})
    rules = sorted({r['answer_agent'] for r in results}, reverse=True) or [True]  # a chat that spans the app update used both prompts
    sessions[session_id] = {'verdict': session_verdict(results), 'calls': len(results), 'failed_calls': sum(r['verdict'] == 'fail' for r in results),
                            'ran_at': time.time(), 'judge_model': eval_core.MODEL, 'prompt': ' and '.join(prompt_for(r)[1] for r in rules)}
    _write('scout_call_sessions.json', sessions)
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
        print(f'\n{verdict.upper():18} session {sid}  ({len(results)} coordinator model call(s))')
        for i, r in enumerate(results, 1):
            want = {'yes': 'should call', 'no': 'no call needed', None: 'undecided'}[r['expected']]
            want = 'not judged' if r['verdict'] == 'na' else want
            print(f'   call {i}: {r["verdict"].upper():7} {r["failure_type"] or "":14} after {r["trigger"]:14} {want:15} {r["did"][:90]}')
            if show or r['verdict'] not in ('pass', 'na'):
                print('      conversation:\n         ' + r['memory'].replace('\n', '\n         '))
                print(f'      decided by {r["source"]}: {r["critique"]}')
    return summary


if __name__ == '__main__':
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    if '--all' in sys.argv:
        args = sorted({c['session_id'] for c in pull_calls() if c['session_id']})
        if '--missing' in sys.argv:
            done = _read('scout_call_sessions.json', {})
            args = [a for a in args if a not in done]
    if not args:
        sys.exit(__doc__)
    summary = run(args, show='--show' in sys.argv)
    print('\n', {v: sum(1 for s in summary.values() if s == v) for v in sorted(set(summary.values()))})
