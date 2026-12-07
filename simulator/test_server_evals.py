"""Offline tests for the Evals page's server side: evals 5, 6 and 7. Run with the app's Python:

    cd simulator && python -m unittest test_server_evals -v
"""
import sys
import unittest
from unittest import mock

import server

NEAR = {'session_id': 's', 'request_no': 2, 'request': 'cafes near me', 'memory': 'Person: cafes near me', 'near_me': 'yes', 'scout_near_me': False,
        'critique': 'The person says near me.', 'why': 'The scout agent did not ask for their location.', 'verdict': 'fail', 'failure_type': 'missed_near_me',
        'report': {'status': 'needs_input', 'business_type': 'cafes', 'area': None, 'city': None, 'missing': ['area', 'city'], 'use_device_location': False}}
BROWSER = {'session_id': 's', 'request_no': 1, 'tries': 2, 'asked_browser': False, 'did': 'Asked the person in words: "Where are you?"', 'memory': 'Person: gyms near me',
           'report': {'status': 'needs_input', 'business_type': 'gyms', 'missing': ['location']}, 'why': 'The coordinator did not ask the browser.',
           'verdict': 'fail', 'failure_type': 'browser_not_asked'}


ANSWER = {'call_id': 'c3', 'session_id': 's', 'trigger': 'person_message', 'latest': 'which one opens earliest?', 'has_answer_agent': True,
          'memory': 'Person: which one opens earliest?', 'did': 'Called the scout agent: "gyms open earliest"', 'called_answer': False, 'expected': 'yes',
          'source': 'judge gemini, prompt v1', 'critique': 'A follow-up about the gyms found.', 'verdict': 'fail', 'failure_type': 'not_called'}


class Columns(unittest.TestCase):
    def test_seven_evals_in_order(self):
        self.assertEqual([e['num'] for e in server.EVALS], [1, 2, 3, 4, 5, 6, 7])
        five, six = server.EVAL_BY_ID['near_me'], server.EVAL_BY_ID['ask_browser']
        self.assertEqual((five['dir'].name, five['runs_file'], five['results_file']), ('scout_near_me', 'near_me_sessions.json', 'near_me_results.json'))
        self.assertEqual((six['dir'].name, six['runs_file'], six['results_file']), ('coordinator_browser', 'ask_browser_sessions.json', 'ask_browser_results.json'))
        self.assertTrue((five['dir'] / 'near_me_eval.py').exists() and (six['dir'] / 'ask_browser_eval.py').exists())
        self.assertIs(six['judge'], False)

    def cell(self, eval_id, saved, calls=()):
        return server._cell(server.EVAL_BY_ID[eval_id], 's', {'s': {'verdict': saved, 'ran_at': 1.0}}, {'s': list(calls)})

    def test_the_cell_shows_the_saved_verdict_of_the_session(self):
        self.assertEqual(self.cell('ask_browser', 'does not apply')['verdict'], 'na')
        self.assertEqual(self.cell('near_me', 'does not apply')['verdict'], 'na')
        self.assertEqual(self.cell('near_me', 'no scout call')['verdict'], 'no_calls')
        self.assertEqual(self.cell('ask_browser', 'no coordinator call')['verdict'], 'unknown')
        # a pass saved with one message that did not apply stays a pass
        self.assertEqual(self.cell('near_me', 'pass', [NEAR, {**NEAR, 'verdict': 'na'}])['verdict'], 'pass')

    def test_eval_1_near_me_session_does_not_apply(self):
        # eval 1 saves no verdict per session: the cell is worked out from the results of its calls
        near = {'verdict': 'na', 'failures': [], 'notes': ['near-me request'], 'request': 'cafes near me', 'report': NEAR['report'], 'reference': None, 'fields': {}}
        self.assertEqual(self.cell('scout_fields', None, [near])['verdict'], 'na')
        self.assertEqual(self.cell('scout_fields', None, [near, {**near, 'verdict': 'pass'}])['verdict'], 'pass')
        self.assertEqual(self.cell('scout_fields', None, [])['verdict'], 'no_calls')

    def test_a_session_that_was_not_run(self):
        self.assertEqual(server._cell(server.EVAL_BY_ID['near_me'], 'other', {}, {})['state'], 'not_run')

    def test_the_answer_agent_column(self):
        seven = server.EVAL_BY_ID['answer_call']
        self.assertEqual((seven['num'], seven['title'], seven['unit'], seven['own_verdict']), (7, 'Answer agent called', 'model call', True))
        self.assertEqual((seven['dir'].name, seven['runs_file'], seven['results_file']), ('coordinator_answer_call', 'answer_call_sessions.json', 'answer_call_results.json'))
        self.assertTrue((seven['dir'] / 'answer_call_eval.py').exists())
        self.assertIsNot(seven.get('judge'), False)  # it calls the judge model, and the page says so before running many sessions
        for text in ('subtitle', 'scope', 'empty'):
            self.assertTrue(seven[text].strip(), text)

    def test_the_answer_agent_cell_shows_the_saved_verdict(self):
        for saved, shown in (('pass', 'pass'), ('fail', 'fail'), ('unknown', 'unknown'), ('does not apply', 'na'), ('no coordinator call', 'unknown')):
            self.assertEqual(self.cell('answer_call', saved, [ANSWER])['verdict'], shown, saved)
        done = self.cell('answer_call', 'fail', [ANSWER])
        self.assertEqual((done['state'], done['count'], len(done['items'])), ('done', 1, 1))

    def test_running_the_answer_agent_column_runs_eval_7_on_the_session(self):
        fake = mock.Mock()
        with mock.patch.dict(sys.modules, {'answer_call_eval': fake}):
            server.EVAL_BY_ID['answer_call']['run']('sess1')
        fake.run_session.assert_called_once_with('sess1')


