"""Eval 3 (the Coordinator's hand-offs): when the Coordinator handed the person's request to another agent, did it pass it on correctly?

A turn-level eval. In every turn of a chat where the Coordinator handed work to the scout agent (scout_agent(request)) or to the answer
agent (answer_agent(question, search_ids)), one judge call reads the chat before that turn, the searches found so far and this turn's
hand-offs (handoff_view.py), and gives each hand-off pass or fail, with the problem: dropped, altered, invented, stale or wrong_search.

  a turn passes when every hand-off in it passes; one failing hand-off fails the turn
  a chat passes when every checked turn passes; one failing turn fails the chat
  turns with no hand-off are not checked (a greeting, a question the Coordinator asked again); a chat with none gets "no hand-off"
Whether the right agent was called is Eval 4 and Eval 7; what the agent did with the text is not judged here either.

Judge: Gemini EVAL3_MODEL (default gemini-2.5-flash), with every judge key in turn (eval_core.gemini_keys: the app's GEMINI_API_KEY,
EVAL2_GEMINI_KEY, then EVAL_GEMINI_KEYS); a key at its daily limit is skipped. Prompt: prompts/handoff-judge.md (its version is the first 8 characters of its sha1). Calibration: calibrate.py.

usage:
  python handoff_eval.py <session_id> [<session_id> ...]      add --show to print what the judge read
Files here: handoff_results.json (one result per checked turn), handoff_sessions.json (one verdict per chat). Nothing is cached."""
import hashlib
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / 'scout_fields'))
import eval_core  # noqa: E402  Langfuse access, shared with the other evals
import handoff_view  # noqa: E402

DEFAULT_MODEL = 'gemini-2.5-flash'  # the model the judge was calibrated on
MODEL = os.environ.get('EVAL3_MODEL') or eval_core.ENV.get('EVAL3_MODEL') or DEFAULT_MODEL
THINKING = int(os.environ.get('EVAL3_THINKING') or 8192)
PROBLEMS = ['none', 'dropped', 'altered', 'invented', 'stale', 'wrong_search']
PARALLEL = 3  # turns of one chat judged at the same time
LOCK = threading.Lock()
SCHEMA = {'type': 'OBJECT', 'propertyOrdering': ['needed', 'handoffs'], 'required': ['needed', 'handoffs'],
          'properties': {'needed': {'type': 'STRING'},  # written first, from the chat alone: what the hand-offs must carry
                         'handoffs': {'type': 'ARRAY', 'items': {'type': 'OBJECT', 'propertyOrdering': ['id', 'checks', 'problem', 'verdict', 'why'],
                                                                 'required': ['id', 'checks', 'problem', 'verdict', 'why'],
                                                                 'properties': {'id': {'type': 'STRING'}, 'checks': {'type': 'STRING'},
                                                                                'problem': {'type': 'STRING', 'enum': PROBLEMS},
                                                                                'verdict': {'type': 'STRING', 'enum': ['pass', 'fail']}, 'why': {'type': 'STRING'}}}}}}


JudgeBusy = eval_core.JudgeBusy  # every judge key at its limit, or the model overloaded: run the chat again later


class JudgeUnclear(RuntimeError):
    """The judge's answer does not cover every hand-off: run it again."""


def keys() -> list[tuple[str, str]]:
    """(name, key) in the order they are tried: the keys every Gemini judge shares (eval_core.gemini_keys)."""
    found = eval_core.gemini_keys()
    if not found:
        raise RuntimeError('No judge key: set GEMINI_API_KEY, EVAL2_GEMINI_KEY or EVAL_GEMINI_KEYS (environment variable or the app .env)')
    return found


def prompt_text() -> str:
    return (HERE / 'prompts' / 'handoff-judge.md').read_text('utf-8')


def prompt_version(text: str | None = None) -> str:
    return hashlib.sha1((text or prompt_text()).encode()).hexdigest()[:8]


def ask_judge(text: str, prompt: str | None = None, model: str | None = None, tries: int = 6) -> dict:
    body = {'systemInstruction': {'parts': [{'text': prompt or prompt_text()}]}, 'contents': [{'role': 'user', 'parts': [{'text': text}]}],
            'generationConfig': {'temperature': 0, 'responseMimeType': 'application/json', 'responseSchema': SCHEMA,
                                 'thinkingConfig': {'thinkingBudget': THINKING}}}
    keys()  # says clearly when there is no key at all
    return eval_core.ask_gemini(body, model or MODEL, tries)


def handoff_verdicts(answer: dict, count: int) -> list[dict]:
    """The judge's entry for H1..H<count>, each with its verdict: a problem other than "none" always fails."""
    got = {str(h.get('id', '')).strip().upper(): h for h in answer.get('handoffs') or []}
    out = []
    for i in range(1, count + 1):
        h = got.get(f'H{i}')
        if h is None:
            raise JudgeUnclear(f'the judge gave no verdict for H{i}')
        problem = h.get('problem') if h.get('problem') in PROBLEMS else 'none'
        verdict = 'fail' if problem != 'none' or h.get('verdict') == 'fail' else 'pass'
        out.append({'verdict': verdict, 'problem': problem, 'why': h.get('why') or '', 'checks': h.get('checks') or ''})
    return out


