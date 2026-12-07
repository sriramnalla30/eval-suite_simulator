"""Eval 7 (coordinator -> answer agent): at every step, did the coordinator call answer_agent when it should, and only then?

Why: a question about places already found in the chat (which opens earliest, the phone number of the second one, what did I ask) must go to the
answer agent, which reads the saved results. A reply in the coordinator's own words, or a new search, does not answer it. And answer_agent must
not be called for anything else. This is the other half of eval 4 (the scout agent). It only checks whether the call was made: not whether the
answer is right, and not whether the question or the search ids passed to answer_agent are right.

For EVERY coordinator model call in a Langfuse session (the observations named "Coordinator: model call"):
  0. Was the answer agent offered to that model call (it is listed in the call's input)? No: a chat from before the answer agent existed, so the
       call does not apply: neither a pass nor a fail.
  1. What the coordinator was reacting to is read from the conversation it was given (eval 4's trigger_of). The LAST thing in it is
       person_message   the person's message                -> the judge model decides: is it a question about places already found, or the chat?
       person_answer    the person's answer to a question   -> the judge model decides the same
       scout_report     the scout agent's report had just come back      -> not needed. By rule, no model is asked (rule_after_a_scout_report)
       browser_answer   the browser answered the position request        -> not needed (the coordinator searches again). By rule
       answer_report    answer_agent had just come back with words       -> not needed. By rule
                        answer_agent had just come back without words    -> the call is not judged
  2. What the coordinator did is read from the same model call's output in Langfuse: did it call answer_agent?
  3. Compare the two:
       needed + called          PASS
       needed + did not         FAIL  not_called      (it searched again, asked, or replied in text instead)
       not needed + did not     DOES NOT APPLY        (a search, thanks, a relayed report...: not a question for the answer agent)
       not needed + called      FAIL  called_wrongly
A session PASSES only if every judged call passes. One failing call fails the session. A session in which no call applies "does not apply":
it never had a question for the answer agent, and never called it wrongly.

The judge sees the conversation up to that call and nothing the coordinator did afterwards, so it cannot lean on the coordinator's choice. It
answers one question ("should the coordinator call answer_agent now?") with a critique first. Its prompt lives in prompts/answer-call-judge.md
and in Langfuse prompt management (name answer-call-judge); sync_prompt.py saves it there. answer_call_calibrate.py checks the judge against
labelled cases (answer_call_cases.json).

usage:
  python answer_call_eval.py <session_id> [<session_id> ...]
  python answer_call_eval.py --all            every session that has a coordinator model call (Langfuse)
  python answer_call_eval.py --all --missing  the same, skipping sessions already evaluated (to carry on after the judge model's limit stopped a run)
  python answer_call_eval.py <session_id> --show   print the conversation and critique of every call, not only of the failures

Files here: answer_call_results.json (one result per coordinator model call), answer_call_sessions.json (one verdict per session).
Nothing is cached: every run asks the judge again.
"""
import json, sys, time, urllib.error
from pathlib import Path

HERE = Path(__file__).parent
for _folder in ('scout_fields', 'coordinator_handoff', 'coordinator_scout_call'):
    sys.path.insert(0, str(HERE.parent / _folder))
import eval_core  # Langfuse access and the judge model, shared with the other evals
import scout_call_eval as ev4  # eval 4 reads the same model calls: what each one reacted to, and whether the answer agent was offered
from memory_lines import render_memory  # the coordinator's saved conversation as plain lines

JUDGE_TRIES = 4  # the judge model is slow: a call can run past eval_core's time limit
_prompt = None


def judge_prompt():
    """The judge prompt from Langfuse prompt management (name answer-call-judge, label draft). Save the file there with sync_prompt.py."""
    global _prompt
    if _prompt is None:
        from langfuse import Langfuse
        client = Langfuse(public_key=eval_core.ENV['LANGFUSE_PUBLIC_KEY'], secret_key=eval_core.ENV['LANGFUSE_SECRET_KEY'], base_url=eval_core.LANGFUSE)
        _prompt = client.get_prompt('answer-call-judge', type='text', label=eval_core.PROMPT_LABEL, cache_ttl_seconds=0)
    return _prompt


