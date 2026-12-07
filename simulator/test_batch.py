"""Offline tests for the background runs: routing test cases run several at once, without a browser, with the evals started after
each one. Run with the app's Python:

    cd simulator && python -m unittest test_batch -v
"""
import asyncio
import json
import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx
from fastapi.testclient import TestClient

import batch
import server
import store

QUERIES = [
    'Find gyms in Benz Circle, Vijayawada, and recommend the best one based on ratings and number of reviews.',
    'Search for vegetarian restaurants in Banjara Hills, Hyderabad. After finding them, suggest the best three options.',
    'Find dermatologists in Koramangala, Bangalore, and recommend which one I should consider based on their ratings and reviews.',
    'Search for swimming pools in Gachibowli, Hyderabad, and suggest the best option based on ratings.',
    'Find cafes in Indiranagar, Bangalore, and recommend the best place for working with a laptop.',
    'Search for hospitals in Vijayawada and suggest the highest-rated options.',
    'Find car service centres in Madhapur, Hyderabad, and recommend the best one based on customer ratings.',
    'Find budget hotels near Vijayawada railway station and recommend the top three based on ratings and reviews.',
    'Search for pharmacies in Benz Circle, Vijayawada, and suggest the best-rated ones.',
    'Find restaurants in Jubilee Hills, Hyderabad. Compare the results and recommend the best option.',
    'Find gyms in HSR Layout, Bangalore. I want you to search first, examine the results, and then tell me which one is best.',
    'Look for eye hospitals in Vijayawada. Once you have the results, compare their ratings and recommend one.',
]


def call(name):
    return {'type': 'tool_call', 'agent': 'coordinator', 'name': name, 'args': {}}


def result(name, **data):
    return {'type': 'tool_result', 'agent': 'coordinator', 'name': name, 'data': data}


DONE = {'type': 'done', 'waiting': False}
WAITING = {'type': 'done', 'waiting': True}
SEARCH_ONLY = [call('scout_agent'), result('scout_agent', status='ready'), {'type': 'message', 'text': 'I found 20 gyms.'}, DONE]
SEARCH_THEN_ANSWER = [call('scout_agent'), result('scout_agent', status='ready'), call('answer_agent'),
                      result('answer_agent', status='answered', answer='Pick #1.'), {'type': 'message', 'text': 'Pick #1.'}, DONE]
ASKS_AREA = [call('scout_agent'), result('scout_agent', status='needs_input', missing=['area']), call('ask_user'),
             {'type': 'interrupt', 'question': 'Which area?'}, WAITING]
CASE = {'id': 'routing-1', 'group': 'routing', 'title': 'R01 · Gyms', 'first': 'find gyms and recommend one', 'replies': [],
        'expect': {'route': ['scout_agent', 'answer_agent'], 'statuses': ['ready'], 'asks': 0}}


def scripted(*streams):
    """A fake app: each request gets the next stream of events. The requests are kept."""
    sent = []

    async def send(body):
        sent.append(body)
        for event in streams[len(sent) - 1]:
            yield event
    return send, sent


def failing(checks):
    return [(c['label'], c['detail']) for c in checks if not c['ok']]


class Cases(unittest.TestCase):
    def setUp(self):
        self.routing = [c for c in server.cases() if c['group'] == 'routing']

    def test_the_twelve_search_and_recommend_queries_word_for_word(self):
        self.assertEqual([c['first'] for c in self.routing], QUERIES)
        self.assertEqual([c['id'] for c in self.routing], [f'routing-{n}' for n in range(1, 13)])
        self.assertEqual([c['title'].split(' ')[0] for c in self.routing], [f'R{n:02}' for n in range(1, 13)])
        self.assertTrue(all(server.CASE_ID.match(c['id']) for c in self.routing))

    def test_each_expects_the_scout_agent_then_the_answer_agent(self):
        for c in self.routing:
            self.assertEqual(c['expect']['route'], ['scout_agent', 'answer_agent'], c['id'])

    def test_a_query_without_an_area_has_an_answer_ready_for_the_question(self):
        replies = {c['title'].split(' ')[0]: c['replies'] for c in self.routing}
        self.assertEqual({k: v for k, v in replies.items() if v}, {'R06': ['Benz Circle'], 'R12': ['Benz Circle']})

    def test_the_older_groups_are_unchanged(self):
        counts = {}
        for c in server.cases():
            counts[c['group']] = counts.get(c['group'], 0) + 1
        self.assertEqual(counts, {'happy': 5, 'ambiguity': 8, 'edge': 28, 'routing': 12})