def turn_verdict(handoffs: list[dict]) -> str:
    return 'fail' if any(h['verdict'] == 'fail' for h in handoffs) else 'pass'


def session_verdict(turns: list[dict]) -> str:
    if not turns:
        return 'no hand-off'
    return 'fail' if any(t['verdict'] == 'fail' for t in turns) else 'pass'


def _labels(ids, searches) -> list[str]:
    return [f'{searches[s]["label"]} "{searches[s].get("query") or ""}"' if s in searches else f'{s} (not in this chat)' for s in ids or []]


def judge_turn(view: dict, n: int, prompt: str | None = None, model: str | None = None) -> dict:
    """One checked turn: {turn, verdict, needed, handoffs: [...], relays: [...], memory, judge_model, prompt}."""
    turn = view['turns'][n - 1]
    mine = handoff_view.judged(turn)
    text = handoff_view.render(view, n)
    for attempt in range(2):  # an answer that leaves out a hand-off is asked again once
        answer = ask_judge(text, prompt, model)
        try:
            verdicts = handoff_verdicts(answer, len(mine))
            break
        except JudgeUnclear:
            if attempt:
                raise
    handoffs = []
    for i, (step, v) in enumerate(zip(mine, verdicts), 1):
        item = {'id': f'H{i}', 'agent': step['agent'], 'text': step.get('request') if step['agent'] == 'scout_agent' else step.get('question'), **v}
        if step['agent'] == 'answer_agent':
            item.update(search_ids=step.get('search_ids'), searches=_labels(step.get('search_ids'), view['searches']))
        handoffs.append(item)
    relays = [{'agent': s['agent'], 'from': s['relay'], 'text': s.get('request') or s.get('question')} for s in turn['steps'] if s['type'] == 'handoff' and s.get('relay')]
    return {'turn': n, 'time': turn['time'], 'kind': turn['kind'], 'said': turn['said'], 'verdict': turn_verdict(handoffs), 'needed': answer.get('needed') or '',
            'handoffs': handoffs, 'relays': relays, 'memory': text, 'judge_model': model or MODEL, 'prompt': prompt_version(prompt)}


def checked_turns(view: dict) -> list[int]:
    return [t['n'] for t in view['turns'] if handoff_view.judged(t)]


def judge_view(view: dict, prompt: str | None = None, model: str | None = None) -> list[dict]:
    with ThreadPoolExecutor(PARALLEL) as pool:
        return list(pool.map(lambda n: judge_turn(view, n, prompt, model), checked_turns(view)))


def load_view(session_id: str) -> dict:
    observations = eval_core._paged([{'type': 'string', 'column': 'sessionId', 'operator': '=', 'value': session_id}])
    view = handoff_view.build(observations)
    view['environment'] = next((o.get('environment') for o in observations if o.get('environment')), None)
    return view


def _read(name, default):
    try:
        return json.loads((HERE / name).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def _write(name, data):
    tmp = HERE / (name + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    tmp.replace(HERE / name)


def run_session(session_id: str) -> list[dict]:
    """Judge every turn of one chat that has a hand-off and save the results (the chat's earlier results are replaced)."""
    view = load_view(session_id)
    results = [{'call_id': f'{session_id}:{r["turn"]}', 'session_id': session_id, 'environment': view.get('environment'), **r} for r in judge_view(view)]
    with LOCK:
        kept = [r for r in _read('handoff_results.json', []) if r.get('session_id') != session_id]
        _write('handoff_results.json', kept + results)
        sessions = _read('handoff_sessions.json', {})
        sessions[session_id] = {'verdict': session_verdict(results), 'turns': len(results), 'failed_turns': [r['turn'] for r in results if r['verdict'] == 'fail'],
                                'chat_turns': len(view['turns']), 'ran_at': time.time(), 'judge_model': MODEL, 'prompt': prompt_version(),
                                'environment': view.get('environment')}
        _write('handoff_sessions.json', sessions)
    return results


if __name__ == '__main__':
    ids = [a for a in sys.argv[1:] if not a.startswith('--')]
    if not ids:
        sys.exit(__doc__)
    for sid in ids:
        results = run_session(sid)
        print(f'\n{session_verdict(results).upper():12} {sid}  ({len(results)} checked turn(s))')
        for r in results:
            print(f'  turn {r["turn"]}: {r["verdict"].upper()}  {r["said"][:80]!r}')
            for h in r['handoffs']:
                print(f'     {h["id"]} {h["agent"]:12} {h["verdict"]:4} {h["problem"]:12} {h["text"]!r}\n        {h["why"]}')
            if '--show' in sys.argv:
                print('     ' + r['memory'].replace('\n', '\n     '))
