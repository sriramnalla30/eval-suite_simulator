"""Offline tests for the auto-run of the evals and the sessions it reads from Langfuse (production, and port 8000 as "development"),
and for how the new Eval 2 (the whole chat) shows on the Evals page. No network.

    cd simulator && python -m unittest test_auto_evals -v
"""
import unittest
from unittest import mock

from fastapi.testclient import TestClient

import server
import store

NOW = 10_000.0
ALL = sorted(e['id'] for e in server.EVALS)


def session(sid, updated, ended=None, open_turns=0, turns=2, environment='development'):
    return {'id': sid, 'title': sid, 'turns': turns, 'updated': updated, 'ended': updated + 5 if ended is None else ended, 'open': open_turns,
            'project_id': 'p1', 'environment': environment}


def due(sessions, ran=None, state=None, errors=None, since=0):
    return server.due_evals(sessions, lambda e, s: (ran or {}).get(f'{e}:{s}', 0), NOW, since, state or {}, errors or {})


class Complete(unittest.TestCase):
    def test_a_chat_is_complete_when_no_turn_runs_and_it_has_been_quiet_long_enough(self):
        self.assertTrue(server.complete(session('a', NOW - 200), NOW))

    def test_a_turn_still_running_or_a_recent_end_means_not_yet(self):
        self.assertFalse(server.complete(session('a', NOW - 200, open_turns=1), NOW))
        self.assertFalse(server.complete(session('a', NOW - 200, ended=NOW - 10), NOW))
        self.assertFalse(server.complete(session('a', NOW - 200, turns=0), NOW))


class Due(unittest.TestCase):
    def test_every_eval_of_a_new_complete_chat_is_due(self):
        rows = [session('new', NOW - 300), session('old', NOW - 9000), session('busy', NOW - 300, open_turns=1)]
        got = due(rows, since=NOW - 3600)
        self.assertEqual({s for _, s in got}, {'new'})
        self.assertEqual(sorted(e for e, _ in got), ALL)

    def test_rule_only_evals_come_first(self):
        self.assertEqual(due([session('a', NOW - 300)])[0][0], 'ask_browser')

    def test_an_eval_finished_since_the_last_turn_is_not_due_and_a_new_turn_makes_it_due_again(self):
        finished = {f'{e}:a': NOW - 100 for e in ALL}
        self.assertEqual(due([session('a', NOW - 300)], ran=finished), [])
        self.assertEqual(len(due([session('a', NOW - 95, ended=NOW - 95)], ran=finished)), len(ALL))  # a turn after they finished

    def test_waiting_running_or_recently_failed_evals_are_left_alone(self):
        state = {'helpful:a': 'queued', 'handoff:a': 'running'}
        errors = {'scout_call:a': (NOW - 60, 1), 'near_me:a': (NOW - 2 * server.AUTO_RETRY_AFTER, 1), 'answer_call:a': (NOW - 2 * server.AUTO_RETRY_AFTER, 9)}
        got = {e for e, _ in due([session('a', NOW - 300)], state=state, errors=errors)}
        self.assertEqual(got, {'ask_browser', 'scout_fields', 'near_me'})  # near_me failed long ago: tried again; answer_call gave up

    def test_a_judge_at_its_daily_limit_waits_for_the_reset_and_does_not_use_up_a_retry(self):
        noon = 1796299200.0  # 3 Dec 2026, 12:00 UTC; the free Gemini limits reset at midnight Pacific time (08:00 UTC)
        reset = 1796371200.0 + 5 * 60  # 4 Dec 2026, 08:05 UTC
        got = server.failed_run(RuntimeError('every judge key is at its daily limit (gemini-2.5-flash): 429'), noon, (noon - 3600, 2))
        self.assertEqual(got, (noon, 2, reset))
        errors = {f'{e}:a': got for e in ALL}
        self.assertEqual(server.due_evals([session('a', noon - 7200)], lambda e, s: 0, reset - 60, 0, {}, errors), [])
        self.assertEqual(len(server.due_evals([session('a', noon - 7200)], lambda e, s: 0, reset + 1, 0, {}, errors)), len(ALL))

    def test_any_other_failure_counts_as_a_retry_and_waits_twenty_minutes(self):
        got = server.failed_run(RuntimeError('503 high demand'), NOW, (NOW - 3600, 1))
        self.assertEqual(got, (NOW, 2, NOW + server.AUTO_RETRY_AFTER))
        self.assertEqual(server.failed_run(RuntimeError('503'), NOW, None), (NOW, 1, NOW + server.AUTO_RETRY_AFTER))


class Tick(unittest.TestCase):
    def test_a_tick_queues_what_is_due(self):
        state = {'rows': [session('a' * 32, NOW - 300)], 'at': 1.0, 'busy': False, 'error': None, 'host': 'h', 'project': 'p1'}
        queued = []
        files = {e['id']: ({}, {}) for e in server.EVALS}
        files['helpful'] = ({'a' * 32: {'ran_at': NOW - 100}}, {})  # Eval 2 already ran after the chat's last turn (a Run button)
        with mock.patch.object(server, 'PROD', state), mock.patch.object(server, '_refresh_production'), mock.patch.object(server, '_read_in', return_value={}), \
                mock.patch.object(server, 'queue_eval', side_effect=lambda e, s: queued.append(e) or True), mock.patch.object(server, 'AUTO_SINCE', 0), \
                mock.patch.object(server, '_eval_files', return_value=files), mock.patch.dict(server.EVAL_STATE, {}, clear=True), mock.patch.dict(server.EVAL_ERRORS, {}, clear=True):
            self.assertEqual(server._auto_tick(NOW), len(ALL) - 1)
        self.assertNotIn('helpful', queued)

    def test_a_finished_run_is_remembered(self):
        saved = {}
        with mock.patch.object(server, '_read_in', return_value={'old:x': 1.0}), \
                mock.patch.object(server.Path, 'write_text', lambda self, text, *a: saved.update(text=text)), mock.patch.object(server.Path, 'replace', lambda self, target: None):
            server.finished('helpful', 'abc', when=5.0)
        self.assertIn('"helpful:abc": 5.0', saved['text'])
        self.assertIn('"old:x": 1.0', saved['text'])


