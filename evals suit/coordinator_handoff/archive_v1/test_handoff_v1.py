"""Offline tests for eval 3's memory (what the judge reads): no Langfuse, no judge model. Run with the app's Python:

    cd "evals suit/coordinator_handoff" && python -m unittest test_handoff -v
"""
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import handoff_eval as ev  # noqa: E402

SYSTEM = {'role': 'system', 'content': 'You are the Coordinator'}
DEFINITION = {'role': 'tool', 'content': {'type': 'function', 'function': {'name': 'ask_browser'}}}


def user(text):
    return {'role': 'user', 'content': text}


def call(name, **args):
    return {'role': 'assistant', 'content': '', 'tool_calls': [{'name': name, 'args': args}]}


def tool(name, content):
    return {'role': 'tool', 'name': name, 'content': content if isinstance(content, str) else json.dumps(content)}


def near_me_chat(answer):
    return [SYSTEM, user('pharmacies near me'), call('scout_agent', request='pharmacies near me'),
            tool('scout_agent', {'status': 'needs_input', 'missing': ['location']}), call('ask_browser'), tool('ask_browser', answer), DEFINITION]


class BrowserAnswers(unittest.TestCase):
    def test_a_typed_place_is_shown_as_the_persons_own_answer(self):
        lines = ev.render_memory(near_me_chat('The person typed instead: Adyar Chennai.')).split('\n')
        self.assertEqual(lines[-1], 'Person answered: Adyar Chennai')
        self.assertNotIn('typed instead', '\n'.join(lines))

    def test_typed_words_keep_their_own_full_stop(self):
        self.assertEqual(ev.typed_text('The person typed instead: Adyar Chennai..'), 'Adyar Chennai.')
        self.assertEqual(ev.typed_text('The person typed instead: a, b and c.'), 'a, b and c')

    def test_allowed_or_blocked_is_one_line_about_the_browser_not_the_person(self):
        self.assertEqual(ev.render_memory(near_me_chat('Position received.')).split('\n')[-1], 'Browser answered: Position received.')
        blocked = 'Position not available: the person blocked location access.'
        self.assertEqual(ev.render_memory(near_me_chat(blocked)).split('\n')[-1], f'Browser answered: {blocked}')

    def test_the_rest_of_the_memory_is_as_before(self):
        text = ev.render_memory(near_me_chat('Position received.'))
        self.assertEqual(text.split('\n')[:4], ['Person: pharmacies near me', 'Coordinator called scout_agent(request="pharmacies near me")',
                                                 'scout_agent returned: needs_input, missing location', 'Coordinator called ask_browser({})'])

    def test_tool_definitions_and_the_system_prompt_are_still_left_out(self):
        text = ev.render_memory(near_me_chat('Position received.'))
        self.assertNotIn('function', text)
        self.assertNotIn('You are the Coordinator', text)

    def test_an_ask_user_answer_is_unchanged(self):
        chat = [SYSTEM, user('gyms'), call('ask_user', question='Which area?'), tool('ask_user', 'Koramangala')]
        self.assertEqual(ev.render_memory(chat).split('\n')[-2:], ['Coordinator asked the person: "Which area?"', 'Person answered: Koramangala'])

    def test_a_sentence_that_only_mentions_typing_is_not_a_typed_answer(self):
        self.assertIsNone(ev.typed_text('Position received.'))
        self.assertIsNone(ev.typed_text('Position not available: the person typed instead of allowing it.'))
        self.assertIsNone(ev.typed_text(None))


if __name__ == '__main__':
    unittest.main()
