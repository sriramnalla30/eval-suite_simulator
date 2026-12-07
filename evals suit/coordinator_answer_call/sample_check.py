"""Does eval 7 give the right verdict? 15 made-up coordinator model calls (sample_cases.json) with the verdict each must get:
  5 PASS            the person asked about places already found, and the coordinator called the answer agent
  5 FAIL            it did not call it when it should have (not_called), or called it when it should not have (called_wrongly)
  5 DOES NOT APPLY  the person's words were not a question for the answer agent (a search, thanks...), and it was not called
Each group has 1 happy case (clear), 2 ambiguous ones (could be read two ways; the verdict follows prompts/coordinator.md) and 2 tricky ones
(built to push the judge to the wrong verdict). Every case goes through the same code as a real session (read_call, then judge): only the
Langfuse download is skipped. The judge model is asked for real.

usage:
  python sample_check.py               judge prompt from Langfuse (label draft), as the eval uses it
  python sample_check.py --local       judge prompt from prompts/answer-call-judge.md, to try a change before sync_prompt.py
  python sample_check.py --runs 3      every case 3 times (a judge model does not always answer the same way twice)
  python sample_check.py --only P2,F4  some cases only
  python sample_check.py --model gemini-3.5-flash-lite   another judge model (default: JUDGE_MODEL in the app's .env)
Result: sample_check_results.json (one row per case and run).
"""
import json, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import answer_call_eval as ev

TOOLS = ('ask_user', 'ask_browser', 'scout_agent', 'answer_agent')


class LocalPrompt:
    """The judge prompt read from a file instead of Langfuse, with the same compile()."""
    version = 'local'

    def __init__(self, text):
        self.text = text

    def compile(self, **values):
        text = self.text
        for name, value in values.items():
            text = text.replace('{{' + name + '}}', str(value))
        return text


def load_cases():
    return json.loads((HERE / 'sample_cases.json').read_text(encoding='utf-8'))


def _call(name, **args):
    return {'role': 'assistant', 'content': '', 'tool_calls': [{'name': name, 'args': args}]}


def _step(step):
    """One step of a case's chat as Langfuse saves it in a coordinator model call's input."""
    kind, *rest = step
    if kind == 'person':
        return {'role': 'user', 'content': rest[0]}
    if kind == 'said':
        return {'role': 'assistant', 'content': rest[0]}
    if kind == 'scout':
        return _call('scout_agent', request=rest[0])
    if kind == 'report':
        report = {'status': rest[0], 'search': {'id': 's1'}} if rest[0] == 'ready' else {'status': rest[0], 'missing': rest[1] if len(rest) > 1 else []}
        return {'role': 'tool', 'name': 'scout_agent', 'content': json.dumps(report)}
    if kind == 'ask_user':
        return _call('ask_user', question=rest[0])
    if kind == 'answered':
        return {'role': 'tool', 'name': 'ask_user', 'content': rest[0]}
    if kind == 'ask_browser':
        return _call('ask_browser')
    if kind == 'browser':
        return {'role': 'tool', 'name': 'ask_browser', 'content': rest[0]}
    if kind == 'answer':
        return _call('answer_agent', question=rest[0])
    if kind == 'answer_result':
        return {'role': 'tool', 'name': 'answer_agent', 'content': json.dumps({'status': 'answered', 'answer': rest[0], 'searches': []})}
    raise ValueError(f'unknown step {kind!r}')


def messages_of(case):
    """The case's chat as a coordinator model call's input: system prompt, the chat, then the tools it was offered."""
    tools = TOOLS if case.get('offered', True) else tuple(t for t in TOOLS if t != 'answer_agent')
    return ([{'role': 'system', 'content': 'You are the Coordinator'}] + [_step(s) for s in case['chat']]
            + [{'role': 'tool', 'content': {'type': 'function', 'function': {'name': t}}} for t in tools])


def output_of(did):
    """What the coordinator did, as the model call's output."""
    return _step(did)


def check(case, ask=None):
    """Run one case through eval 7. right = the verdict and the failure type are the ones wanted."""
    result = ev.judge(ev.read_call(messages_of(case), output_of(case['did'])), ask)
    return {'id': case['id'], 'bucket': case['bucket'], 'kind': case['kind'], 'latest': result['latest'], 'want': case['want'],
            'want_failure': case['want_failure'], 'expected': result['expected'], 'verdict': result['verdict'], 'failure_type': result['failure_type'],
            'critique': result['critique'], 'right': (result['verdict'], result['failure_type']) == (case['want'], case['want_failure'])}


def summary(rows):
    def score(group):
        return f'{sum(r["right"] for r in group)}/{len(group)}'
    return {**{b: score([r for r in rows if r['bucket'] == b]) for b in ('pass', 'fail', 'na')}, 'all': score(rows)}


def main(argv):
    if '--local' in argv:
        ev._prompt = LocalPrompt((HERE / 'prompts' / 'answer-call-judge.md').read_text(encoding='utf-8'))
    if '--model' in argv:  # another judge model on the same key (JUDGE_MODEL in the app's .env is the default)
        ev.eval_core.MODEL = argv[argv.index('--model') + 1]
    runs = int(argv[argv.index('--runs') + 1]) if '--runs' in argv else 1
    only = set(argv[argv.index('--only') + 1].split(',')) if '--only' in argv else None
    cases = [c for c in load_cases() if only is None or c['id'] in only]
    jobs = [(run, c) for run in range(1, runs + 1) for c in cases]
    with ThreadPoolExecutor(4) as pool:  # the judge model is slow; a few at a time
        rows = list(pool.map(lambda job: {**check(job[1]), 'run': job[0]}, jobs))
    for r in rows:
        want = r['want'] + (f' ({r["want_failure"]})' if r['want_failure'] not in (None, 'none') else '')
        got = r['verdict'] + (f' ({r["failure_type"]})' if r['failure_type'] not in (None, 'none') else '')
        print(f'{"ok  " if r["right"] else "MISS"} {r["id"]} run {r["run"]} {r["kind"]:9} want {want:26} got {got:26} {r["latest"]!r}')
        if not r['right']:
            print(f'       judge said should_call_answer={r["expected"]}: {r["critique"]}')
    totals = summary(rows)
    prompt = ev.judge_prompt().version
    print(f'\nPASS cases {totals["pass"]}   FAIL cases {totals["fail"]}   DOES NOT APPLY cases {totals["na"]}   all {totals["all"]}'
          f'   judge {ev.eval_core.MODEL}, prompt v{prompt}')
    (HERE / 'sample_check_results.json').write_text(json.dumps({'summary': {**totals, 'judge_model': ev.eval_core.MODEL, 'prompt': f'v{prompt}',
                                                                            'runs': runs, 'ran_at': time.time()}, 'rows': rows},
                                                               ensure_ascii=False, indent=1), encoding='utf-8')


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    main(sys.argv[1:])
