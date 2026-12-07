"""Does the eval 7 judge agree with a person? Runs the judge on labelled cases and reports TPR and TNR (see validate-evaluator in CLAUDE_TEM_STORAGE).

answer_call_cases.json holds the cases: a conversation, what the person said last, and the label (yes = the coordinator should call answer_agent,
no = it should not). Each case has a split:
  train  the examples written into the judge prompt. Never scored: a judge shown the answer would flatter itself.
  dev    used again and again while the prompt is being tuned.
  test   looked at ONCE at the end, to report the final numbers. Do not tune the prompt on its misses.
The labels were written from the coordinator's own rules (prompts/coordinator.md). Cases marked "borderline" can honestly be read both ways:
their label is one reading, and the numbers are shown with and without them.

  TPR = of the cases labelled yes, how many the judge also says yes      (a low TPR means it misses follow-up questions)
  TNR = of the cases labelled no,  how many the judge also says no       (a low TNR means it sends other things to the answer agent)
Target: both above 90% on dev; the minimum acceptable is 80%.

usage:
  python answer_call_calibrate.py                run the dev split
  python answer_call_calibrate.py --split test   run the test split (once)
  python answer_call_calibrate.py --split all    dev and test together
  python answer_call_calibrate.py --split dev --resume   keep the answers already saved for this prompt version and judge model, ask only the rest
Result: answer_call_calibration_<split>.json (one row per case), saved after every case, so a stopped run can be resumed.
"""
import json, sys, time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import answer_call_eval as ev


def load_cases():
    return json.loads((HERE / 'answer_call_cases.json').read_text(encoding='utf-8'))


def summarise(rows, split):
    yes, no = [r for r in rows if r['label'] == 'yes'], [r for r in rows if r['label'] == 'no']
    yes_right, no_right = sum(r['judge'] == 'yes' for r in yes), sum(r['judge'] == 'no' for r in no)
    clear = [r for r in rows if not r['borderline']]
    return {'split': split, 'cases': len(rows), 'labelled_yes': len(yes), 'yes_right': yes_right, 'labelled_no': len(no), 'no_right': no_right,
            'tpr': yes_right / len(yes) if yes else None, 'tnr': no_right / len(no) if no else None,
            'clear_cases': len(clear), 'clear_right': sum(r['agree'] for r in clear),
            'undecided': sum(r['judge'] is None for r in rows), 'judge_model': ev.eval_core.MODEL, 'prompt': f'v{ev.judge_prompt().version}', 'ran_at': time.time()}


def calibrate(split='dev', ask=None, on_each=None, done=None):
    """Judge every case of the split. Returns (rows, summary); each row says what the person labelled and what the judge answered.
    `done` holds rows already answered (by case id): they are reused instead of asking the judge again."""
    cases = [c for c in load_cases() if (c['split'] in ('dev', 'test') if split == 'all' else c['split'] == split)]
    rows = []
    for c in cases:
        row = (done or {}).get(c['id'])
        if row is None:
            answer, source, critique = ev.expected_call({**c, 'has_answer_agent': True}, ask)
            row = {'id': c['id'], 'split': c['split'], 'label': c['label'], 'judge': answer, 'borderline': c.get('borderline', False), 'latest': c['latest'],
                   'trigger': c['trigger'], 'critique': critique, 'agree': answer == c['label']}
        rows.append(row)
        if on_each:
            on_each(row, rows)
    return rows, summarise(rows, split)


def saved_answers(split):
    """The rows of an earlier run of this split that still count: same prompt version, same judge model, same case, and the judge did answer."""
    try:
        saved = json.loads((HERE / f'answer_call_calibration_{split}.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if saved['summary'].get('prompt') != f'v{ev.judge_prompt().version}' or saved['summary'].get('judge_model') != ev.eval_core.MODEL:
        return {}
    cases = {c['id']: c for c in load_cases()}
    return {r['id']: r for r in saved['rows'] if r['judge'] is not None and r['id'] in cases
            and (r['latest'], r['label']) == (cases[r['id']]['latest'], cases[r['id']]['label'])}


def save(split, rows, summary):
    tmp = HERE / f'answer_call_calibration_{split}.json.tmp'
    tmp.write_text(json.dumps({'summary': summary, 'rows': rows}, ensure_ascii=False, indent=1), encoding='utf-8')
    tmp.replace(HERE / f'answer_call_calibration_{split}.json')


def pct(x):
    return 'n/a' if x is None else f'{x * 100:.0f}%'


def main(argv):
    split = argv[argv.index('--split') + 1] if '--split' in argv else 'dev'
    if split not in ('dev', 'test', 'all'):
        sys.exit(__doc__)

    def show(r, rows):
        print(f'{"ok  " if r["agree"] else "MISS"} {r["id"]:40} label={r["label"]:3} judge={r["judge"]}{"  (borderline)" if r["borderline"] else ""}', flush=True)
        save(split, rows, summarise(rows, split))  # after every case: a run that stops keeps what was answered
    try:
        rows, summary = calibrate(split, on_each=show, done=saved_answers(split) if '--resume' in argv else None)
    except RuntimeError as error:  # the judge model stopped answering, or hit its limit
        print(f'\nstopped: {error}\ncarry on with: python answer_call_calibrate.py --split {split} --resume')
        return
    save(split, rows, summary)
    print(f'\n{summary["split"]}: {summary["cases"]} cases  yes right {summary["yes_right"]}/{summary["labelled_yes"]} (TPR {pct(summary["tpr"])})  '
          f'no right {summary["no_right"]}/{summary["labelled_no"]} (TNR {pct(summary["tnr"])})  without borderline {summary["clear_right"]}/{summary["clear_cases"]}  '
          f'undecided {summary["undecided"]}  prompt {summary["prompt"]}  judge {summary["judge_model"]}')
    for r in rows:
        if not r['agree']:
            print(f'\n  MISS {r["id"]}: person labelled {r["label"]}, judge said {r["judge"]}\n    latest: {r["latest"]!r}\n    critique: {r["critique"]}')


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    main(sys.argv[1:])
