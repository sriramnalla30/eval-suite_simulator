"""Eval 2's input: one chat session as the person lived it, read from Langfuse, plus the data behind every list the person was shown.

build(observations)   -> {'turns': [...], 'searches': {...}}   pure: everything comes from the session's Langfuse observations
add_store_data(view)  fills in the full place list of a search that Langfuse does not hold, from the app's saved searches on this computer
render(view)          -> the text the judge reads

A turn is one "Coordinator" run (one per message the person sent, or per answer they gave). What it holds:
  said      what the person typed, or how they answered a question ('answer') or the location request ('device')
  shown     the lists of places that appeared (a finished search), each by its search id
  failed    a search that could not finish, with the problem the person was shown
  asked     the question the app asked the person, or 'device' when it asked the browser for the location
  reply     the words the person read
  box       the box under the reply (template and place numbers), when one was drawn
  error     the app broke in this turn: what went wrong (the person saw an error, not an answer)
The data of a search, best source first: the exact text the answer agent read (it numbers the places as the screen does), else the
app's own log of every place (event "Search data: every place found", logged since 3 Dec 2026), else the saved
search on this computer (written the same way by the app's own code), else the short summary in the trace (the top three only)."""
import datetime
import json
import re
from pathlib import Path

TYPED = 'The person typed instead: '
DEVICE_ANSWERS = ('Position received', 'Position not available')
SEARCH_LOG = 'Search data: every place found'  # the app's own log of every place of a search (app/observability.py)
SEARCH_HEAD = re.compile(r'^Search (\d+): "(.*)" \(id (s[0-9a-f]+), (\d+) places?\)\s*$')
# where the app keeps saved searches on this computer: the main app and the test copies
STORES = [Path(r'D:\AI_Projects\Search_Agent_2\Place_Discover_Negotiating-AGENT\data\searches'),
          Path(r'D:\AI_Projects\agent-calls-worktree\data\searches'),
          Path(r'D:\AI_Projects\search-then-answer-worktree\data\searches')]
APP = Path(r'D:\AI_Projects\Search_Agent_2\Place_Discover_Negotiating-AGENT')