class Route(unittest.TestCase):
    def test_agents_in_the_order_called_and_questions_left_out(self):
        events = ASKS_AREA[:-1] + SEARCH_THEN_ANSWER
        self.assertEqual(batch.route_of(events), ['scout_agent', 'answer_agent'])

    def test_a_sub_step_of_the_scout_agent_is_not_an_agent_call(self):
        sub = {'type': 'sub', 'kind': 'tool_call', 'name': 'search_places', 'args': {}}
        self.assertEqual(batch.route_of([call('scout_agent'), sub]), ['scout_agent'])


class Checks(unittest.TestCase):
    def test_search_then_answer_passes(self):
        got = batch.check(CASE, SEARCH_THEN_ANSWER, None)
        self.assertEqual((got['passed'], got['outcome'], got['route'], got['reply']), (True, 'passed', ['scout_agent', 'answer_agent'], 'Pick #1.'))
        self.assertEqual([c['label'] for c in got['checks']], ['The chat finished without an error', 'The search finished: scout_agent said ready',
                                                               'Route was scout_agent → answer_agent', 'answer_agent gave an answer'])

    def test_stopping_after_the_search_fails_the_route(self):
        got = batch.check(CASE, SEARCH_ONLY, None)
        self.assertEqual((got['passed'], got['outcome']), (False, 'failed'))
        self.assertEqual(failing(got['checks']), [('Route was scout_agent → answer_agent', 'got scout_agent'), ('answer_agent gave an answer', 'it was not called')])

    def test_an_error_from_the_app_is_errored_not_failed(self):
        got = batch.check(CASE, [{'type': 'error', 'message': 'The model is busy.'}, DONE], None)
        self.assertEqual(got['outcome'], 'error')
        self.assertIn(('The chat finished without an error', 'The model is busy.'), failing(got['checks']))

    def test_an_answer_agent_that_could_not_answer_is_errored(self):
        events = [call('scout_agent'), result('scout_agent', status='ready'), call('answer_agent'), result('answer_agent', status='failed', answer='Busy.'), DONE]
        got = batch.check(CASE, events, None)
        self.assertEqual(got['outcome'], 'error')
        self.assertIn(('answer_agent gave an answer', 'it reported failed'), failing(got['checks']))

    def test_a_search_that_failed_is_errored(self):
        got = batch.check(CASE, [call('scout_agent'), result('scout_agent', status='failed'), DONE], None)
        self.assertEqual(got['outcome'], 'error')

    def test_a_question_the_case_cannot_answer_fails(self):
        got = batch.check(CASE, ASKS_AREA, 'Which area?')
        self.assertEqual((got['passed'], got['outcome']), (False, 'failed'))
        self.assertIn(('Every question had an answer in the test case', 'Which area?'), failing(got['checks']))


