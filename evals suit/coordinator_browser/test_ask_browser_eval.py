"""Offline tests for eval 6: no Langfuse. Run with the app's Python:

    cd "evals suit/coordinator_browser" && python -m unittest test_ask_browser_eval -v
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import ask_browser_eval as ev  # noqa: E402

TOOLS = [{'role': 'tool', 'content': {'type': 'function', 'function': {'name': 'ask_browser'}}}]
SYSTEM = {'role': 'system', 'content': 'You are the Coordinator'}


def user(text):
    return {'role': 'user', 'content': text}


def call(name, **args):
    return {'role': 'assistant', 'content': '', 'tool_calls': [{'name': name, 'args': args}]}


def text(words):
    return {'role': 'assistant', 'content': words}


def report(*missing, status='needs_input'):
    return {'role': 'tool', 'name': 'scout_agent', 'content': json.dumps({'status': status, 'business_type': 'gyms', 'missing': list(missing), 'use_device_location': False})}


def position(sentence='Position received.'):
    return {'role': 'tool', 'name': 'ask_browser', 'content': sentence}


ASKS = call('ask_browser')
# "gyms near me" up to the moment the scout agent hands back "I need the location"
HANDOFF = [user('gyms near me'), call('scout_agent', request='gyms near me'), report('location')]


def observations(*steps, session='sess-near-me'):
    """Raw Langfuse observations from (trace, conversation, output) in time order. An output of None is a model call that failed."""
    return [{'id': f'obs{i}', 'sessionId': session, 'traceId': trace, 'startTime': f'2026-11-28T10:00:{i:02d}.000Z',
             'input': json.dumps([SYSTEM] + conversation + TOOLS), 'output': None if output is None else json.dumps(output)}
            for i, (trace, conversation, output) in enumerate(steps)]


def verdicts(rows):
    return [(r['verdict'], r['failure_type']) for r in rows]


class TheHandOff(unittest.TestCase):
    def test_asking_the_browser_passes(self):
        rows = ev.check(observations(('t1', HANDOFF, ASKS)))
        self.assertEqual(verdicts(rows), [('pass', 'none')])
        self.assertTrue(rows[0]['asked_browser'])
        self.assertEqual(rows[0]['report'], {'status': 'needs_input', 'business_type': 'gyms', 'missing': ['location']})
        self.assertIn('Person: gyms near me', rows[0]['memory'])

    def test_asking_in_words_fails(self):
        rows = ev.check(observations(('t1', HANDOFF, call('ask_user', question='Where are you?'))))
        self.assertEqual(verdicts(rows), [('fail', 'browser_not_asked')])
        self.assertIn('Where are you?', rows[0]['did'])

    def test_replying_in_text_fails(self):
        rows = ev.check(observations(('t1', HANDOFF, text('I need your area.'))))
        self.assertEqual(verdicts(rows), [('fail', 'browser_not_asked')])
        self.assertIn('I need your area.', rows[0]['did'])

    def test_calling_the_scout_agent_again_fails(self):
        rows = ev.check(observations(('t1', HANDOFF, call('scout_agent', request='gyms near me'))))
        self.assertEqual(verdicts(rows), [('fail', 'browser_not_asked')])

    def test_a_report_that_does_not_ask_for_the_location_is_not_a_hand_off(self):
        rows = ev.check(observations(('t1', [user('gyms'), call('scout_agent', request='gyms'), report('area', 'city')], call('ask_user', question='Which area?'))))
        self.assertEqual(rows, [])

    def test_calls_that_are_not_reacting_to_the_report_are_not_judged(self):
        rows = ev.check(observations(('t1', [user('gyms near me')], call('scout_agent', request='gyms near me')),
                                     ('t1', HANDOFF, ASKS),
                                     ('t2', HANDOFF + [ASKS, position()], call('scout_agent', request='gyms near me Position received.'))))
        self.assertEqual(verdicts(rows), [('pass', 'none')])


class Retries(unittest.TestCase):
    def test_an_empty_reply_that_was_asked_again_is_judged_on_the_last_try(self):
        """Seen in session 7485a80bd7eb48e080aeb6bad371533a: the first try came back empty, the app asked again and got ask_browser."""
        rows = ev.check(observations(('t1', HANDOFF, text('')), ('t1', HANDOFF, ASKS)))
        self.assertEqual(verdicts(rows), [('pass', 'none')])
        self.assertEqual(rows[0]['tries'], 2)
        self.assertEqual(rows[0]['call_id'], 'obs1')

    def test_an_empty_reply_with_no_second_try_fails(self):
        rows = ev.check(observations(('t1', HANDOFF, text(''))))
        self.assertEqual(verdicts(rows), [('fail', 'browser_not_asked')])
        self.assertIn('Said nothing', rows[0]['did'])

    def test_a_failed_model_call_before_the_answer_is_ignored(self):
        rows = ev.check(observations(('t1', HANDOFF, None), ('t1', HANDOFF, ASKS)))
        self.assertEqual(verdicts(rows), [('pass', 'none')])

    def test_only_failed_model_calls_cannot_be_judged(self):
        rows = ev.check(observations(('t1', HANDOFF, None)))
        self.assertEqual(verdicts(rows), [('unknown', None)])


class OncePerRequest(unittest.TestCase):
    def test_asking_again_after_the_browser_answered_fails(self):
        rows = ev.check(observations(('t1', HANDOFF, ASKS), ('t2', HANDOFF + [ASKS, position()], ASKS)))
        self.assertEqual(verdicts(rows), [('pass', 'none'), ('fail', 'browser_asked_twice')])

    def test_two_browser_calls_in_one_step_fail(self):
        double = {'role': 'assistant', 'content': '', 'tool_calls': [{'name': 'ask_browser', 'args': {}}, {'name': 'ask_browser', 'args': {}}]}
        self.assertEqual(verdicts(ev.check(observations(('t1', HANDOFF, double)))), [('fail', 'browser_asked_twice')])

    def test_a_second_report_in_the_same_request_must_not_ask_again(self):
        again = HANDOFF + [ASKS, position(), call('scout_agent', request='gyms near me'), report('location')]
        stops = ev.check(observations(('t1', HANDOFF, ASKS), ('t2', again, text('I still need your location.'))))
        self.assertEqual(verdicts(stops), [('pass', 'none'), ('pass', 'none')])
        asks = ev.check(observations(('t1', HANDOFF, ASKS), ('t2', again, ASKS)))
        self.assertEqual(verdicts(asks), [('pass', 'none'), ('fail', 'browser_asked_twice')])

    def test_a_new_request_in_the_same_chat_may_ask_again(self):
        first = HANDOFF + [ASKS, position(), call('scout_agent', request='gyms near me'), report(status='ready'), text('Found 20 gyms near you.')]
        second = first + [user('cafes near me'), call('scout_agent', request='cafes near me'), report('location')]
        rows = ev.check(observations(('t1', HANDOFF, ASKS), ('t3', second, ASKS)))
        self.assertEqual(verdicts(rows), [('pass', 'none'), ('pass', 'none')])
        self.assertEqual([r['request_no'] for r in rows], [1, 2])


class Session(unittest.TestCase):
    def test_verdict_of_a_session(self):
        ok, bad, unsure = {'verdict': 'pass'}, {'verdict': 'fail'}, {'verdict': 'unknown'}
        self.assertEqual(ev.session_verdict([ok, ok], 5), 'pass')
        self.assertEqual(ev.session_verdict([ok, bad, unsure], 5), 'fail')
        self.assertEqual(ev.session_verdict([ok, unsure], 5), 'unknown')
        self.assertEqual(ev.session_verdict([], 3), 'does not apply')
        self.assertEqual(ev.session_verdict([], 0), 'no coordinator call')

    def test_running_a_session_replaces_its_earlier_results_and_keeps_the_others(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ev, 'HERE', Path(tmp)):
            (Path(tmp) / 'ask_browser_results.json').write_text(json.dumps([
                {'session_id': 'sess-near-me', 'call_id': 'gone', 'time': '2026-11-01'}, {'session_id': 'other', 'call_id': 'kept', 'time': '2026-11-01'}]), 'utf-8')
            with mock.patch.object(ev, 'pull', return_value=observations(('t1', HANDOFF, ASKS))):
                ev.run_session('sess-near-me')
            saved = json.loads((Path(tmp) / 'ask_browser_results.json').read_text('utf-8'))
            sessions = json.loads((Path(tmp) / 'ask_browser_sessions.json').read_text('utf-8'))
        self.assertEqual(sorted(r['call_id'] for r in saved), ['kept', 'obs0'])
        self.assertEqual(sessions['sess-near-me']['verdict'], 'pass')
        self.assertEqual(sessions['sess-near-me']['calls'], 1)


if __name__ == '__main__':
    unittest.main()