def _read(name, default):
    try:
        return json.loads((HERE / name).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def _write(name, data):
    tmp = HERE / (name + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    tmp.replace(HERE / name)


# ---- what the coordinator did -------------------------------------------------------------------------------------------------------------
def action_of(output):
    """(called_answer, a plain description of what the model call did) from the model call's output in Langfuse."""
    for c in output.get('tool_calls') or []:
        if c.get('name') == 'answer_agent':
            return True, f'Called the answer agent: "{(c.get("args") or {}).get("question")}"'
    return False, ev4.action_of(output)[1]  # what it did instead


def pull_calls(session_id=None):
    """Every coordinator model call that has an output, oldest first, with what it was reacting to and what it did.
    A model call without an output (it failed and was retried) made no decision and is left out."""
    flt = [{'type': 'string', 'column': 'name', 'operator': '=', 'value': ev4.COORDINATOR_CALL}]
    if session_id:
        flt.append({'type': 'string', 'column': 'sessionId', 'operator': '=', 'value': session_id})
    calls = []
    for o in sorted(eval_core._paged(flt), key=lambda o: o['startTime']):
        inp, out = eval_core._parse(o.get('input')), eval_core._parse(o.get('output'))
        if not isinstance(inp, list) or not isinstance(out, dict):
            continue
        calls.append({'call_id': o['id'], 'session_id': o.get('sessionId'), 'time': o['startTime'], **read_call(inp, out)})
    return calls


def read_call(inp, out):
    """What one coordinator model call was reacting to and what it did, from its input (the conversation and the tools it was offered)
    and its output, both as Langfuse saves them. sample_check.py feeds it made-up calls of the same shape."""
    kind, latest = ev4.trigger_of(inp)
    called, did = action_of(out)
    return {'trigger': kind, 'latest': latest, 'has_answer_agent': ev4.has_answer_agent(inp), 'memory': render_memory(inp), 'did': did,
            'called_answer': called}


# ---- should it have called? ---------------------------------------------------------------------------------------------------------------
def ask_judge(prompt, ask):
    """The judge model's reply. A call that times out or loses the connection is tried again; when it keeps failing, a RuntimeError stops the
    run cleanly (what is done stays saved). A refusal (HTTPError, for example a bad key) is not tried again."""
    for attempt in range(1, JUDGE_TRIES + 1):
        try:
            return ask(prompt)
        except urllib.error.HTTPError:
            raise
        except (TimeoutError, ConnectionError, urllib.error.URLError) as error:
            if attempt == JUDGE_TRIES:
                raise RuntimeError(f'the judge model did not answer after {JUDGE_TRIES} tries ({type(error).__name__}), run again later') from error
            print(f'      the judge model did not answer ({type(error).__name__}), trying again', flush=True)
            time.sleep(10 * attempt)


def rule_after_a_scout_report(call):
    """(answer, critique) for the model call made right after the scout agent's report came back.

    THIS IS THE ONE PLACE FOR THIS RULE. Today's app (rule 5 in prompts/coordinator.md) stops calling tools there and replies, so the answer
    agent is not needed. A later "step 2" of the app may call answer_agent right after a search made for a question: change it here only."""
    return 'no', (f'The scout agent had just reported (status {call["latest"]}). The coordinator\'s job now is to relay it: ask the person the question '
                  'the scout agent needs answered, or tell them what was found, or what went wrong. A call to answer_agent is not expected here.')


def expected_call(call, ask=None):
    """(answer, source, critique): 'yes', 'no', 'na' (does not apply) or None (undecided), who decided it, and why.
    A person's words are decided by the judge model; everything else by rule."""
    if not call.get('has_answer_agent'):
        return 'na', 'rule', ('This model call was not offered answer_agent (a chat from before the answer agent existed), so the eval does not apply '
                              'to it: it is neither a pass nor a fail.')
    trigger = call['trigger']
    if trigger == 'scout_report':
        answer, critique = rule_after_a_scout_report(call)
        return answer, 'rule', critique
    if trigger == 'browser_answer':
        return 'no', 'rule', (f'The browser had just answered the position request ("{call["latest"]}"). The coordinator must now call the scout agent '
                              'again, so a call to answer_agent is not expected here.')
    if trigger == 'answer_report':
        if call['latest']:
            return 'no', 'rule', 'The answer agent had just come back with its answer, so no further call to it is expected.'
        return 'na', 'rule', 'The answer agent had just come back without an answer. What to do then is not set, so this call is not judged.'
    if trigger not in ('person_message', 'person_answer'):
        return None, 'rule', "The conversation does not end with the person or an agent's result, so there is nothing to decide."
    prompt = judge_prompt()
    read = ask_judge(prompt.compile(memory=call['memory'], latest=call['latest'], trigger=trigger), ask or eval_core._ask)
    read = read if isinstance(read, dict) else {}
    answer = str(read.get('should_call_answer', '')).strip().lower()
    return (answer if answer in ('yes', 'no') else None), f'judge {eval_core.MODEL}, prompt v{prompt.version}', read.get('critique')


def verdict_of(expected, called):
    """(verdict, failure_type) from what was expected and what happened.
    A step that was not a question for the answer agent (a search, thanks, a relayed report...) does not apply, unless it was called anyway."""
    if expected == 'na':
        return 'na', None
    if expected is None:
        return 'unknown', None
    if expected == 'yes':
        return ('pass', 'none') if called else ('fail', 'not_called')
    return ('fail', 'called_wrongly') if called else ('na', None)


def judge(call, ask=None):
    expected, source, critique = expected_call(call, ask)
    verdict, failure = verdict_of(expected, call['called_answer'])
    return {**call, 'expected': expected, 'source': source, 'critique': critique, 'verdict': verdict, 'failure_type': failure}


def session_verdict(results):
    """pass only when every judged call passed; one fail fails the session; a call the judge could not answer makes it unknown.
    Calls that do not apply are not counted, and a session made only of them says "does not apply"."""
    if not results:
        return 'no coordinator call'
    judged = [r['verdict'] for r in results if r['verdict'] != 'na']
    if not judged:
        return 'does not apply'
    if 'fail' in judged:
        return 'fail'
    return 'pass' if all(v == 'pass' for v in judged) else 'unknown'


def run_session(session_id, ask=None):
    """Judge every coordinator model call of one session and save the results. Returns the per-call results."""
    results = [judge(c, ask) for c in pull_calls(session_id)]
    merged = {r['call_id']: r for r in _read('answer_call_results.json', []) if r.get('session_id') != session_id}
    merged.update({r['call_id']: r for r in results})
    _write('answer_call_results.json', sorted(merged.values(), key=lambda r: r['time']))
    asked = any(r['source'] != 'rule' for r in results)  # a session decided by rules alone needs no judge prompt
    sessions = _read('answer_call_sessions.json', {})
    sessions[session_id] = {'verdict': session_verdict(results), 'calls': len(results), 'failed_calls': sum(r['verdict'] == 'fail' for r in results),
                            'ran_at': time.time(), 'judge_model': eval_core.MODEL, 'prompt': f'v{judge_prompt().version}' if asked else None}
    _write('answer_call_sessions.json', sessions)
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
            want = {'yes': 'should call', 'no': 'no call needed', 'na': 'does not apply', None: 'undecided'}[r['expected']]
            print(f'   call {i}: {r["verdict"].upper():7} {r["failure_type"] or "":14} after {r["trigger"]:14} {want:15} {r["did"][:90]}')
            if show or r['verdict'] in ('fail', 'unknown'):
                print('      conversation:\n         ' + r['memory'].replace('\n', '\n         '))
                print(f'      decided by {r["source"]}: {r["critique"]}')
    return summary


def main(argv):
    args = [a for a in argv if not a.startswith('--')]
    if '--all' in argv:
        args = sorted({c['session_id'] for c in pull_calls() if c['session_id']})
        if '--missing' in argv:
            done = _read('answer_call_sessions.json', {})
            args = [a for a in args if a not in done]
    if not args:
        sys.exit(__doc__)
    summary = run(args, show='--show' in argv)
    print('\n', {v: sum(1 for s in summary.values() if s == v) for v in sorted(set(summary.values()))})


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')  # the chats are in many languages; the Windows console is not UTF-8 by itself
    main(sys.argv[1:])
