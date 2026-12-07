"""Offline tests for Eval 2: how a chat is read from Langfuse observations, how the judge's answer becomes a verdict. No network.

    python -m unittest test_session_view -v      (with the app's Python, which has langfuse for eval_core)
"""
import json
import unittest
from unittest import mock

import helpful_eval
import session_view as V

READY = {'status': 'ready', 'business_type': 'gyms', 'args': {'query': 'gyms in Kondapur Hyderabad'},
         'search': {'id': 's1', 'count': 20, 'highlights': {'best': {'name': 'Fitness Nation', 'rating': 5.0, 'reviews': 198}}}}
BLOCK = ('QUESTION ...\nSAVED SEARCH RESULTS:\nSearch 1: "gyms in Kondapur Hyderabad" (id s1, 20 places)\nTime in India now: Thursday 6:30 pm\n'
         'Places:\n#1 Fitness Nation | Gym | 5.0 stars (198 reviews)\n\nOther searches in this chat, not included here: "cafes" (3 places)')


def run(trace, time, said, output, level=None, status=None):
    return {'name': 'Coordinator', 'type': 'CHAIN', 'traceId': trace, 'startTime': time, 'input': json.dumps([{'role': 'user', 'content': said}]),
            'output': output, 'level': level, 'statusMessage': status}


def tool(trace, time, name, output, kind='TOOL', inp=None):
    return {'name': name, 'type': kind, 'traceId': trace, 'startTime': time, 'output': output, 'input': inp}


def asking(name, args):
    return json.dumps({'messages': [{'type': 'human', 'content': 'x'}, {'type': 'ai', 'content': '', 'tool_calls': [{'name': name, 'args': args}]}]})