def parse(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _message_text(content) -> str:
    content = parse(content)
    if isinstance(content, list) and content and isinstance(content[0], dict):
        return str(content[0].get('content') or '')
    return '' if content is None else str(content)


def _said(text: str, asked_before: str | None) -> tuple[str, str]:
    """(how the person spoke, the words). 'message' a new message, 'answer' an answer to the app's question, 'device' the browser's
    answer to the location request (or the place the person typed instead of sharing it)."""
    if not text.startswith('HITL answer:'):
        return 'message', text
    words = text[len('HITL answer:'):].strip()
    if words.startswith(TYPED):
        return 'answer', words[len(TYPED):].rstrip('.')
    if asked_before == 'device' or words.startswith(DEVICE_ANSWERS):
        return 'device', words
    return 'answer', words


def _ending(output) -> tuple[str | None, str | None]:
    """(reply, asked) from a Coordinator run's output: the words the person read, or the question the app asked them ('device' for the
    location request). A run that ends by asking holds its messages; one that ends with a reply holds the reply text."""
    output = parse(output)
    if isinstance(output, str):
        return (output.strip() or None), None
    if not isinstance(output, dict):
        return None, None
    ai = [m for m in output.get('messages') or [] if isinstance(m, dict) and m.get('type') == 'ai']
    if not ai:
        return None, None
    last = ai[-1]
    for call in last.get('tool_calls') or []:
        if call.get('name') == 'ask_user':
            return None, str((call.get('args') or {}).get('question') or '').strip() or None
        if call.get('name') == 'ask_browser':
            return None, 'device'
    text = last.get('content') if isinstance(last.get('content'), str) else ''
    return (text.strip() or None), None


def _search_of(report: dict) -> dict | None:
    search = report.get('search') if isinstance(report, dict) else None
    if not isinstance(search, dict) or not search.get('id'):
        return None
    args = report.get('args') or {}
    best = (search.get('highlights') or {}).get('best') or {}
    return {'id': search['id'], 'count': search.get('count'), 'query': args.get('query') or report.get('business_type') or '',
            'best': best if best.get('name') else None}


def _answer_blocks(text: str) -> dict:
    """search id -> the block the answer agent read for it ('Search n: ...' up to the next search)."""
    blocks, current, lines = {}, None, []
    for line in (text or '').splitlines():
        head = SEARCH_HEAD.match(line)
        if head or line.startswith('Other searches in this chat'):
            if current:
                blocks[current] = '\n'.join(lines).strip()
            current, lines = (head.group(3), []) if head else (None, [])  # the heading is left out: the judge's text has its own
            continue
        if current:
            lines.append(line)
    if current:
        blocks[current] = '\n'.join(lines).strip()
    return blocks


def build(observations: list[dict]) -> dict:
    obs = sorted(observations, key=lambda o: o.get('startTime') or '')
    by_trace: dict[str, list] = {}
    for o in obs:
        by_trace.setdefault(o.get('traceId'), []).append(o)
    turns, searches, asked_before = [], {}, None
    for run in (o for o in obs if o.get('name') == 'Coordinator'):
        inside = by_trace.get(run.get('traceId'), [])
        kind, words = _said(_message_text(run.get('input')), asked_before)
        reply, asked = _ending(run.get('output'))
        turn = {'time': run.get('startTime'), 'kind': kind, 'said': words, 'shown': [], 'failed': [], 'asked': asked, 'reply': reply, 'box': None, 'error': None,
                'read': []}  # read: the searches the answer agent read, in its order (a box names its search by that order)
        if run.get('level') == 'ERROR' or (reply is None and asked is None and run.get('statusMessage')):
            turn['error'] = (run.get('statusMessage') or 'the app stopped without a reply')[:300]
        for o in inside:
            name, out = o.get('name'), parse(o.get('output'))
            if name == 'scout_agent' and o.get('type') == 'TOOL':
                report = parse(out.get('content')) if isinstance(out, dict) and 'content' in out else out
                if not isinstance(report, dict):
                    continue
                found = _search_of(report)
                if report.get('status') == 'ready' and found:
                    turn['shown'].append(found['id'])
                    searches.setdefault(found['id'], {**found, 'data': None, 'source': None})
                elif report.get('status') == 'failed':
                    turn['failed'].append(report.get('problem') or 'the search could not finish')
            elif name == 'search_places' and o.get('type') == 'TOOL' and isinstance(out, dict) and out.get('search_id'):
                s = searches.setdefault(out['search_id'], {'id': out['search_id'], 'count': out.get('count'), 'query': (parse(o.get('input')) or {}).get('query', ''),
                                                           'best': None, 'data': None, 'source': None})
                if not s['data'] and out.get('top'):  # the short summary: only used when nothing better is found
                    s['summary'] = out.get('top')
            elif name == SEARCH_LOG and isinstance(parse(o.get('input')), dict) and isinstance(o.get('output'), str):
                given = parse(o.get('input'))  # every place of a search, logged by the app (also on the deployed app, whose saved searches are not here)
                sid = given.get('search_id')
                if sid:
                    s = searches.setdefault(sid, {'id': sid, 'count': None, 'query': '', 'best': None, 'data': None, 'source': None})
                    if s.get('source') != 'answer agent':  # the answer agent's copy numbers the places as the person's screen does
                        s['data'], s['source'] = without_heading(o['output']), 'app log'
                    s['count'], s['query'] = s.get('count') or given.get('count'), s.get('query') or given.get('query', '')
            elif name == 'Answer agent':
                blocks = _answer_blocks(_message_text(o.get('input')))
                turn['read'] = list(blocks)
                for sid, block in blocks.items():
                    s = searches.setdefault(sid, {'id': sid, 'count': None, 'query': '', 'best': None, 'data': None, 'source': None})
                    s['data'], s['source'] = block, 'answer agent'  # the newest block wins: its "now" facts belong to the latest answer
            elif name == 'Visualization agent':
                view = parse(out)
                if isinstance(view, dict) and view.get('template') in ('pick', 'compare', 'call'):  # 'none': the agent chose no box
                    turn['box'] = view
        turns.append(turn)
        asked_before = asked
    return {'turns': turns, 'searches': searches}


def without_heading(block: str) -> str:
    """The app's block for one search, without its first line ('Search 1: ...'): the judge's text names each search itself."""
    lines = block.splitlines()
    return '\n'.join(lines[1:] if lines and lines[0].startswith('Search ') else lines).strip()


def add_store_data(view: dict, stores: list[Path] = STORES) -> dict:
    """The full list of a search Langfuse has no full list for, from a saved search on this computer (port 8000 and test runs; the
    deployed app keeps its searches on its host). Written by the app's own code, at the time the list was first shown."""
    missing = [s for s in view['searches'].values() if not s.get('data')]
    if not missing:
        return view
    try:
        import sys
        if str(APP) not in sys.path:
            sys.path.insert(0, str(APP))
        from app import answer_data
    except Exception:
        return view
    shown_at = {}
    for turn in view['turns']:
        for sid in turn['shown']:
            shown_at.setdefault(sid, turn['time'])
    for s in missing:
        file = next((folder / f"{s['id']}.json" for folder in stores if (folder / f"{s['id']}.json").is_file()), None)
        if not file:
            continue
        try:
            doc = json.loads(file.read_text('utf-8'))
            when = datetime.datetime.fromisoformat((shown_at.get(s['id']) or doc.get('created_at') or '').replace('Z', '+00:00')) if shown_at.get(s['id']) else None
            now = (when + datetime.timedelta(hours=5, minutes=30)).replace(tzinfo=None) if when else datetime.datetime.now()  # India time, as the app uses
            s['data'], s['source'] = without_heading(answer_data.search_block(doc, 1, now)), 'saved search'
            s['count'] = s.get('count') or len(doc.get('places') or [])
            s['query'] = s.get('query') or (doc.get('args') or {}).get('query', '')
        except Exception:
            continue
    return view


def _label(view: dict) -> dict:
    """search id -> 'S1', 'S2', ... in the order the person first saw them."""
    order = []
    for turn in view['turns']:
        order += [sid for sid in turn['shown'] if sid not in order]
    order += [sid for sid in view['searches'] if sid not in order]
    return {sid: f'S{i}' for i, sid in enumerate(order, 1)}


def _box_text(box: dict, turn: dict, labels: dict, last_shown: list) -> str:
    kinds = {'compare': 'side by side', 'pick': 'top pick', 'call': 'call or check'}
    places = ', '.join(f'#{n}' for n in box.get('places') or [])
    number = box.get('search')
    sid = turn['read'][number - 1] if isinstance(number, int) and 0 < number <= len(turn['read']) else (last_shown[-1] if last_shown else None)
    search = f' of {labels.get(sid, "the list")}' if sid else ''
    return f'A box was drawn under the reply ({kinds.get(box.get("template"), box.get("template"))}): places {places}{search}'


def render(view: dict) -> str:
    labels = _label(view)
    lines, shown_so_far = ['THE CONVERSATION (in order: what the person typed, and everything the app showed them)'], []
    for n, t in enumerate(view['turns'], 1):
        said = {'message': f'Person: "{t["said"]}"', 'answer': f'Person answered the question: "{t["said"]}"',
                'device': f'The person\'s device answered the location request: "{t["said"]}"'}[t['kind']]
        lines.append(f'Turn {n}. {said}')
        for problem in t['failed']:
            lines.append(f'  The app showed that the search could not finish: "{problem}"')
        for sid in t['shown']:
            s = view['searches'][sid]
            lines.append(f'  A list of {s.get("count") or "some"} places was shown: {labels[sid]} "{s.get("query") or ""}"')
            shown_so_far.append(sid)
        if t['error']:
            lines.append(f'  APP ERROR: the app broke here and showed an error instead of an answer ({t["error"][:160]})')
        if t['asked'] == 'device':
            lines.append('  The app asked the person\'s device for their location (a "share your location" request).')
        elif t['asked']:
            lines.append(f'  The app asked the person: "{t["asked"]}"')
        if t['reply']:
            lines.append(f'  Reply the person read: "{t["reply"]}"')
        if t['box']:
            lines.append('  ' + _box_text(t['box'], t, labels, shown_so_far))
        if not (t['reply'] or t['asked'] or t['error'] or t['shown'] or t['failed']):
            lines.append('  (nothing was shown to the person for this turn)')
    lines += ['', 'WHAT THE SEARCHES RETURNED (the data behind each list; #n is the number the place has on the person\'s screen)']
    if not view['searches']:
        lines.append('No search ran in this chat.')
    for sid, s in view['searches'].items():
        lines.append(f'{labels[sid]} "{s.get("query") or ""}" ({s.get("count")} places' + ("; #1 is the app's best overall pick)" if s.get('data') else ')'))
        if s.get('data'):
            lines.append(s['data'])
        elif s.get('summary') or s.get('best'):
            top = s.get('summary') or [s['best']]
            lines.append('Only a summary was recorded for this search (the full list is not available, so do not judge claims you cannot check):')
            lines += [f'  {p.get("name")}: {p.get("rating")} stars ({p.get("reviews")} reviews)' for p in top]
        else:
            lines.append('No data was recorded for this search (do not judge claims about it that you cannot check).')
        lines.append('')
    return '\n'.join(lines).rstrip()