class Converse(unittest.IsolatedAsyncioTestCase):
    async def test_one_message_and_the_log_is_the_shape_the_chat_page_saves(self):
        send, sent = scripted(SEARCH_ONLY)
        got = await batch.converse(CASE, send, 'thread-123')
        self.assertEqual(sent, [{'thread_id': 'thread-123', 'message': CASE['first']}])
        self.assertEqual(got['log'], [{'u': CASE['first']}] + [{'ev': e} for e in SEARCH_ONLY])
        self.assertEqual((got['events'], got['turns'], got['unanswered']), (SEARCH_ONLY, 1, None))

    async def test_a_question_is_answered_with_the_scripted_reply(self):
        send, sent = scripted(ASKS_AREA, SEARCH_THEN_ANSWER)
        got = await batch.converse({**CASE, 'replies': ['Benz Circle']}, send, 'thread-123')
        self.assertEqual(sent[1], {'thread_id': 'thread-123', 'message': 'Benz Circle'})
        self.assertIn({'u': 'Benz Circle'}, got['log'])
        self.assertEqual((got['turns'], got['unanswered']), (2, None))

    async def test_a_reply_that_is_not_needed_is_not_sent(self):
        send, sent = scripted(SEARCH_THEN_ANSWER)
        await batch.converse({**CASE, 'replies': ['Benz Circle']}, send, 'thread-123')
        self.assertEqual(len(sent), 1)

    async def test_a_question_without_a_reply_is_reported(self):
        send, _ = scripted(ASKS_AREA)
        got = await batch.converse(CASE, send, 'thread-123')
        self.assertEqual(got['unanswered'], 'Which area?')

    async def test_a_request_for_the_location_is_refused_like_the_browser_would(self):
        asks = [call('scout_agent'), result('scout_agent', status='needs_input', missing=['location']), call('ask_browser'), {'type': 'browser'}, WAITING]
        send, sent = scripted(asks, SEARCH_ONLY)
        await batch.converse(CASE, send, 'thread-123')
        self.assertEqual(sent[1], {'thread_id': 'thread-123', 'location_error': 'denied'})

    async def test_a_reply_that_stops_halfway_is_an_error(self):
        send, _ = scripted([call('scout_agent')])
        got = await batch.converse(CASE, send, 'thread-123')
        self.assertEqual(got['events'][-1], {'type': 'error', 'message': 'The reply stopped before it was finished.'})

    async def test_an_app_that_keeps_asking_is_stopped(self):
        asks = [{'type': 'browser'}, WAITING]
        send, sent = scripted(*[asks] * 20)
        got = await batch.converse(CASE, send, 'thread-123')
        self.assertEqual(len(sent), batch.MAX_TURNS)
        self.assertIsNotNone(got['unanswered'])


class SendToApp(unittest.IsolatedAsyncioTestCase):
    async def events(self, handler, signed=None):
        async def headers(fresh):
            if signed is not None:
                signed.append(fresh)
            return {'Authorization': 'Bearer new' if fresh else 'Bearer old'}
        return [e async for e in batch.send_to_app('http://app', {'message': 'hi'}, headers, httpx.MockTransport(handler))]

    async def test_reads_the_event_stream(self):
        stream = ''.join(f'data: {json.dumps(e, ensure_ascii=False)}\n\n' for e in [{'type': 'message', 'text': 'two lines'}, DONE])
        seen = []

        def handler(request):
            seen.append((str(request.url), json.loads(request.content), request.headers['authorization']))
            return httpx.Response(200, content=stream.encode('utf-8'))
        self.assertEqual(await self.events(handler), [{'type': 'message', 'text': 'two lines'}, DONE])
        self.assertEqual(seen, [('http://app/api/chat', {'message': 'hi'}, 'Bearer old')])

    async def test_signs_in_again_once_when_the_session_has_ended(self):
        signed = []

        def handler(request):
            if request.headers['authorization'] == 'Bearer old':
                return httpx.Response(401, json={'error': 'Sign in.'})
            return httpx.Response(200, content=b'data: {"type": "done", "waiting": false}\n\n')
        self.assertEqual(await self.events(handler, signed), [DONE])
        self.assertEqual(signed, [False, True])

    async def test_a_refusal_is_shown_as_an_error(self):
        got = await self.events(lambda request: httpx.Response(429, json={'error': 'Too many messages.'}))
        self.assertEqual(got, [{'type': 'error', 'message': 'Too many messages.'}, DONE])

    async def test_an_app_that_cannot_be_reached_is_shown_as_an_error(self):
        def handler(request):
            raise httpx.ConnectError('refused')
        got = await self.events(handler)
        self.assertEqual([e['type'] for e in got], ['error', 'done'])
        self.assertIn('not reachable', got[0]['message'])


