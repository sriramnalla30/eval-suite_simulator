"""Calibrate Eval 2's judge: run it on the labelled chats in calibration_cases.json and compare its verdict with the label.

Five chats per verdict (pass, fail, na): one happy, two ambiguous, two where something went wrong. A chat is either written out in the
file (its lists use real saved searches from calibration_searches/, written as the app writes them) or read from Langfuse ('session').

usage:  python calibrate.py                 every case        python calibrate.py P2 F3      only these
        add --show to print what the judge read for each case
Saves calibration_results.json or heldout_results.json (the last run): per case the label, the verdict, the problems and the critique."""
import datetime
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import helpful_eval  # noqa: E402
import session_view  # noqa: E402

FILE = next((a.split('=', 1)[1] for a in sys.argv[1:] if a.startswith('--cases=')), 'calibration_cases.json')  # --cases=heldout_cases.json: the held-out set
CASES = json.loads((HERE / FILE).read_text('utf-8'))


def search_data(search_id: str, now: datetime.datetime) -> dict:
    """A saved search written the way the eval writes saved searches (the app's own writer, the same one the answer agent reads)."""
    if str(session_view.APP) not in sys.path:
        sys.path.insert(0, str(session_view.APP))
    from app import answer_data
    doc = json.loads((HERE / 'calibration_searches' / f'{search_id}.json').read_text('utf-8'))
    return {'id': search_id, 'count': len(doc['places']), 'query': doc['args']['query'], 'best': None,
            'data': session_view.without_heading(answer_data.search_block(doc, 1, now)), 'source': 'saved search'}


def view_of(case: dict) -> dict:
    if case.get('session'):
        return helpful_eval.load_view(case['session'])
    now = datetime.datetime.fromisoformat(CASES['now'])
    ids = CASES['searches']
    turns, searches = [], {}
    for n, t in enumerate(case['turns']):
        shown = [ids[name] for name in t.get('shown', [])]
        for sid in shown:
            searches.setdefault(sid, search_data(sid, now))
        turns.append({'time': f'2026-12-03T13:{n:02d}:00Z', 'kind': t.get('kind', 'message'), 'said': t['said'], 'shown': shown, 'failed': t.get('failed', []),
                      'asked': t.get('asked'), 'reply': t.get('reply'), 'box': t.get('box'), 'error': t.get('error'), 'read': shown or list(searches)[:1]})
    return {'turns': turns, 'searches': searches}


def main(only: list[str], show: bool):
    rows, prompt = [], helpful_eval.prompt_text()
    for case in CASES['cases']:
        if only and case['id'] not in only:
            continue
        view = view_of(case)
        started = time.time()
        try:
            got = helpful_eval.judge_view(view, prompt)
        except helpful_eval.JudgeBusy as busy:
            print(f'{case["id"]}: judge busy ({busy}); stopping here')
            break
        ok = got['verdict'] == case['expect']
        rows.append({'id': case['id'], 'expect': case['expect'], 'kind': case['kind'], 'verdict': got['verdict'], 'judge_verdict': got.get('judge_verdict'), 'ok': ok,
                     'problems': got['problems'], 'critique': got['critique'], 'why_label': case['why'], 'seconds': round(time.time() - started, 1)})
        print(f'{"OK  " if ok else "MISS"} {case["id"]} ({case["kind"]:10}) want {case["expect"]:4} got {got["verdict"]:7} {round(time.time() - started)}s')
        for p in got['problems']:
            print(f'       turn {p["turn"]} {p["type"]}: {p["what"]}')
        if not ok or show:
            print('       critique:', got['critique'])
        if show:
            print(got['conversation'])
    right = sum(r['ok'] for r in rows)
    summary = {'cases': len(rows), 'right': right, 'model': helpful_eval.MODEL, 'prompt': helpful_eval.prompt_version(prompt), 'ran_at': time.time(),
               'by_verdict': {v: f'{sum(r["ok"] for r in rows if r["expect"] == v)} of {sum(r["expect"] == v for r in rows)}' for v in ('pass', 'fail', 'na')}}
    if not rows:  # a run that judged nothing (the judge at its limit) must not replace the record of the last real run
        print('nothing was judged: the saved results are left as they were')
        return
    out = FILE.replace('_cases.json', '_results.json')
    if helpful_eval.MODEL != helpful_eval.DEFAULT_MODEL:  # a trial of another model is kept apart from the calibrated model's record
        out = out.replace('.json', f'_{helpful_eval.MODEL}.json')
    (HERE / out).write_text(json.dumps({'summary': summary, 'rows': rows}, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'\n{right} of {len(rows)} right  {summary["by_verdict"]}  model {summary["model"]}  prompt {summary["prompt"]}')


if __name__ == '__main__':
    main([a for a in sys.argv[1:] if not a.startswith('--')], '--show' in sys.argv)
