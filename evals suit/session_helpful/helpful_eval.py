"""Eval 2 (the whole chat): did the person get correct, complete and helpful help with what they asked?

One verdict per chat session, from a judge model that reads the whole conversation as the person lived it (what they typed, and every
list, question, reply, box and error the app showed them) together with the data behind every list (session_view.py). It checks the
replies against that data: when the person asks "which gyms have Zumba", it goes through the places itself. It judges the experience,
not one agent.

  pass   every request the person made was handled correctly, completely and helpfully
  fail   at least one problem: wrong, incomplete, invented, off_request, asks_known, unhelpful (each with the turn and what is wrong)
  na     nothing to judge: the person asked for nothing, every request ended in an app error, or the chat stopped at a fair first question
  unknown  the session or the judge could not be read (run it again)

Judge: Gemini (model EVAL2_MODEL, default gemini-2.5-flash) with every judge key in turn (eval_core.gemini_keys: GEMINI_API_KEY, EVAL2_GEMINI_KEY, then EVAL_GEMINI_KEYS).
Prompt: prompts/session-helpful-judge.md. Calibration: calibrate.py on calibration_cases.json.

usage:
  python helpful_eval.py <session_id> [<session_id> ...]      add --show to print what the judge read
Files here: helpful_results.json (one result per session), helpful_sessions.json (when each session was judged). Nothing is cached."""
import hashlib
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / 'scout_fields'))
import eval_core  # noqa: E402  Langfuse access, shared with the other evals
import session_view  # noqa: E402

DEFAULT_MODEL = 'gemini-2.5-flash'  # the model the judge was calibrated on
MODEL = os.environ.get('EVAL2_MODEL') or eval_core.ENV.get('EVAL2_MODEL') or DEFAULT_MODEL
THINKING = int(os.environ.get('EVAL2_THINKING') or 8192)  # tokens the judge may think before it answers
PROBLEM_TYPES = ['wrong', 'incomplete', 'invented', 'off_request', 'asks_known', 'unhelpful']
LOCK = threading.Lock()
SCHEMA = {'type': 'OBJECT', 'propertyOrdering': ['checks', 'problems', 'verdict', 'critique'], 'required': ['checks', 'problems', 'verdict', 'critique'],
          'properties': {'checks': {'type': 'ARRAY', 'items': {'type': 'STRING'}},  # its working, written before the verdict: what it compared with the data
                         'problems': {'type': 'ARRAY', 'items': {'type': 'OBJECT', 'required': ['turn', 'type', 'what'], 'propertyOrdering': ['turn', 'type', 'what'],
                                                                 'properties': {'turn': {'type': 'INTEGER'}, 'type': {'type': 'STRING', 'enum': PROBLEM_TYPES},
                                                                                'what': {'type': 'STRING'}}}},
                         'verdict': {'type': 'STRING', 'enum': ['pass', 'fail', 'na']}, 'critique': {'type': 'STRING'}}}


JudgeBusy = eval_core.JudgeBusy  # every judge key at its limit, or the model overloaded: run the session again later


def key() -> str:
    """The first judge key (eval_core.gemini_keys: the app's GEMINI_API_KEY, EVAL2_GEMINI_KEY, then EVAL_GEMINI_KEYS). The judge uses them all in turn."""
    found = eval_core.gemini_keys()
    if not found:
        raise RuntimeError('No judge key: set GEMINI_API_KEY, EVAL2_GEMINI_KEY or EVAL_GEMINI_KEYS (environment variable or the app .env)')
    return found[0][1]


def prompt_text() -> str:
    return (HERE / 'prompts' / 'session-helpful-judge.md').read_text('utf-8')


def prompt_version(text: str | None = None) -> str:
    return hashlib.sha1((text or prompt_text()).encode()).hexdigest()[:8]


def ask_judge(conversation: str, prompt: str | None = None, model: str | None = None, tries: int = 6) -> dict:
    """The judge's answer as a dict {problems, verdict, critique}. Raises JudgeBusy when the model stays busy or at its limit."""
    body = {'systemInstruction': {'parts': [{'text': prompt or prompt_text()}]},
            'contents': [{'role': 'user', 'parts': [{'text': conversation}]}],
            'generationConfig': {'temperature': 0, 'responseMimeType': 'application/json', 'responseSchema': SCHEMA,
                                 'thinkingConfig': {'thinkingBudget': THINKING}}}  # it checks every claim against the data: it needs room to think
    key()  # says clearly when there is no key at all
    return eval_core.ask_gemini(body, model or MODEL, tries)


def verdict_of(answer: dict) -> str:
    """The session's verdict from the judge's answer: a listed problem always fails; otherwise its pass or na."""
    if answer.get('problems'):
        return 'fail'
    return answer.get('verdict') if answer.get('verdict') in ('pass', 'na', 'fail') else 'unknown'


def judge_view(view: dict, prompt: str | None = None, model: str | None = None) -> dict:
    """{verdict, problems, critique, conversation, judge_model, prompt}. A chat with no turn is na without asking the judge."""
    text = session_view.render(view)
    base = {'conversation': text, 'judge_model': model or MODEL, 'prompt': prompt_version(prompt)}
    if not view['turns']:
        return {**base, 'verdict': 'na', 'problems': [], 'critique': 'No turn of this chat is in Langfuse, so there is nothing to judge.'}
    answer = ask_judge(text, prompt, model)
    return {**base, 'verdict': verdict_of(answer), 'judge_verdict': answer.get('verdict'), 'problems': answer.get('problems') or [],
            'critique': answer.get('critique') or '', 'checks': answer.get('checks') or []}


def load_view(session_id: str) -> dict:
    observations = eval_core._paged([{'type': 'string', 'column': 'sessionId', 'operator': '=', 'value': session_id}])
    view = session_view.add_store_data(session_view.build(observations))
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


def run_session(session_id: str) -> dict:
    """Judge one session and save it (it replaces the session's earlier result)."""
    view = load_view(session_id)
    result = {'session_id': session_id, 'time': view['turns'][-1]['time'] if view['turns'] else None, 'environment': view.get('environment'),
              'turns': len(view['turns']), **judge_view(view)}
    with LOCK:
        results = [r for r in _read('helpful_results.json', []) if r.get('session_id') != session_id] + [result]
        _write('helpful_results.json', sorted(results, key=lambda r: r.get('time') or ''))
        runs = _read('helpful_sessions.json', {})
        runs[session_id] = {'ran_at': time.time(), 'verdict': result['verdict'], 'model': result['judge_model'], 'prompt': result['prompt'], 'turns': result['turns']}
        _write('helpful_sessions.json', runs)
    return result


if __name__ == '__main__':
    ids = [a for a in sys.argv[1:] if not a.startswith('--')]
    if not ids:
        sys.exit(__doc__)
    for sid in ids:
        r = run_session(sid)
        print(f'{sid}  {r["verdict"].upper()}  ({r["turns"]} turns, judge {r["judge_model"]}, prompt {r["prompt"]})')
        for p in r['problems']:
            print(f'   turn {p["turn"]} {p["type"]}: {p["what"]}')
        print('   ' + r['critique'])
        if '--show' in sys.argv:
            print(r['conversation'])