class Turns(unittest.TestCase):
    def test_a_message_a_search_and_its_reply(self):
        view = V.build([run('t1', '1', 'gyms in Kondapur Hyderabad', '20 gyms were found.'), tool('t1', '2', 'scout_agent', json.dumps(READY))])
        [turn] = view['turns']
        self.assertEqual((turn['kind'], turn['said'], turn['shown'], turn['reply']), ('message', 'gyms in Kondapur Hyderabad', ['s1'], '20 gyms were found.'))
        self.assertEqual(view['searches']['s1']['query'], 'gyms in Kondapur Hyderabad')

    def test_questions_and_how_the_person_answered_them(self):
        view = V.build([run('t1', '1', 'gyms near me', asking('ask_browser', {})), run('t2', '2', 'HITL answer: Position received.', 'Found 5.'),
                        run('t3', '3', 'gyms', asking('ask_user', {'question': 'Which area?'})), run('t4', '4', 'HITL answer: Kondapur', 'Found 20.'),
                        run('t5', '5', 'cafes near me', asking('ask_browser', {})), run('t6', '6', 'HITL answer: The person typed instead: Madhapur.', 'Found 9.')])
        self.assertEqual([(t['kind'], t['said'], t['asked']) for t in view['turns']],
                         [('message', 'gyms near me', 'device'), ('device', 'Position received.', None), ('message', 'gyms', 'Which area?'),
                          ('answer', 'Kondapur', None), ('message', 'cafes near me', 'device'), ('answer', 'Madhapur', None)])

    def test_an_app_error_and_a_failed_search(self):
        view = V.build([run('t1', '1', 'cafes', None, level='ERROR', status='Error code: 429 - Rate limit'),
                        run('t2', '2', 'cafes in Madhapur', 'Sorry, the search failed.'), tool('t2', '3', 'scout_agent', json.dumps({'status': 'failed', 'problem': 'map timeout'}))])
        self.assertEqual(view['turns'][0]['error'], 'Error code: 429 - Rate limit')
        self.assertEqual(view['turns'][1]['failed'], ['map timeout'])

    def test_the_data_the_answer_agent_read_and_the_box_that_names_its_search(self):
        view = V.build([run('t1', '1', 'gyms in Kondapur Hyderabad', 'Found 20.'), tool('t1', '2', 'scout_agent', json.dumps(READY)),
                        run('t2', '3', 'which is best?', 'Fitness Nation.'), tool('t2', '4', 'Answer agent', None, kind='AGENT', inp=json.dumps([{'role': 'user', 'content': BLOCK}])),
                        tool('t2', '5', 'Visualization agent', json.dumps({'template': 'pick', 'search': 1, 'places': [1]}), kind='AGENT')])
        s = view['searches']['s1']
        self.assertEqual(s['source'], 'answer agent')
        self.assertTrue(s['data'].startswith('Time in India now'))  # its own heading is left out: the judge's text names the search
        self.assertIn('#1 Fitness Nation', s['data'])
        self.assertNotIn('Other searches', s['data'])
        text = V.render(view)
        self.assertIn('A box was drawn under the reply (top pick): places #1 of S1', text)
        self.assertIn('S1 "gyms in Kondapur Hyderabad" (20 places; #1 is the app\'s best overall pick)', text)

    def test_every_place_the_app_logged_for_a_search_is_its_data_unless_the_answer_agent_read_it(self):
        logged = 'Search 1: "gyms in Kondapur Hyderabad" (id s1, 20 places)\nTime in India now: Thursday 6:30 pm\nPlaces:\n#1 Fitness Nation | Gym'
        event = tool('t1', '3', 'Search data: every place found', logged, kind='EVENT',
                     inp=json.dumps({'search_id': 's1', 'query': 'gyms in Kondapur Hyderabad', 'count': 20}))
        view = V.build([run('t1', '1', 'gyms in Kondapur Hyderabad', 'Found 20.'), tool('t1', '2', 'scout_agent', json.dumps(READY)), event])
        s = view['searches']['s1']
        self.assertEqual((s['source'], s['count']), ('app log', 20))
        self.assertTrue(s['data'].startswith('Time in India now'))
        read = tool('t2', '5', 'Answer agent', None, kind='AGENT', inp=json.dumps([{'role': 'user', 'content': BLOCK}]))
        view = V.build([run('t1', '1', 'gyms in Kondapur Hyderabad', 'Found 20.'), tool('t1', '2', 'scout_agent', json.dumps(READY)), event,
                        run('t2', '4', 'which is best?', 'Fitness Nation.'), read])
        self.assertEqual(view['searches']['s1']['source'], 'answer agent')  # it numbers the places as the person's screen does

    def test_a_search_with_only_its_summary_says_so(self):
        view = V.build([run('t1', '1', 'gyms', 'Found 20.'), tool('t1', '2', 'scout_agent', json.dumps(READY)),
                        tool('t1', '3', 'search_places', json.dumps({'search_id': 's1', 'count': 20, 'top': [{'name': 'Fitness Nation', 'rating': 5.0, 'reviews': 198}]}),
                             inp=json.dumps({'query': 'gyms in Kondapur Hyderabad'}))])
        self.assertIn('Only a summary was recorded for this search', V.render(V.add_store_data(view, stores=[])))


class Verdict(unittest.TestCase):
    def test_a_listed_problem_always_fails(self):
        self.assertEqual(helpful_eval.verdict_of({'verdict': 'pass', 'problems': [{'turn': 1, 'type': 'wrong', 'what': 'x'}]}), 'fail')
        self.assertEqual(helpful_eval.verdict_of({'verdict': 'na', 'problems': []}), 'na')
        self.assertEqual(helpful_eval.verdict_of({'verdict': 'pass', 'problems': []}), 'pass')
        self.assertEqual(helpful_eval.verdict_of({'verdict': 'maybe', 'problems': []}), 'unknown')

    def test_a_chat_with_no_turn_is_na_without_asking_the_judge(self):
        with mock.patch.object(helpful_eval, 'ask_judge') as judge:
            got = helpful_eval.judge_view({'turns': [], 'searches': {}})
        judge.assert_not_called()
        self.assertEqual(got['verdict'], 'na')


if __name__ == '__main__':
    unittest.main()