class RunBatch(unittest.IsolatedAsyncioTestCase):
    async def run_them(self, parallel, crash=()):
        now, most, finished = 0, 0, []

        async def work(case):
            nonlocal now, most
            now += 1
            most = max(most, now)
            await asyncio.sleep(0.01)
            now -= 1
            if case in crash:
                raise RuntimeError('boom')
            finished.append(case)
        await batch.run_batch(list(range(6)), work, parallel)
        return most, sorted(finished)

    async def test_runs_that_many_at_once(self):
        self.assertEqual(await self.run_them(3), (3, [0, 1, 2, 3, 4, 5]))
        self.assertEqual((await self.run_them(6))[0], 6)

    async def test_one_crash_does_not_stop_the_others(self):
        self.assertEqual((await self.run_them(2, crash=(1,)))[1], [0, 2, 3, 4, 5])


class TracesReady(unittest.IsolatedAsyncioTestCase):
    async def ready(self, *polls, turns=2, tries=5):
        left = list(polls)

        def fetch(session_id):
            got = left.pop(0) if len(left) > 1 else left[0]
            if isinstance(got, Exception):
                raise got
            return got
        return await batch.traces_ready('s', turns, fetch, tries=tries, pause=0), len(polls) - len(left)

    async def test_waits_for_every_turn_and_for_the_list_to_stop_growing(self):
        run, step = {'name': 'Coordinator'}, {'name': 'Coordinator: model call'}
        ready, polls = await self.ready([], [run], [run, step, run], [run, step, run, step], [run, step, run, step], [])
        self.assertEqual((ready, polls), (True, 5))  # the fifth look is the first that brought nothing new

    async def test_gives_up_when_the_traces_never_come(self):
        self.assertFalse((await self.ready([]))[0])
        self.assertFalse((await self.ready([{'name': 'Coordinator'}]))[0])  # one turn of two

    async def test_a_busy_langfuse_is_asked_again(self):
        runs = [{'name': 'Coordinator'}] * 2
        self.assertTrue((await self.ready(RuntimeError('429'), runs, runs))[0])


