"""Offline tests for sample_check.py (the 15 made-up calls that check eval 7's verdicts). No Langfuse, no judge model. Run with the app's Python:

    cd "evals suit/coordinator_answer_call" && python -m unittest test_sample_check -v
"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import answer_call_eval as ev  # noqa: E402
import sample_check as sc  # noqa: E402
from test_answer_call import setUpModule, tearDownModule  # noqa: E402,F401  the same safety stop: no network


def says(answer):
    return lambda prompt: {'critique': 'because', 'should_call_answer': answer}


GYMS = {'id': 'X1', 'bucket': 'pass', 'kind': 'happy', 'want': 'pass', 'want_failure': 'none', 'note': 'n',
        'chat': [['person', 'gyms in Madhapur Hyderabad'], ['scout', 'gyms in Madhapur Hyderabad'], ['report', 'ready'],
                 ['said', 'I found 14 gyms in Madhapur, Hyderabad.'], ['person', 'what are the timings of the second one?']],
        'did': ['answer', 'What are the timings of the second gym?']}


class Shapes(unittest.TestCase):
    """A made-up case must reach the eval in the same shape Langfuse gives it, so the eval's own code reads it."""

    def test_a_case_reads_like_a_real_model_call(self):
        call = ev.read_call(sc.messages_of(GYMS), sc.output_of(GYMS['did']))
        self.assertEqual((call['trigger'], call['latest'], call['has_answer_agent'], call['called_answer']),
                         ('person_message', 'what are the timings of the second one?', True, True))
        self.assertEqual(call['memory'].splitlines(), ['Person: gyms in Madhapur Hyderabad', 'Coordinator called scout_agent(request="gyms in Madhapur Hyderabad")',
                                                       'scout_agent returned: ready', 'Coordinator said: I found 14 gyms in Madhapur, Hyderabad.',
                                                       'Person: what are the timings of the second one?'])
        self.assertEqual(call['did'], 'Called the answer agent: "What are the timings of the second gym?"')

    def test_every_kind_of_step(self):
        case = {**GYMS, 'chat': [['person', 'yoga near me'], ['scout', 'yoga near me'], ['report', 'needs_input', ['location']], ['ask_browser'],
                                 ['browser', 'Position received.'], ['scout', 'yoga near me. Position received.'], ['report', 'needs_input', ['city']],
                                 ['ask_user', 'Which city?'], ['answered', 'Pune']]}
        call = ev.read_call(sc.messages_of(case), sc.output_of(['scout', 'yoga near me in Pune']))
        self.assertEqual((call['trigger'], call['latest'], call['called_answer']), ('person_answer', 'Pune', False))
        self.assertIn('scout_agent returned: needs_input, missing location', call['memory'])
        self.assertIn('Browser answered: Position received.', call['memory'])
        self.assertIn('Coordinator asked the person: "Which city?"', call['memory'])
        self.assertEqual(call['did'], 'Called the scout agent: "yoga near me in Pune"')

    def test_what_the_coordinator_did(self):
        self.assertEqual(ev.action_of(sc.output_of(['said', 'You are welcome!'])), (False, 'Replied to the person in text: "You are welcome!"'))
        self.assertEqual(ev.action_of(sc.output_of(['ask_user', 'Which area?'])), (False, 'Asked the person: "Which area?"'))

    def test_an_old_chat_is_not_offered_the_answer_agent(self):
        self.assertFalse(ev.read_call(sc.messages_of({**GYMS, 'offered': False}), sc.output_of(GYMS['did']))['has_answer_agent'])


class Checking(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(ev, 'judge_prompt', return_value=sc.LocalPrompt('{{memory}}|{{latest}}|{{trigger}}'))
        patch.start()
        self.addCleanup(patch.stop)

    def test_right_when_verdict_and_failure_type_both_match(self):
        self.assertTrue(sc.check(GYMS, ask=says('yes'))['right'])
        wrong = sc.check(GYMS, ask=says('no'))
        self.assertEqual((wrong['right'], wrong['verdict'], wrong['failure_type']), (False, 'fail', 'called_wrongly'))

    def test_a_judge_that_cannot_answer_is_not_right(self):
        self.assertFalse(sc.check(GYMS, ask=lambda p: None)['right'])

    def test_the_local_prompt_fills_the_placeholders(self):
        seen = []
        sc.check(GYMS, ask=lambda p: seen.append(p) or {'should_call_answer': 'yes'})
        self.assertEqual(seen[0].split('|')[1:], ['what are the timings of the second one?', 'person_message'])
        self.assertTrue(seen[0].startswith('Person: gyms in Madhapur Hyderabad'))

    def test_the_summary_counts_each_bucket(self):
        rows = [{'bucket': 'pass', 'right': True}, {'bucket': 'pass', 'right': False}, {'bucket': 'na', 'right': True}]
        self.assertEqual(sc.summary(rows), {'pass': '1/2', 'fail': '0/0', 'na': '1/1', 'all': '2/3'})


class Cases(unittest.TestCase):
    """The 15 cases asked for: 5 PASS, 5 FAIL, 5 DOES NOT APPLY; in each, 1 happy, 2 ambiguous and 2 tricky."""

    def setUp(self):
        self.cases = sc.load_cases()

    def test_five_of_each_verdict_one_happy_two_ambiguous_two_tricky(self):
        self.assertEqual(len({c['id'] for c in self.cases}), 15)
        for bucket in ('pass', 'fail', 'na'):
            kinds = sorted(c['kind'] for c in self.cases if c['bucket'] == bucket)
            self.assertEqual(kinds, ['ambiguous', 'ambiguous', 'happy', 'tricky', 'tricky'], bucket)

    def test_what_the_coordinator_did_fits_the_verdict_wanted(self):
        """pass: it called the answer agent. does not apply: it did not. fail: not_called = it did not, called_wrongly = it did."""
        for c in self.cases:
            called = ev.read_call(sc.messages_of(c), sc.output_of(c['did']))['called_answer']
            want = {('pass', 'none'): True, ('na', None): False, ('fail', 'not_called'): False, ('fail', 'called_wrongly'): True}[(c['want'], c['want_failure'])]
            self.assertEqual(called, want, c['id'])
            self.assertEqual(c['want'], c['bucket'], c['id'])

    def test_every_case_ends_with_the_person_so_the_judge_decides_it(self):
        for c in self.cases:
            call = ev.read_call(sc.messages_of(c), sc.output_of(c['did']))
            self.assertIn(call['trigger'], ('person_message', 'person_answer'), c['id'])
            self.assertTrue(call['has_answer_agent'], c['id'])
            self.assertTrue(c['note'].strip(), c['id'])

    def test_no_case_is_copied_into_the_judge_prompt(self):
        """The prompt is tuned until these cases pass: quoting them there would only teach it the answers."""
        prompt = (HERE / 'prompts' / 'answer-call-judge.md').read_text(encoding='utf-8').lower()
        for c in self.cases:
            self.assertNotIn(c['chat'][-1][1].lower(), prompt, c['id'])


if __name__ == '__main__':
    unittest.main()
