"""The Coordinator's saved conversation as plain lines, shared by Evals 4, 6 and 7 (they read the Coordinator's model calls).
Moved here from the first version of Eval 3 (archive_v1/handoff_eval_v1.py) when Eval 3 was rebuilt on 3 Dec 2026, unchanged."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / 'scout_fields'))
import eval_core  # noqa: E402  (eval_core._parse reads a tool result)


def _text(content):
    if isinstance(content, str):
        return content
    return json.dumps(content, ensure_ascii=False)


TYPED_PREFIX = 'The person typed instead: '  # how the app words an answer to the browser's position request that the person typed (app/coordinator.py)


def typed_text(sentence):
    """The words the person typed when they answered the browser's position request by typing, or None when the browser answered.
    The app writes the typed answer as one sentence: 'The person typed instead: <words>.'"""
    sentence = (sentence or '').strip()
    if not sentence.startswith(TYPED_PREFIX):
        return None
    words = sentence[len(TYPED_PREFIX):]
    return words[:-1] if words.endswith('.') else words


def browser_line(sentence) -> str:
    """The answer to ask_browser as one memory line. Typed words are the person's own answer (the judge must see where a typed place came from);
    anything else is what the person's browser did when asked for their position (allowed, blocked, no answer)."""
    typed = typed_text(sentence)
    return f'Person answered: {typed}' if typed is not None else f'Browser answered: {(sentence or "").strip()}'


def render_memory(messages) -> str:
    """The coordinator's saved conversation as plain lines. The system prompt and the tool definitions are left out."""
    lines = []
    for m in messages:
        role, content = m.get('role'), m.get('content')
        if role == 'system' or (role == 'tool' and isinstance(content, dict)):  # system prompt, tool definitions
            continue
        if role == 'user':
            lines.append(f'Person: {_text(content)}')
        elif role == 'assistant':
            for call in m.get('tool_calls') or []:
                args = call.get('args') or {}
                if call['name'] == 'scout_agent':
                    lines.append(f'Coordinator called scout_agent(request="{args.get("request")}")')
                elif call['name'] == 'ask_user':
                    lines.append(f'Coordinator asked the person: "{args.get("question")}"')
                else:
                    lines.append(f'Coordinator called {call["name"]}({json.dumps(args, ensure_ascii=False)})')
            if _text(content).strip() and not m.get('tool_calls'):
                lines.append(f'Coordinator said: {_text(content).strip()}')
        elif role == 'tool':
            if m.get('name') == 'ask_user':
                lines.append(f'Person answered: {_text(content)}')
            elif m.get('name') == 'ask_browser':  # near me: the person's answer to the browser's position request, as a person's answer or a browser line
                lines.append(browser_line(_text(content)))
            elif m.get('name') == 'scout_agent':
                report = eval_core._parse(content)
                if isinstance(report, dict):
                    miss = report.get('missing') or []
                    lines.append(f'scout_agent returned: {report.get("status")}' + (f', missing {" and ".join(miss)}' if miss else ''))
                else:
                    lines.append(f'scout_agent returned: {_text(content)[:200]}')
    return '\n'.join(lines)