class Rows(unittest.TestCase):
    def test_a_port_8000_chat_shows_as_development_and_a_test_run_as_test(self):
        state = {'rows': [session('d' * 32, 5.0), session('t' * 32, 4.0)], 'at': 1.0, 'busy': False, 'error': None, 'host': 'https://lf', 'project': 'p1'}
        with mock.patch.object(server, 'chats_list', mock.AsyncMock(return_value=[])), mock.patch.object(server, 'production_state', return_value=state), \
                mock.patch.object(store, 'list_chats', return_value=[{'id': 't' * 32}]), mock.patch.object(store, 'load_notes', return_value={}):
            body = TestClient(server.app).get('/api/eval/sessions').json()
        rows = {r['id']: r for r in body['rows']}
        self.assertEqual((rows['d' * 32]['source'], rows['t' * 32]['source']), ('development', 'test'))
        self.assertEqual(body['production']['counts'].get('development'), 2)


class HelpfulItems(unittest.TestCase):
    def test_eval_2_is_the_whole_chat_with_its_own_verdict_and_lane(self):
        ev = server.EVAL_BY_ID['helpful']
        self.assertEqual((ev['num'], ev['unit'], ev['own_verdict'], server.lane_of('helpful')), (2, 'session', True, 'own_judge'))
        self.assertNotIn('ask', server.EVAL_BY_ID)

    def test_its_drawer_shows_the_problems_turn_by_turn_and_what_the_judge_read(self):
        [item] = server._items_helpful([{'verdict': 'fail', 'turns': 4, 'judge_model': 'm', 'prompt': 'p1', 'environment': 'development',
                                         'problems': [{'turn': 4, 'type': 'incomplete', 'what': '#13 also has Zumba.'}], 'critique': 'Missed one gym.', 'conversation': 'THE CONVERSATION'}])
        self.assertEqual((item['verdict'], item['heading'], item['text'], item['memory']), ('fail', 'The whole chat (incomplete)', 'Missed one gym.', 'THE CONVERSATION'))
        self.assertEqual(item['lines'][0], 'Turn 4 · incomplete: #13 also has Zumba.')


TURN = {'session_id': 's', 'turn': 3, 'kind': 'message', 'said': 'nearest gym for your option 1 area', 'verdict': 'fail', 'needed': 'gyms near option 1',
        'handoffs': [{'id': 'H1', 'agent': 'scout_agent', 'text': 'gyms near me', 'verdict': 'fail', 'problem': 'altered', 'why': 'Near option 1 became near me.', 'checks': 'c1'},
                     {'id': 'H2', 'agent': 'answer_agent', 'text': 'Which gym is nearest to the first store?', 'search_ids': ['s1'], 'searches': ['S1 "manyavar stores"'],
                      'verdict': 'pass', 'problem': 'none', 'why': 'Keeps option 1.', 'checks': 'c2'}],
        'relays': [{'agent': 'scout_agent', 'from': 'answer_agent', 'text': 'gyms near Manyavar'}], 'memory': 'THE CHAT', 'judge_model': 'm', 'prompt': 'p'}


class HandoffItems(unittest.TestCase):
    def test_eval_3_is_one_result_per_turn_in_its_own_lane_and_a_chat_with_none_says_no_hand_off(self):
        ev = server.EVAL_BY_ID['handoff']
        self.assertEqual((ev['num'], ev['unit'], ev['own_verdict'], server.lane_of('handoff')), (3, 'turn', True, 'handoff_judge'))
        self.assertEqual(ev['labels'], {'no_calls': 'No hand-off'})
        cell = server._cell(ev, 's', {'s': {'verdict': 'no hand-off', 'ran_at': 1.0}}, {})
        self.assertEqual(cell['verdict'], 'no_calls')

    def test_a_turn_card_has_the_persons_words_and_each_hand_off_with_its_verdict(self):
        [item] = server._items_handoff([TURN])
        self.assertEqual((item['kind'], item['turn'], item['verdict'], item['said']), ('turn', 3, 'fail', 'nearest gym for your option 1 area'))
        self.assertEqual([(h['to'], h['verdict'], h['problem']) for h in item['handoffs']], [('Scout agent', 'fail', 'changed'), ('Answer agent', 'pass', None)])
        self.assertEqual(item['handoffs'][1]['search'], 'S1 "manyavar stores"')
        self.assertEqual(item['relays'], ["The app passed the answer agent's own request to the scout agent: \"gyms near Manyavar\""])

    def test_turns_are_in_order_and_old_results_without_a_turn_are_left_out(self):
        items = server._items_handoff([{**TURN, 'turn': 5}, {'call_id': 'x', 'verdict': 'pass', 'request': 'old'}, {**TURN, 'turn': 2}])
        self.assertEqual([i['turn'] for i in items], [2, 5])


if __name__ == '__main__':
    unittest.main()