class Store(unittest.TestCase):
    def test_saving_while_the_dashboard_reads_does_not_fail(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(store, 'DATA_DIR', Path(tmp)):
            stop, errors = threading.Event(), []

            def read():
                while not stop.is_set():
                    store.load_runs()
                    store.load_results()
            readers = [threading.Thread(target=read) for _ in range(4)]
            for t in readers:
                t.start()
            try:
                for n in range(150):
                    store.save_run({'case_id': f'routing-{n}', 'n': n})
            except OSError as error:
                errors.append(error)
            finally:
                stop.set()
                for t in readers:
                    t.join()
            self.assertEqual(errors, [])
            self.assertEqual(len(store.load_runs()), 150)


class BatchApi(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.queued, self.streams, self.running, self.most = [], {}, 0, 0
        self.hold = 0.0

        async def send(base_url, body, headers, transport=None):
            self.running += 1
            self.most = max(self.most, self.running)
            await asyncio.sleep(self.hold)
            self.running -= 1
            for event in self.streams.get(body.get('message'), SEARCH_THEN_ANSWER):
                yield event

        async def ready():
            return None
        patches = [mock.patch.object(store, 'DATA_DIR', Path(tmp.name)), mock.patch.object(batch, 'send_to_app', send),
                   mock.patch.object(server, 'app_ready', ready), mock.patch.object(server, 'queue_eval', lambda e, s: self.queued.append((e, s)) or True),
                   mock.patch.object(server, 'session_observations', lambda sid: [{'name': 'Coordinator'}]), mock.patch.object(server, 'TRACE_PAUSE', 0),
                   mock.patch.object(server, 'BATCH', server.empty_batch())]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        client = TestClient(server.app)
        self.client = client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)

    def start(self, **body):
        return self.client.post('/api/batch', json={'group': 'routing', **body})

    def finished(self, evals=True):
        end = time.time() + 10
        while time.time() < end:
            state = self.client.get('/api/batch').json()
            waiting = [c for c in state['cases'].values() if c.get('evals') == 'waiting for the traces']
            if not state['running'] and not (evals and waiting):
                return state
            time.sleep(0.02)
        self.fail('the batch did not finish')

    def test_runs_every_routing_case_several_at_once_and_saves_each(self):
        self.hold = 0.05
        reply = self.start(parallel=4, evals=False)
        self.assertEqual((reply.status_code, len(reply.json()['started']), reply.json()['parallel']), (200, 12, 4))
        state = self.finished()
        self.assertEqual(self.most, 4)
        self.assertEqual({c['state'] for c in state['cases'].values()}, {'done'})
        runs = self.client.get('/api/runs').json()
        self.assertEqual(sorted(r['case_id'] for r in runs), sorted(f'routing-{n}' for n in range(1, 13)))
        self.assertEqual({(r['group'], r['outcome'], r['reply']) for r in runs}, {('routing', 'passed', 'Pick #1.')})
        chat = store.load_chat(runs[0]['chat_id'])
        self.assertEqual(chat['title'], runs[0]['title'])
        self.assertIn('u', chat['log'][0])
        self.assertGreater(chat['updated'], 1e12)  # milliseconds, as the page writes it
        self.assertEqual(self.queued, [])
        self.assertEqual({c['evals'] for c in state['cases'].values()}, {'off'})

    def test_every_eval_is_queued_after_a_run_with_the_rule_only_one_first(self):
        self.start(ids=['routing-1'])
        state = self.finished()
        chat = state['cases']['routing-1']['chat_id']
        self.assertEqual({s for _, s in self.queued}, {chat})
        self.assertEqual(sorted(e for e, _ in self.queued), sorted(e['id'] for e in server.EVALS))
        self.assertEqual(self.queued[0][0], 'ask_browser')
        self.assertEqual(state['cases']['routing-1']['evals'], 'queued')
        self.assertEqual(sorted(state['cases']['routing-1']['results']), sorted(e['id'] for e in server.EVALS))
        self.assertEqual(state['cases']['routing-1']['results']['answer_call'], {'state': 'not_run', 'verdict': None})

    def test_only_the_evals_asked_for(self):
        self.start(ids=['routing-1'], evals=['ask_browser'])
        self.finished()
        self.assertEqual([e for e, _ in self.queued], ['ask_browser'])

    def test_a_failed_route_still_gets_its_evals_and_an_errored_run_does_not(self):
        cases = {c['id']: c for c in server.cases()}
        self.streams = {cases['routing-1']['first']: SEARCH_ONLY, cases['routing-2']['first']: [{'type': 'error', 'message': 'Busy.'}, DONE]}
        self.start(ids=['routing-1', 'routing-2'], evals=['ask_browser'])
        state = self.finished()
        one, two = state['cases']['routing-1'], state['cases']['routing-2']
        self.assertEqual((one['outcome'], two['outcome']), ('failed', 'error'))
        self.assertEqual([s for _, s in self.queued], [one['chat_id']])
        self.assertEqual(two['evals'], 'not run: the chat errored')

    def test_traces_that_never_come_are_said_so(self):
        with mock.patch.object(server, 'session_observations', lambda sid: []), mock.patch.object(server, 'TRACE_TRIES', 2):
            self.start(ids=['routing-1'])
            state = self.finished()
        self.assertEqual(self.queued, [])
        self.assertIn('did not appear in Langfuse', state['cases']['routing-1']['evals'])

    def test_a_crash_in_one_case_is_recorded_as_errored(self):
        with mock.patch.object(batch, 'check', side_effect=KeyError('odd')):
            self.start(ids=['routing-1'], evals=False)
            state = self.finished()
        self.assertEqual((state['cases']['routing-1']['state'], state['cases']['routing-1']['outcome']), ('done', 'error'))
        self.assertEqual(self.client.get('/api/runs').json()[0]['outcome'], 'error')

    def test_a_result_that_cannot_be_saved_is_not_left_running(self):
        with mock.patch.object(store, 'save_run', side_effect=OSError('disk full')):
            self.start(ids=['routing-1'], evals=False)
            state = self.finished()
        one = state['cases']['routing-1']
        self.assertEqual((one['state'], one['outcome'], one['evals']), ('done', 'error', 'not run: the result could not be saved'))

    def test_a_second_batch_waits_for_the_first(self):
        self.hold = 0.2
        self.assertEqual(self.start(ids=['routing-1'], evals=False).status_code, 200)
        second = self.start(ids=['routing-2'], evals=False)
        self.assertEqual(second.status_code, 409)
        self.finished()
        self.assertEqual(self.start(ids=['routing-2'], evals=False).status_code, 200)
        self.finished()

    def test_requests_that_cannot_run(self):
        self.assertEqual(self.client.post('/api/batch', content=b'not json').status_code, 400)
        self.assertEqual(self.client.post('/api/batch', json={'group': 'happy'}).status_code, 400)  # no routing expectation
        self.assertEqual(self.start(ids=['routing-99']).status_code, 400)
        self.assertEqual(self.start(parallel='many').status_code, 400)
        self.assertEqual(self.start(evals=['nonsense']).status_code, 400)

    def test_an_app_that_is_not_ready_starts_nothing(self):
        async def down():
            return 'The app under test is not reachable.'
        with mock.patch.object(server, 'app_ready', down):
            reply = self.start()
        self.assertEqual((reply.status_code, reply.json()['error']), (502, 'The app under test is not reachable.'))
        self.assertFalse(self.client.get('/api/batch').json()['running'])


class CasesForThePage(unittest.TestCase):
    """The Test cases page draws a routing card from /api/cases alone: the case, its last run and that chat's eval results."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        files = {e['id']: ({}, {}) for e in server.EVALS}
        files['ask_browser'] = ({'chat-0001': {'verdict': 'does not apply', 'ran_at': 1.0}}, {})
        files['answer_call'] = ({'chat-0001': {'verdict': 'fail', 'ran_at': 1.0}}, {})
        patches = [mock.patch.object(store, 'DATA_DIR', Path(tmp.name)), mock.patch.object(server, '_eval_files', lambda: files),
                   mock.patch.dict(server.EVAL_STATE, {'handoff:chat-0001': 'running'}, clear=True)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        for case_id, group, chat in (('routing-1', 'routing', 'chat-0001'), ('happy-1', 'happy', 'chat-0002')):
            store.save_run({'case_id': case_id, 'group': group, 'chat_id': chat, 'passed': False, 'outcome': 'failed'})
        self.cases = {c['id']: c for c in TestClient(server.app).get('/api/cases').json()}

    def test_a_routing_case_that_ran_carries_every_eval_of_its_last_chat_in_order(self):
        evals = self.cases['routing-1']['evals']
        self.assertEqual([(e['num'], e['title']) for e in evals], [(e['num'], e['title']) for e in server.EVALS])
        shown = {e['num']: (e['state'], e['verdict']) for e in evals}
        self.assertEqual((shown[6], shown[7], shown[3], shown[1]), (('done', 'na'), ('done', 'fail'), ('running', None), ('not_run', None)))

    def test_other_cases_carry_none(self):
        self.assertNotIn('evals', self.cases['routing-2'])  # never run
        self.assertNotIn('evals', self.cases['happy-1'])  # not a background case
        self.assertEqual(self.cases['happy-1']['last']['chat_id'], 'chat-0002')


class QueueEval(unittest.TestCase):
    def test_queues_once(self):
        lanes = {'rules': queue.Queue(), 'own_judge': queue.Queue()}
        with mock.patch.object(server, 'EVAL_QUEUE', queue.Queue()), mock.patch.object(server, 'EVAL_LANES', lanes), mock.patch.dict(server.EVAL_STATE, {}, clear=True):
            self.assertTrue(server.queue_eval('ask_browser', 'session-1'))
            self.assertFalse(server.queue_eval('ask_browser', 'session-1'))
            self.assertEqual(lanes['rules'].qsize(), 1)  # a rule-only eval waits in its own lane
            self.assertEqual(server.EVAL_STATE, {'ask_browser:session-1': 'queued'})

    def test_each_kind_of_eval_has_its_own_lane(self):
        self.assertEqual([server.lane_of(e) for e in ('ask_browser', 'helpful', 'handoff', 'scout_call')], ['rules', 'own_judge', 'handoff_judge', 'judge'])


if __name__ == '__main__':
    unittest.main()
