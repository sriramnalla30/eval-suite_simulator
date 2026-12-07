"""Eval 1 (scout agent: stated details reported correctly), shared by the command line and the simulator dashboard.

pull_calls(session_id)   the scout_agent calls of a Langfuse session: the report the scout agent returned, and the coordinator's saved
                         conversation (the person's messages, the questions asked, the person's answers) at the moment of the call
evaluate(calls)          an LLM reads that conversation only and writes the three details the person gave; compare.py then compares them
                         with the scout agent's report (match.py decides whether two values are the same thing)
first_call(calls)        Eval 1 checks only the scout agent's FIRST call of a session (the one for the person's first query)
run_session(session_id)  pull, keep the first call, evaluate, and save in the files below

Files in this folder: scout_calls.json (the calls), eval_results.json (one result per call), session_runs.json (when each session was evaluated),
labels.json (the person's labels, never written here). Nothing is cached: every run asks the models again.
"""
import base64, datetime, json, os, re, threading, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

from compare import compare, near_me
from match import Matcher

HERE = Path(__file__).parent
LOCK = threading.Lock()
ENV = {}
for _line in (HERE.parents[1] / 'Place_Discover_Negotiating-AGENT' / '.env').read_text(encoding='utf-8').splitlines():
    if '=' in _line and not _line.startswith('#'):
        _k, _v = _line.split('=', 1); ENV[_k.strip()] = _v.strip().strip('"\'')



def gemini_keys() -> list[tuple[str, str]]:
    """(name, key) of every Gemini key a judge may use, in this order: the app's GEMINI_API_KEY, EVAL2_GEMINI_KEY, then each key in
    EVAL_GEMINI_KEYS (comma-separated: keys of other accounts). The environment comes first, then the app's .env. A key is listed once."""
    def value(name):
        return (os.environ.get(name) or ENV.get(name) or '').strip()
    found = [('GEMINI_API_KEY', value('GEMINI_API_KEY')), ('EVAL2_GEMINI_KEY', value('EVAL2_GEMINI_KEY'))]
    found += [(f'EVAL_GEMINI_KEYS #{n}', k.strip()) for n, k in enumerate(value('EVAL_GEMINI_KEYS').split(','), 1)]
    out, seen = [], set()
    for name, key in found:
        if key and key not in seen:
            seen.add(key)
            out.append((name, key))
    return out


class JudgeBusy(RuntimeError):
    """Every judge key is at its daily limit (or lacks the model), or the model stays overloaded: run it again later."""


def ask_gemini(body: dict, model: str, tries: int = 6) -> dict:
    """POST `body` to Gemini's generateContent for `model` and return the JSON the model wrote (its thoughts left out).
    Every judge key is used in turn (gemini_keys()): a key at its daily limit, or one whose account cannot use the model (404), is dropped;
    a per-minute limit moves to the next key, with a short wait once every key has had its turn; an overloaded model is retried."""
    url = f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent'
    usable, last, limited = gemini_keys(), None, 0
    for attempt in range(tries * 2):
        if not usable:
            raise JudgeBusy(f'every judge key is at its daily limit or cannot use {model}: {last}')
        name, key = usable[0]
        request = urllib.request.Request(url, json.dumps(body).encode(), {'Content-Type': 'application/json', 'x-goog-api-key': key})
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                data = json.load(response)
            parts = data['candidates'][0]['content']['parts']
            return json.loads(''.join(p.get('text', '') for p in parts if not p.get('thought')))
        except urllib.error.HTTPError as error:
            said = error.read().decode(errors='replace')
            last = f'{name} {error.code}: {said[:300]}'
            if (error.code == 429 and 'PerDay' in said) or error.code == 404:  # this key is done for today, or its account lacks the model
                usable.pop(0)
                continue
            if error.code == 429:
                usable.append(usable.pop(0))
                limited += 1
                if limited >= len(usable):
                    time.sleep(20)
                    limited = 0
                continue
            if error.code in (500, 503):
                usable.append(usable.pop(0))
                time.sleep(min(60, 10 * (attempt + 1)))
                continue
            raise
        except (KeyError, IndexError, ValueError, TimeoutError, OSError) as error:
            last = f'{type(error).__name__}: {str(error)[:160]}'
            time.sleep(5)
    raise JudgeBusy(f'the judge model did not answer ({last})')