class DrawerItems(unittest.TestCase):
    def test_near_me(self):
        item = self.cell_item('near_me', NEAR)
        self.assertEqual(item['heading'], 'Message 2: near-me request (did not ask for the location)')
        self.assertEqual(item['text'], 'cafes near me')
        self.assertIn('Did the person ask for places near them? Yes (judge model)', item['lines'])
        self.assertIn('Did the scout agent take the near-me path? No (read from its report)', item['lines'])
        self.assertTrue(any('missing area, city' in line for line in item['lines']))
        self.assertEqual(item['why'], ['The scout agent did not ask for their location.', 'The person says near me.'])

    def test_near_me_when_the_judge_was_not_asked(self):
        item = self.cell_item('near_me', {**NEAR, 'near_me': None, 'critique': None, 'report': None, 'verdict': 'unknown', 'failure_type': None, 'why': 'No report.'})
        self.assertEqual(item['heading'], 'Message 2')
        self.assertIn('Did the person ask for places near them? Not checked', item['lines'])
        self.assertEqual(item['why'], ['No report.'])

    def test_browser(self):
        item = self.cell_item('ask_browser', BROWSER)
        self.assertEqual(item['heading'], 'Message 1 (did not ask the browser)')
        self.assertEqual(item['text'], BROWSER['did'])
        self.assertIn('The scout agent had just reported: needs_input · business_type gyms · missing location', item['lines'])
        self.assertIn('Did it call ask_browser? No (read from the Langfuse trace, no judge model)', item['lines'])
        self.assertIn('The model was tried 2 times at this step; the last answer is the one checked', item['lines'])

    def test_a_second_browser_request_has_no_report_before_it(self):
        item = self.cell_item('ask_browser', {**BROWSER, 'report': None, 'tries': 1, 'asked_browser': True, 'failure_type': 'browser_asked_twice'})
        self.assertEqual(item['heading'], 'Message 1 (asked the browser twice)')
        self.assertEqual(item['lines'], ['Did it call ask_browser? Yes (read from the Langfuse trace, no judge model)'])

    def cell_item(self, eval_id, result):
        return server.EVAL_BY_ID[eval_id]['items']([result])[0]

    def test_eval_4_names_the_answer_agent_result_in_plain_words(self):
        call = {**ANSWER, 'trigger': 'answer_report', 'latest': True, 'called_scout': False, 'expected': 'no', 'source': 'rule', 'verdict': 'pass', 'failure_type': 'none'}
        item = self.cell_item('scout_call', call)
        self.assertEqual(item['lines'][:2], ["It was reacting to the answer agent's result: an answer", 'Should it call the scout agent here? No (by rule)'])
        empty = {**call, 'latest': False, 'expected': None, 'verdict': 'na', 'failure_type': None}
        item = self.cell_item('scout_call', empty)
        self.assertEqual(item['lines'][:2], ["It was reacting to the answer agent's result: no answer", 'Should it call the scout agent here? Not judged (by rule)'])

    def test_answer_agent_not_called(self):
        item = self.cell_item('answer_call', ANSWER)
        self.assertEqual((item['verdict'], item['heading']), ('fail', 'Model call 1 (did not call the answer agent)'))
        self.assertEqual((item['label'], item['text']), ('What the coordinator did', ANSWER['did']))
        self.assertEqual(item['lines'], ['It was reacting to the person\'s message: "which one opens earliest?"',
                                         'Should it call the answer agent here? Yes (by the judge model)',
                                         'Did it call the answer agent? No (read from the Langfuse trace)'])
        self.assertEqual((item['why'], item['memory']), (['A follow-up about the gyms found.'], ANSWER['memory']))

    def test_answer_agent_called_wrongly_and_calls_are_numbered(self):
        wrong = {**ANSWER, 'trigger': 'scout_report', 'latest': 'ready', 'expected': 'no', 'source': 'rule', 'called_answer': True, 'failure_type': 'called_wrongly'}
        item = server.EVAL_BY_ID['answer_call']['items']([ANSWER, wrong])[1]
        self.assertEqual(item['heading'], 'Model call 2 (called the answer agent when it should not)')
        self.assertEqual(item['lines'], ["It was reacting to the scout agent's report: status ready", 'Should it call the answer agent here? No (by rule)',
                                         'Did it call the answer agent? Yes (read from the Langfuse trace)'])

    def test_answer_agent_calls_that_do_not_apply_or_could_not_be_decided(self):
        old = {**ANSWER, 'has_answer_agent': False, 'expected': 'na', 'source': 'rule', 'verdict': 'na', 'failure_type': None}
        item = self.cell_item('answer_call', old)
        self.assertEqual(item['heading'], 'Model call 1')
        self.assertIn('Should it call the answer agent here? Does not apply (by rule)', item['lines'])
        undecided = {**ANSWER, 'expected': None, 'verdict': 'unknown', 'failure_type': None, 'critique': None}
        item = self.cell_item('answer_call', undecided)
        self.assertIn('Should it call the answer agent here? Could not be decided (by the judge model)', item['lines'])
        self.assertEqual(item['why'], [])

    def test_answer_agent_names_what_it_was_reacting_to(self):
        cases = (('person_answer', 'Hyderabad', 'It was reacting to the person\'s answer to a question or to the location request: "Hyderabad"'),
                 ('browser_answer', 'Position received.', 'It was reacting to the browser\'s answer to the location request: "Position received."'),
                 ('answer_report', True, "It was reacting to the answer agent's result: an answer"),
                 ('answer_report', False, "It was reacting to the answer agent's result: no answer"),
                 ('other', None, 'It was reacting to something else'))
        for trigger, latest, line in cases:
            self.assertEqual(self.cell_item('answer_call', {**ANSWER, 'trigger': trigger, 'latest': latest})['lines'][0], line)


if __name__ == '__main__':
    unittest.main()
