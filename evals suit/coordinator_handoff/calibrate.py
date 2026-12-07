"""Calibrate Eval 3's judge: run it on labelled turns and compare its verdicts with the labels, turn by turn and hand-off by hand-off.

A case is one turn of a chat: a real chat from Langfuse ("session" + "turn"; its turns are saved once in calibration_sessions/ so every run
reads exactly the same thing) or a made-up chat ("chat": compact turns, see made_up()). Labels: "expect" (the turn's verdict, pass or fail)
and "handoffs" (each hand-off's verdict, H1 first). "kind": happy, ambiguous or went_wrong (the chat went wrong somewhere else).

usage:  python calibrate.py [--cases=calibration_cases.json] [--only=P1,F2] [--model=...] [--repeat=N]
Writes calibration_results.json (or heldout_results.json for heldout_cases.json)."""
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import handoff_eval as ev  # noqa: E402
import handoff_view as hv  # noqa: E402

SNAPSHOTS = HERE / 'calibration_sessions'


def real_view(sid: str) -> dict:
    path = SNAPSHOTS / f'{sid}.json'
    if not path.is_file():
        SNAPSHOTS.mkdir(exist_ok=True)
        path.write_text(json.dumps(ev.load_view(sid), ensure_ascii=False, indent=1), 'utf-8')
    return json.loads(path.read_text('utf-8'))


def made_up(turns: list[dict]) -> dict:
    """A view from compact turns: {"said", "kind" (message|answer|device), "steps": [...], "reply"}. Steps:
    ["scout", request, result]   result: {"status": "ready", "search": id, "query", "area", "city", "count", "device"} | {"status": "needs_input", "missing": [...], "question"} | ...
    ["answer", question, search_ids or null, result]   result: {"status": "answered", "answer"} | {"status": "needs_search", "search_again"}
    ["ask", question]   ["device"]   (a hand-off can carry "relay": "scout_agent" | "answer_agent" as a 4th/5th element dict {"relay": ...})"""
    view = {'turns': [], 'searches': {}}
    for n, t in enumerate(turns, 1):
        steps = []
        for s in t.get('steps', []):
            extra = s[-1] if isinstance(s[-1], dict) and 'relay' in s[-1] else {}
            if s[0] == 'scout':
                steps.append({'type': 'handoff', 'agent': 'scout_agent', 'request': s[1], 'relay': extra.get('relay'), 'result': s[2]})
                r = s[2] or {}
                if r.get('search') and r['search'] not in view['searches']:
                    view['searches'][r['search']] = {'id': r['search'], 'label': f'S{len(view["searches"]) + 1}', 'query': r.get('query'), 'area': r.get('area'),
                                                     'city': r.get('city'), 'count': r.get('count'), 'device': r.get('device'), 'turn': n, 'step': len(steps) - 1}
            elif s[0] == 'answer':
                steps.append({'type': 'handoff', 'agent': 'answer_agent', 'question': s[1], 'search_ids': s[2], 'relay': extra.get('relay'), 'result': s[3]})
            elif s[0] == 'ask':
                steps.append({'type': 'ask', 'question': s[1]})
            elif s[0] == 'device':
                steps.append({'type': 'ask_device'})
        view['turns'].append({'n': n, 'time': None, 'kind': t.get('kind', 'message'), 'said': t['said'], 'steps': steps, 'reply': t.get('reply'), 'error': t.get('error')})
    return view


def view_of(case: dict) -> dict:
    return real_view(case['session']) if case.get('session') else made_up(case['chat'])


def check(case: dict, model: str | None = None) -> dict:
    view = view_of(case)
    n = case['turn']
    try:
        got = ev.judge_turn(view, n, model=model)
    except Exception as error:  # a busy or unclear judge is a miss, shown as such
        return {'id': case['id'], 'expect': case['expect'], 'got': f'error: {type(error).__name__} {str(error)[:120]}', 'ok': False, 'handoffs_ok': False}
    want = case.get('handoffs') or []
    have = [h['verdict'] for h in got['handoffs']]
    return {'id': case['id'], 'kind': case.get('kind'), 'expect': case['expect'], 'got': got['verdict'], 'ok': got['verdict'] == case['expect'],
            'handoffs_expect': want, 'handoffs_got': have, 'handoffs_ok': not want or want == have,
            'problems': [h['problem'] for h in got['handoffs']], 'why': [h['why'] for h in got['handoffs']], 'needed': got['needed'],
            'checks': [h['checks'] for h in got['handoffs']], 'note': case.get('note'), 'prompt': got['prompt'], 'model': got['judge_model']}


def main():
    opts = dict(a[2:].split('=', 1) for a in sys.argv[1:] if a.startswith('--') and '=' in a)
    file = opts.get('cases', 'calibration_cases.json')
    cases = json.loads((HERE / file).read_text('utf-8'))
    if opts.get('only'):
        cases = [c for c in cases if c['id'] in opts['only'].split(',')]
    for c in cases:  # every real chat is saved before the judge runs, one at a time
        view = view_of(c)
        assert hv.judged(view['turns'][c['turn'] - 1]), f'{c["id"]}: turn {c["turn"]} has no hand-off to judge'
    rounds = []
    for r in range(int(opts.get('repeat', 1))):
        started = time.time()
        with ThreadPoolExecutor(3) as pool:
            results = list(pool.map(lambda c: check(c, opts.get('model')), cases))
        rounds.append(results)
        right = sum(x['ok'] and x['handoffs_ok'] for x in results)
        print(f'\nround {r + 1}: {right}/{len(results)} right  (prompt {ev.prompt_version()}, {opts.get("model") or ev.MODEL}, {time.time() - started:.0f}s)')
        for x in results:
            mark = 'ok  ' if x['ok'] and x['handoffs_ok'] else 'MISS'
            print(f'  {mark} {x["id"]:4} want {x["expect"]:4} {x.get("handoffs_expect")}  got {x["got"]} {x.get("handoffs_got")} {x.get("problems")}')
            if mark == 'MISS':
                for w in x.get('why') or []:
                    print('         why:', w)
    if all(str(x.get('got', '')).startswith('error') for results in rounds for x in results):  # nothing judged: keep the last real record
        print('nothing was judged: the saved results are left as they were')
        return
    out = file.replace('_cases', '_results') if 'heldout' in file else 'calibration_results.json'
    model = opts.get('model') or ev.MODEL
    if model != ev.DEFAULT_MODEL:  # a trial of another model is kept apart from the calibrated model's record
        out = out.replace('.json', f'_{model}.json')
    (HERE / out).write_text(json.dumps({'cases': file, 'prompt': ev.prompt_version(), 'model': opts.get('model') or ev.MODEL, 'rounds': rounds},
                                       ensure_ascii=False, indent=1), 'utf-8')


if __name__ == '__main__':
    main()