if ENV.get('GEMINI_API_KEY'):  # JUDGE_MODEL: the environment first, then the app's .env
    URL, KEY, MODEL = ('https://generativelanguage.googleapis.com/v1beta/openai/chat/completions', ENV['GEMINI_API_KEY'],
                       os.environ.get('JUDGE_MODEL') or ENV.get('JUDGE_MODEL', 'gemini-2.5-pro'))
else:  # a different family from the scout agent's gpt-oss-120b
    URL, KEY, MODEL = 'https://api.groq.com/openai/v1/chat/completions', ENV['GROQ_API_KEY_2'], ENV.get('JUDGE_MODEL', 'qwen/qwen3.8-27b')
LANGFUSE = (ENV.get('LANGFUSE_BASE_URL') or ENV.get('LANGFUSE_HOST')).rstrip('/')
AUTH = 'Basic ' + base64.b64encode(f"{ENV['LANGFUSE_PUBLIC_KEY']}:{ENV['LANGFUSE_SECRET_KEY']}".encode()).decode()
PROMPT_LABEL = os.environ.get('EVAL_PROMPT_LABEL') or 'draft'  # the Langfuse label the judges read; a trial label tests a changed prompt first
_prompt = None
_match_prompt = None
_matcher = None


def _read(name, default):
    try:
        return json.loads((HERE / name).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def _write(name, data):
    tmp = HERE / (name + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    tmp.replace(HERE / name)


def _observations(query):
    for attempt in range(6):
        try:
            req = urllib.request.Request(f'{LANGFUSE}/api/public/v2/observations?{urllib.parse.urlencode(query)}', headers={'Authorization': AUTH})
            return json.load(urllib.request.urlopen(req, timeout=60))
        except urllib.error.HTTPError as e:
            if e.code in (429, 502, 503):
                time.sleep(4 * (attempt + 1)); continue
            raise
    raise RuntimeError('Langfuse kept refusing')


def _parse(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _paged(flt, fields='core,basic,io'):
    rows, cursor = [], None
    while True:
        q = {'filter': json.dumps(flt), 'fromStartTime': '2026-10-01T00:00:00Z', 'toStartTime': '2027-12-31T00:00:00Z', 'limit': 100, 'fields': fields}
        if cursor:
            q['cursor'] = cursor
        page = _observations(q)
        rows += page['data']
        cursor = (page.get('meta') or {}).get('cursor')
        if not cursor:
            return rows


def _text(content):
    return content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)


def person_memory(messages):
    """What the coordinator knew from the person: their messages, the questions put to them and their answers. Nothing the coordinator or the
    scout agent produced (its scout_agent requests, the scout reports, its own replies), so the reading cannot lean on them."""
    lines = []
    for m in messages:
        role, content = m.get('role'), m.get('content')
        if role == 'user':
            lines.append(f'Person: {_text(content)}')
        elif role == 'assistant':
            for call in m.get('tool_calls') or []:
                if call.get('name') == 'ask_user':
                    lines.append(f'Coordinator asked the person: "{(call.get("args") or {}).get("question")}"')
        elif role == 'tool' and m.get('name') == 'ask_user' and not isinstance(content, dict):  # a dict is the tool's definition, not an answer
            lines.append(f'Person answered: {_text(content)}')
    return '\n'.join(lines)


TURN_NAME = re.compile(r'^Turn (\d+) \((?:message|HITL answer)\): (.*)$')


def list_sessions(environment='production'):
    """The chat sessions the app wrote to Langfuse under one environment, newest first:
    [{id, title, turns, updated (epoch seconds of the newest turn's start), ended (of the newest turn's end), open (turns not ended yet),
      project_id, environment}].

    Reads no message text, only names: every chat turn has a root observation named "Turn 3 (HITL answer): <what the person typed>" (it has no
    session id itself) and a "Coordinator" observation in the same trace that carries the session id. The title is the text of the session's first turn."""
    env = {'type': 'string', 'column': 'environment', 'operator': '=', 'value': environment}
    runs = _paged([env, {'type': 'string', 'column': 'name', 'operator': '=', 'value': 'Coordinator'}], fields='core,basic')
    roots = _paged([env, {'type': 'string', 'column': 'name', 'operator': 'starts with', 'value': 'Turn '}], fields='core,basic')
    first_typed = {}  # trace id -> what the person typed, for the traces that are a chat's first turn
    for o in roots:
        m = TURN_NAME.match(o.get('name') or '')
        if m and m.group(1) == '1':
            first_typed[o['traceId']] = m.group(2)
    sessions = {}
    for o in runs:
        sid = o.get('sessionId')
        if not sid:
            continue
        s = sessions.setdefault(sid, {'id': sid, 'title': 'Session ' + sid[:8], 'turns': 0, 'updated': 0.0, 'ended': 0.0, 'open': 0,
                                      'project_id': o.get('projectId'), 'environment': environment})
        s['turns'] += 1
        s['updated'] = max(s['updated'], _epoch(o['startTime']))
        if o.get('endTime'):  # a turn that has ended; 'open' counts the ones still running (their trace is not complete yet)
            s['ended'] = max(s['ended'], _epoch(o['endTime']))
        else:
            s['open'] += 1
        if o['traceId'] in first_typed:
            s['title'] = first_typed[o['traceId']]
    return sorted(sessions.values(), key=lambda s: s['updated'], reverse=True)


def _epoch(iso):
    return datetime.datetime.fromisoformat(iso.replace('Z', '+00:00')).timestamp()


def _memories(session_id=None):
    """session id -> [[request, person_memory, used]], oldest first: the coordinator's conversation at each scout_agent call it made."""
    # any model call that decided to call scout_agent: only the coordinator has that tool (older traces name these calls "ChatGroq")
    flt = [{'type': 'string', 'column': 'type', 'operator': '=', 'value': 'GENERATION'}]
    if session_id:
        flt.append({'type': 'string', 'column': 'sessionId', 'operator': '=', 'value': session_id})
    found = {}
    for o in sorted(_paged(flt), key=lambda o: o['startTime']):
        out, inp = _parse(o.get('output')), _parse(o.get('input'))
        if not isinstance(out, dict) or not isinstance(inp, list):
            continue
        for call in out.get('tool_calls') or []:
            if call.get('name') == 'scout_agent':
                req = (call.get('args') or {}).get('request')
                found.setdefault(o.get('sessionId'), []).append([req if isinstance(req, str) else json.dumps(req, ensure_ascii=False), person_memory(inp), False])
    return found


def pull_calls(session_id=None):
    """The scout_agent calls in Langfuse, oldest first: one session, or all of them."""
    flt = [{'type': 'string', 'column': 'name', 'operator': '=', 'value': 'scout_agent'}, {'type': 'string', 'column': 'type', 'operator': '=', 'value': 'TOOL'}]
    if session_id:
        flt.append({'type': 'string', 'column': 'sessionId', 'operator': '=', 'value': session_id})
    memories = _memories(session_id)
    calls = []
    for o in sorted(_paged(flt), key=lambda o: o['startTime']):
        out, inp = _parse(o.get('output')), _parse(o.get('input'))
        content = _parse(out.get('content')) if isinstance(out, dict) and 'content' in out else out  # the report itself, or wrapped as the content of a tool message
        request = inp.get('request') if isinstance(inp, dict) else o.get('input')
        as_text = request if isinstance(request, str) else json.dumps(request, ensure_ascii=False)
        memory = None
        for entry in memories.get(o.get('sessionId'), []):  # the model call that made this tool call: same request, the first one not used yet
            if not entry[2] and entry[0] == as_text:
                entry[2], memory = True, entry[1]
                break
        calls.append({'observation_id': o['id'], 'session_id': o.get('sessionId'), 'time': o['startTime'], 'level': o.get('level'), 'status_message': o.get('statusMessage'),
                      'request': request, 'memory': memory,
                      'report': content if isinstance(content, dict) else None, 'raw_output': None if isinstance(content, dict) else content})
    return calls


def _ask(prompt):
    """The judge's JSON answer. With Gemini it uses every judge key in turn (gemini_keys()): a key at its daily limit is skipped."""
    body = json.dumps({'model': MODEL, 'temperature': 0, 'messages': [{'role': 'user', 'content': prompt}]}).encode()
    usable = (gemini_keys() if 'generativelanguage' in URL else []) or [('key', KEY)]
    for attempt in range(10):
        try:
            req = urllib.request.Request(URL, body, {'Authorization': f'Bearer {usable[0][1]}', 'Content-Type': 'application/json', 'User-Agent': 'scout-eval/1.0'})
            text = json.load(urllib.request.urlopen(req, timeout=120))['choices'][0]['message']['content']
            text = re.sub(r'<think>.*?</think>', '', text, flags=re.S)
            return json.loads(text[text.index('{'): text.rindex('}') + 1])
        except urllib.error.HTTPError as e:
            said = e.read().decode(errors='replace') if e.code == 429 else ''
            if e.code == 429 and ('PerDay' in said or int(float(e.headers.get('retry-after') or 0)) > 120):  # this key is done for today
                usable.pop(0)
                if not usable:
                    raise RuntimeError(f'every judge key is at its daily limit ({MODEL})')
                continue
            if e.code in (429, 500, 502, 503):
                usable.append(usable.pop(0))  # the next key, after a short wait
                time.sleep(min(60, 8 * (attempt + 1))); continue
            raise
        except ValueError:
            time.sleep(1)  # not JSON: ask again
    return None


def _langfuse_prompt(name):
    from langfuse import Langfuse
    client = Langfuse(public_key=ENV['LANGFUSE_PUBLIC_KEY'], secret_key=ENV['LANGFUSE_SECRET_KEY'], base_url=LANGFUSE)
    return client.get_prompt(name, type='text', label=PROMPT_LABEL, cache_ttl_seconds=0)


def extract_prompt():
    """The extractor prompt, from Langfuse prompt management."""
    global _prompt
    if _prompt is None:
        _prompt = _langfuse_prompt('scout-fields-extract')
    return _prompt


def match_prompt():
    """The prompt of the judge-model step of match.py, from Langfuse prompt management."""
    global _match_prompt
    if _match_prompt is None:
        _match_prompt = _langfuse_prompt('scout-fields-match')
    return _match_prompt


def matcher():
    global _matcher
    if _matcher is None:
        _matcher = Matcher(_ask, match_prompt)
    return _matcher


def evaluate(calls, on_each=None):
    """One result per call. Nothing is cached: the extractor and the matcher are asked again on every run."""
    prompt, out = extract_prompt(), []
    for c in calls:
        request = c['request'] if isinstance(c['request'], str) else json.dumps(c['request'], ensure_ascii=False)
        memory = c.get('memory')
        near = near_me(c['report'])  # nothing to compare, so no model is asked
        read = _ask(prompt.compile(memory=memory)) if memory and c['report'] is not None and not near else None
        ref = {k: read.get(k) for k in ('business_type', 'area', 'city', 'missing')} if read else None
        verdict = compare(ref, c['report'], matcher())
        if memory is None and not near:
            verdict = {'verdict': 'unknown', 'failures': ['no_memory'], 'fields': {}, 'matched_by': {},
                       'notes': ["the coordinator's saved conversation for this call was not found in Langfuse"]}
        out.append({'observation_id': c['observation_id'], 'session_id': c['session_id'], 'time': c['time'], 'request': request, 'memory': memory, 'report': c['report'],
                    'reference': ref, 'reference_reasoning': read.get('reasoning') if read else None, **verdict})
        if on_each:
            on_each(out[-1])
    return out


def first_call(calls):
    """Only the scout agent's first call of the session is evaluated: the one made for the person's first query (calls are from one session)."""
    return sorted(calls, key=lambda c: c['time'])[:1]


def save(calls, results, session_id=None):
    """Merge into the files by observation id; remember that this session was evaluated. A session that is evaluated again replaces its earlier results."""
    with LOCK:
        for name, new in (('scout_calls.json', calls), ('eval_results.json', results)):
            merged = {x['observation_id']: x for x in _read(name, []) if not (session_id and x.get('session_id') == session_id)}
            merged.update({x['observation_id']: x for x in new})
            _write(name, sorted(merged.values(), key=lambda x: x['time']))
        if session_id:
            runs = _read('session_runs.json', {})
            runs[session_id] = {'ran_at': time.time(), 'calls': len(calls), 'model': MODEL}
            _write('session_runs.json', runs)


def run_session(session_id):
    """Evaluate the first scout call of one session. A session with no scout call is recorded as such."""
    calls = first_call(pull_calls(session_id))
    results = evaluate(calls)
    save(calls, results, session_id)
    return results
