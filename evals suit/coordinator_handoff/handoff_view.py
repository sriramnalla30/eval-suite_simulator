"""Eval 3's input: every hand-off the Coordinator made in one chat, turn by turn, read from Langfuse.

A hand-off is the Coordinator handing work to another agent by writing the text that agent receives:
  scout_agent(request)                  a new place search; the scout agent sees only the request (and the person's newest message)
  answer_agent(question, search_ids)    a question about places already found; search_ids say which search (left out: the newest one)
They are read from the TOOL observations, which every turn has. The Coordinator's own model calls are not a safe source: a turn that
resumes after the app asked a question (or the browser answered) often has no "Coordinator: model call" in Langfuse at all.

build(observations) -> {'turns': [...], 'searches': {...}}
judged(turn)        -> the hand-offs this eval judges: those the Coordinator wrote (its model, or its code passing on the person's answer).
                       Not judged: the app passing one agent's own words to the other (the scout agent's question for the answer agent,
                       the answer agent's request for a new search); the Coordinator did not write them.
render(view, n)     -> the text the judge reads for turn n: the chat before it, the searches so far, and this turn's hand-offs H1, H2, ...

A turn (one "Coordinator" run: a message the person sent, or their answer to a question or to the location request):
  n, time, kind ('message' | 'answer' | 'device'), said, steps (in order), reply, error
  steps: {'type': 'handoff', 'agent': 'scout_agent', 'request', 'relay', 'result'}
         {'type': 'handoff', 'agent': 'answer_agent', 'question', 'search_ids', 'relay', 'result'}
         {'type': 'ask', 'question'}      the app asked the person a question (the turn waits for their answer)
         {'type': 'ask_device'}           the app asked the person's browser for their position
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / 'session_helpful'))
from session_view import _ending, _message_text, _said, parse  # noqa: E402  the same reading of a turn as Eval 2

REPLY_MAX = 600  # characters of a reply shown to the judge: enough to see what was listed, short enough for a long chat


def _report(value):
    report = parse(value)
    if isinstance(report, dict) and 'content' in report and 'status' not in report:
        report = parse(report['content'])
    return report if isinstance(report, dict) else None


def _scout_result(report: dict | None) -> dict | None:
    if not report:
        return None
    search = report.get('search') if isinstance(report.get('search'), dict) else {}
    keep = {'status': report.get('status'), 'missing': report.get('missing') or [], 'question': report.get('question'), 'problem': report.get('problem'),
            'ask_about': report.get('ask_about')}
    if search.get('id'):
        keep.update(search=search['id'], query=(report.get('args') or {}).get('query') or report.get('business_type') or '', area=report.get('area'),
                    city=report.get('city'), count=search.get('count'), device=bool(report.get('use_device_location')))
    return keep


def _answer_result(result: dict | None) -> dict | None:
    if not result:
        return None
    return {'status': result.get('status'), 'answer': (result.get('answer') or '')[:REPLY_MAX], 'search_again': result.get('search_again')}


def _same(a, b) -> bool:
    return isinstance(a, str) and isinstance(b, str) and a.strip() == b.strip()


def build(observations: list[dict]) -> dict:
    obs = sorted(observations, key=lambda o: o.get('startTime') or '')
    by_trace: dict[str, list] = {}
    for o in obs:
        by_trace.setdefault(o.get('traceId'), []).append(o)
    turns, searches, asked_before = [], {}, None
    for n, run in enumerate((o for o in obs if o.get('name') == 'Coordinator'), 1):
        kind, said = _said(_message_text(run.get('input')), asked_before)
        reply, asked = _ending(run.get('output'))
        turn = {'n': n, 'time': run.get('startTime'), 'kind': kind, 'said': said, 'steps': [], 'reply': reply, 'error': None}
        if run.get('level') == 'ERROR' or (reply is None and asked is None and run.get('statusMessage')):
            turn['error'] = (run.get('statusMessage') or 'the app stopped without a reply')[:300]
        for o in by_trace.get(run.get('traceId'), []):
            if o.get('type') != 'TOOL':
                continue
            name, args = o.get('name'), parse(o.get('input'))
            args = args if isinstance(args, dict) else {}
            out = parse(o.get('output'))
            last = turn['steps'][-1] if turn['steps'] else None
            if name == 'scout_agent':
                request = args.get('request') if isinstance(args.get('request'), str) else json.dumps(args.get('request'), ensure_ascii=False)
                wanted = [s for s in turn['steps'] if s['type'] == 'handoff' and s['agent'] == 'answer_agent' and (s['result'] or {}).get('status') == 'needs_search']
                relay = 'answer_agent' if wanted and _same((wanted[-1]['result'] or {}).get('search_again'), request) else None
                result = _scout_result(_report(out))
                turn['steps'].append({'type': 'handoff', 'agent': 'scout_agent', 'request': request, 'relay': relay, 'result': result})
                if result and result.get('search') and result['search'] not in searches:
                    searches[result['search']] = {'id': result['search'], 'label': f'S{len(searches) + 1}', 'query': result.get('query'), 'area': result.get('area'),
                                                  'city': result.get('city'), 'count': result.get('count'), 'device': result.get('device'), 'turn': n,
                                                  'step': len(turn['steps']) - 1}  # which step of its turn found it
            elif name == 'answer_agent':
                question = args.get('question') if isinstance(args.get('question'), str) else json.dumps(args.get('question'), ensure_ascii=False)
                ids = args.get('search_ids')
                ready = last if last and last['type'] == 'handoff' and last['agent'] == 'scout_agent' else None
                relay = 'scout_agent' if ready and _same((ready['result'] or {}).get('ask_about'), question) else None
                turn['steps'].append({'type': 'handoff', 'agent': 'answer_agent', 'question': question, 'search_ids': ids if isinstance(ids, list) else None,
                                      'relay': relay, 'result': _answer_result(out if isinstance(out, dict) else None)})
            elif name == 'ask_user' and out is None:  # with an answer it is the start of the next turn: the turn's "said" already holds it
                turn['steps'].append({'type': 'ask', 'question': str(args.get('question') or '')})
            elif name == 'ask_browser' and out is None:
                turn['steps'].append({'type': 'ask_device'})
        turns.append(turn)
        asked_before = asked
    return {'turns': turns, 'searches': searches}


def judged(turn: dict) -> list[dict]:
    return [s for s in turn['steps'] if s['type'] == 'handoff' and not s.get('relay')]


# ---- what the judge reads ----

def _q(text) -> str:
    return '"' + str(text if text is not None else '').replace('\n', ' ').strip() + '"'


def _said_line(turn: dict) -> str:
    return {'message': f'The person wrote: {_q(turn["said"])}', 'answer': f"The person answered the app's question: {_q(turn['said'])}",
            'device': f"The person's device answered the location request: {_q(turn['said'])}"}[turn['kind']]


def _where(s: dict) -> str:
    if s.get('device'):
        return 'near the person\'s own position'
    return ', '.join(x for x in (f'area {s["area"]}' if s.get('area') else '', f'city {s["city"]}' if s.get('city') else '') if x) or 'place not recorded'


def _ids_text(ids, searches: dict) -> str:
    if ids is None:
        return 'search_ids: left out (it means the newest search)'
    named = []
    for sid in ids:
        s = searches.get(sid)
        named.append(f'{s["label"]} {_q(s.get("query"))}' if s else 'a search this chat never found')
    return f'search_ids: {json.dumps(ids)} = ' + ', '.join(named) if ids else 'search_ids: [] (empty: it means the newest search)'


def _came_back(step: dict, searches: dict) -> str:
    r = step.get('result')
    if not r:
        return 'nothing came back (it stopped)'
    if step['agent'] == 'answer_agent':
        if r.get('status') == 'needs_search':
            return f'it needs a new search: {_q(r.get("search_again"))}'
        return f'{r.get("status")}: {_q(r.get("answer"))}' if r.get('answer') else str(r.get('status'))
    if r.get('status') == 'ready' and r.get('search'):
        s = searches.get(r['search'], {})
        return f'found {r.get("count")} places, {s.get("label", "a search")} {_q(r.get("query"))} ({_where(s)})'
    if r.get('status') == 'needs_input':
        need = 'the person\'s location' if r.get('missing') == ['location'] else ' and '.join(r.get('missing') or []) or 'more'
        return f'needs {need}' + (f', asks {_q(r.get("question"))}' if r.get('question') else '')
    return f'failed: {r.get("problem") or "no reason given"}'


def _step_line(step: dict, searches: dict) -> str:
    if step['type'] == 'ask':
        return f'The app asked the person: {_q(step["question"])}'
    if step['type'] == 'ask_device':
        return "The app asked the person's device for their location."
    if step['agent'] == 'scout_agent':
        return f'Coordinator -> scout_agent: request {_q(step["request"])}  => {_came_back(step, searches)}'
    return f'Coordinator -> answer_agent: question {_q(step["question"])}, {_ids_text(step["search_ids"], searches)}  => {_came_back(step, searches)}'


def _relay_line(step: dict, searches: dict) -> str:
    if step['relay'] == 'answer_agent':
        return f'(not judged) The app passed the answer agent\'s own request to scout_agent: {_q(step["request"])}  => {_came_back(step, searches)}'
    return f'(not judged) The app passed the scout agent\'s own question to answer_agent: {_q(step["question"])}  => {_came_back(step, searches)}'


def _reply_line(turn: dict) -> list[str]:
    lines = []
    if turn['error']:
        lines.append(f'APP ERROR: the app broke here ({turn["error"][:160]})')
    if turn['reply']:
        reply = turn['reply'].replace('\n', ' ')
        lines.append(f'Reply the person read: {_q(reply[:REPLY_MAX] + (" ..." if len(reply) > REPLY_MAX else ""))}')
    return lines


def _found_when(search: dict, turn: dict) -> str:
    """When a search was found, said so that the judge knows which hand-offs could name it: one found in this turn exists only
    after the step that found it."""
    if search['turn'] != turn['n']:
        return f'found in turn {search["turn"]}'
    upto = turn['steps'][:search.get('step', len(turn['steps']) - 1) + 1]
    k = len([x for x in upto if x['type'] == 'handoff' and not x.get('relay')])
    finder = upto[-1] if upto else {}
    if finder.get('type') == 'handoff' and not finder.get('relay'):
        return f'found in this turn by H{k}, so only a later hand-off could name it'
    return f'found in this turn after H{k}, so H{k} and earlier hand-offs could not name it' if k else 'found in this turn'


def _known_searches(view: dict, before: int) -> dict:
    return {sid: s for sid, s in view['searches'].items() if s['turn'] <= before}


def render(view: dict, n: int) -> str:
    """The judge's text for turn n (counted from 1)."""
    turn = view['turns'][n - 1]
    known = _known_searches(view, n)  # searches found up to and including this turn (a hand-off may name one found earlier in the same turn)
    lines = ['THE CHAT BEFORE THIS TURN']
    if n == 1:
        lines.append('(nothing: this is the first turn)')
    for t in view['turns'][:n - 1]:
        lines.append(f'Turn {t["n"]}. {_said_line(t)}')
        for step in t['steps']:
            lines.append('  ' + (_relay_line(step, known) if step.get('relay') else _step_line(step, known)))
        lines += ['  ' + x for x in _reply_line(t)]
    lines += ['', 'SEARCHES FOUND IN THIS CHAT, up to the end of this turn (an answer_agent call names its search by id; a hand-off can only use a search found before it)']
    if not known:
        lines.append('(none)')
    for s in known.values():
        lines.append(f'{s["label"]} (id {s["id"]}): {_q(s.get("query"))}, {_where(s)}, {s.get("count")} places, {_found_when(s, turn)}')
    lines += ['', f'THIS TURN (turn {n})', _said_line(turn)]
    h = 0
    for step in turn['steps']:
        if step['type'] != 'handoff':
            lines.append(_step_line(step, known))
        elif step.get('relay'):
            lines.append(_relay_line(step, known))
        else:
            h += 1
            if step['agent'] == 'scout_agent':
                lines += [f'H{h}. Coordinator -> scout_agent', f'    request: {_q(step["request"])}']
            else:
                lines += [f'H{h}. Coordinator -> answer_agent', f'    question: {_q(step["question"])}', f'    {_ids_text(step["search_ids"], known)}']
            lines.append(f'    what came back: {_came_back(step, known)}')
    lines += _reply_line(turn)
    return '\n'.join(lines)
