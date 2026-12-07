"""Offline tests for eval 7: no Langfuse, no judge model (any network connection fails the test). Run with the app's Python:

    cd "evals suit/coordinator_answer_call" && python -m unittest test_answer_call -v
"""
import io
import json
import socket
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import answer_call_calibrate as cal  # noqa: E402
import answer_call_eval as ev  # noqa: E402

_network = []


def setUpModule():
    """The safety stop: these tests must never reach Langfuse or a model. A test that forgets a fake fails here instead."""
    def refuse(*args, **kwargs):
        raise AssertionError('a unit test tried to open a network connection')
    for target in ('socket.socket.connect', 'socket.socket.connect_ex', 'socket.create_connection', 'socket.getaddrinfo'):
        patch = mock.patch(target, refuse)
        patch.start()
        _network.append(patch)


def tearDownModule():
    while _network:
        _network.pop().stop()


def tool_definition(name):
    return {'role': 'tool', 'content': {'type': 'function', 'function': {'name': name}}}


# how Langfuse lists the tools a model call was offered: after the chat, as tool messages with a dict as content
TOOLS = [tool_definition(n) for n in ('ask_user', 'ask_browser', 'scout_agent', 'answer_agent')]
OLD_TOOLS = [tool_definition(n) for n in ('ask_user', 'scout_agent')]  # a chat from before the answer agent existed
SYSTEM = {'role': 'system', 'content': 'You are the Coordinator'}


def user(text):
    return {'role': 'user', 'content': text}


def called(name, **args):
    return {'role': 'assistant', 'content': '', 'tool_calls': [{'name': name, 'args': args}]}


def said(text):
    return {'role': 'assistant', 'content': text}


def report(status, **more):
    return {'role': 'tool', 'name': 'scout_agent', 'content': json.dumps({'status': status, **more})}


def tool_message(name, content):
    return {'role': 'tool', 'name': name, 'content': content}


def answer_result(words):
    return tool_message('answer_agent', json.dumps({'status': 'answered' if words else 'failed', 'answer': words, 'searches': []}))


class FakePrompt:
    version = 7

    def compile(self, **values):
        return json.dumps(values)


def no_judge(prompt):
    raise AssertionError('the judge model must not be asked here')


def says(answer, critique='because'):
    return lambda prompt: {'critique': critique, 'should_call_answer': answer}


class Doing(unittest.TestCase):
    def test_a_call_to_the_answer_agent(self):
        out = called('answer_agent', question='Which gym opens earliest?', search_ids=['s1'])
        self.assertEqual(ev.action_of(out), (True, 'Called the answer agent: "Which gym opens earliest?"'))

    def test_what_it_did_instead(self):
        self.assertEqual(ev.action_of(called('scout_agent', request='gyms in HSR Layout')), (False, 'Called the scout agent: "gyms in HSR Layout"'))
        self.assertEqual(ev.action_of(called('ask_user', question='Which city?')), (False, 'Asked the person: "Which city?"'))
        self.assertEqual(ev.action_of(called('ask_browser')), (False, "Asked the person's browser for their position"))
        self.assertEqual(ev.action_of(said('Tell me more.')), (False, 'Replied to the person in text: "Tell me more."'))
        self.assertEqual(ev.action_of(said(' ')), (False, 'Said nothing (an empty reply, no tool call)'))

    def test_an_answer_agent_call_next_to_another_tool_still_counts(self):
        out = {'role': 'assistant', 'content': '', 'tool_calls': [{'name': 'scout_agent', 'args': {'request': 'r'}}, {'name': 'answer_agent', 'args': {'question': 'q'}}]}
        self.assertEqual(ev.action_of(out), (True, 'Called the answer agent: "q"'))


class Verdicts(unittest.TestCase):
    def test_every_combination(self):
        self.assertEqual(ev.verdict_of('yes', True), ('pass', 'none'))
        self.assertEqual(ev.verdict_of('yes', False), ('fail', 'not_called'))
        # not a question for the answer agent (a search, thanks, a relayed report...): the eval does not apply, unless it was called anyway
        self.assertEqual(ev.verdict_of('no', False), ('na', None))
        self.assertEqual(ev.verdict_of('no', True), ('fail', 'called_wrongly'))
        self.assertEqual(ev.verdict_of(None, True), ('unknown', None))
        for was_called in (True, False):  # does not apply is neither a pass nor a fail
            self.assertEqual(ev.verdict_of('na', was_called), ('na', None))

    def test_a_session_passes_only_if_every_judged_call_passes(self):
        p, f, u, n = ({'verdict': v} for v in ('pass', 'fail', 'unknown', 'na'))
        self.assertEqual(ev.session_verdict([p, p, p]), 'pass')
        self.assertEqual(ev.session_verdict([p, f, p]), 'fail')
        self.assertEqual(ev.session_verdict([p, u]), 'unknown')
        self.assertEqual(ev.session_verdict([u, f]), 'fail')
        self.assertEqual(ev.session_verdict([p, n]), 'pass')  # a call that does not apply is not counted
        self.assertEqual(ev.session_verdict([f, n]), 'fail')
        self.assertEqual(ev.session_verdict([u, n]), 'unknown')

    def test_a_session_with_nothing_that_applies_says_so(self):
        self.assertEqual(ev.session_verdict([{'verdict': 'na'}, {'verdict': 'na'}]), 'does not apply')
        self.assertEqual(ev.session_verdict([]), 'no coordinator call')


class Judging(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(ev, 'judge_prompt', return_value=FakePrompt())
        patch.start()
        self.addCleanup(patch.stop)

    @staticmethod
    def call(trigger, latest, did_call=False, offered=True):
        return {'trigger': trigger, 'latest': latest, 'memory': f'Person: {latest}', 'called_answer': did_call, 'did': 'x', 'has_answer_agent': offered}

    def test_the_person_s_words_go_to_the_judge_with_the_conversation_and_never_the_coordinators_choice(self):
        for trigger in ('person_message', 'person_answer'):
            seen = []

            def ask(prompt):
                seen.append(json.loads(prompt))
                return {'critique': 'a question about the gyms', 'should_call_answer': 'Yes'}
            result = ev.judge(self.call(trigger, 'which one opens earliest?'), ask=ask)
            self.assertEqual((result['expected'], result['verdict'], result['failure_type']), ('yes', 'fail', 'not_called'))
            self.assertEqual(seen, [{'memory': 'Person: which one opens earliest?', 'latest': 'which one opens earliest?', 'trigger': trigger}])
            self.assertIn('prompt v7', result['source'])
            self.assertEqual(result['critique'], 'a question about the gyms')

    def test_the_four_outcomes_of_a_judged_call(self):
        outcomes = [(says('yes'), True, ('pass', 'none')), (says('yes'), False, ('fail', 'not_called')),
                    (says('no'), True, ('fail', 'called_wrongly')), (says('no'), False, ('na', None))]
        for ask, did_call, want in outcomes:
            result = ev.judge(self.call('person_message', 'x', did_call), ask=ask)
            self.assertEqual((result['verdict'], result['failure_type']), want)

    def test_a_judge_that_cannot_answer_leaves_the_call_unknown(self):
        for reply in (None, {}, {'should_call_answer': 'maybe'}, {'should_call_scout': 'yes'}, 'yes', ['yes']):
            result = ev.judge(self.call('person_message', 'hmm', True), ask=lambda p, r=reply: r)
            self.assertEqual((result['expected'], result['verdict']), (None, 'unknown'), reply)

    def flaky(self, *errors, then=None):
        """A judge that fails with each of `errors` in turn and then answers."""
        left, asked = list(errors), []

        def ask(prompt):
            asked.append(prompt)
            if left:
                raise left.pop(0)
            return then or {'critique': 'ok', 'should_call_answer': 'no'}
        return ask, asked

    def test_a_judge_call_that_times_out_or_drops_is_tried_again(self):
        ask, asked = self.flaky(TimeoutError('The read operation timed out'), urllib.error.URLError('reset'), ConnectionResetError())
        with mock.patch.object(ev.time, 'sleep'), redirect_stdout(io.StringIO()):
            result = ev.judge(self.call('person_message', 'hi'), ask=ask)
        self.assertEqual((result['expected'], len(asked)), ('no', 4))

    def test_a_judge_that_keeps_timing_out_stops_the_run_instead_of_crashing_it(self):
        ask, asked = self.flaky(*[TimeoutError()] * 9)
        with mock.patch.object(ev.time, 'sleep'), redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, 'did not answer'):  # run() stops cleanly on this and --missing carries on later
                ev.judge(self.call('person_message', 'hi'), ask=ask)
        self.assertEqual(len(asked), ev.JUDGE_TRIES)

    def test_a_refused_judge_call_is_not_tried_again(self):
        ask, asked = self.flaky(urllib.error.HTTPError('u', 401, 'no', {}, None))
        with self.assertRaises(urllib.error.HTTPError):
            ev.judge(self.call('person_message', 'hi'), ask=ask)
        self.assertEqual(len(asked), 1)

    def test_after_a_scout_report_no_model_is_asked_and_no_answer_call_is_expected(self):
        result = ev.judge(self.call('scout_report', 'ready'), ask=no_judge)
        self.assertEqual((result['expected'], result['source'], result['verdict']), ('no', 'rule', 'na'))
        self.assertIn('ready', result['critique'])
        self.assertEqual(ev.judge(self.call('scout_report', 'ready', True), ask=no_judge)['failure_type'], 'called_wrongly')

    def test_the_rule_after_a_scout_report_lives_in_one_place(self):
        """A later step of the app may want answer_agent right after a search: only this function then changes."""
        with mock.patch.object(ev, 'rule_after_a_scout_report', return_value=('yes', 'flipped')):
            result = ev.judge(self.call('scout_report', 'ready'), ask=no_judge)
        self.assertEqual((result['expected'], result['critique'], result['verdict']), ('yes', 'flipped', 'fail'))

    def test_after_the_browser_answered_no_answer_call_is_expected(self):
        result = ev.judge(self.call('browser_answer', 'Position received.'), ask=no_judge)
        self.assertEqual((result['expected'], result['source'], result['verdict']), ('no', 'rule', 'na'))
        self.assertIn('Position received.', result['critique'])
        self.assertEqual(ev.judge(self.call('browser_answer', 'Position received.', True), ask=no_judge)['failure_type'], 'called_wrongly')

    def test_after_the_answer_agent_gave_words_no_further_call_is_expected(self):
        result = ev.judge(self.call('answer_report', True), ask=no_judge)
        self.assertEqual((result['expected'], result['source'], result['verdict']), ('no', 'rule', 'na'))
        self.assertEqual(ev.judge(self.call('answer_report', True, True), ask=no_judge)['failure_type'], 'called_wrongly')

    def test_after_the_answer_agent_gave_no_words_the_call_is_not_judged(self):
        for did_call in (True, False):
            result = ev.judge(self.call('answer_report', False, did_call), ask=no_judge)
            self.assertEqual((result['expected'], result['source'], result['verdict'], result['failure_type']), ('na', 'rule', 'na', None))

    def test_a_chat_without_the_answer_agent_does_not_apply(self):
        """Old chats were never offered answer_agent: they cannot be failed for not calling it, and no model is asked."""
        for trigger, latest in (('person_message', 'which is closest?'), ('person_answer', 'x'), ('scout_report', 'ready'), ('browser_answer', 'Position received.'),
                                ('other', None)):
            result = ev.judge(self.call(trigger, latest, offered=False), ask=no_judge)
            self.assertEqual((result['expected'], result['source'], result['verdict']), ('na', 'rule', 'na'), trigger)
            self.assertIn('answer_agent', result['critique'])

    def test_a_conversation_that_ends_with_neither_is_undecided(self):
        result = ev.judge(self.call('other', None), ask=no_judge)
        self.assertEqual((result['expected'], result['verdict']), (None, 'unknown'))


def generation(call_id, time, messages, output, session='sess1'):
    return {'id': call_id, 'sessionId': session, 'startTime': time, 'input': json.dumps(messages), 'output': json.dumps(output) if output is not None else None}


READY = report('ready', search={'id': 's1', 'count': 20})


class Pulling(unittest.TestCase):
    """Shaped like a real chat (384d8ef2...): a search, follow-ups about it, one named place that was not searched, and a model call that failed."""

    def session(self):
        m1 = [SYSTEM, user('gyms in Koramangala Bangalore')]
        m2 = m1 + [called('scout_agent', request='gyms in Koramangala Bangalore'), READY]
        m3 = m2 + [said('I found 20 gyms.'), user('which one opens earliest?')]
        m4 = m3 + [called('answer_agent', question='Which gym opens earliest?'), answer_result('Live Fitness Gym, 5 am.'), said('Live Fitness Gym, 5 am.'), user('does it have parking?')]
        m5 = m4 + [said('I cannot check that.'), user('thanks')]
        rows = [generation('g1', '2026-11-30T02:28:00Z', m1 + TOOLS, called('scout_agent', request='gyms in Koramangala Bangalore')),
                generation('g2', '2026-11-30T02:29:00Z', m2 + TOOLS, said('I found 20 gyms.')),
                generation('g3', '2026-11-30T02:30:00Z', m3 + TOOLS, called('answer_agent', question='Which gym opens earliest?')),
                generation('g4', '2026-11-30T02:31:00Z', m4 + TOOLS, said('I cannot check that.')),
                generation('g5', '2026-11-30T02:32:00Z', m5 + TOOLS, called('answer_agent', question='thanks')),
                generation('gx', '2026-11-30T02:33:00Z', m5 + TOOLS, None)]  # failed (rate limit) and retried: no output, no decision
        return list(reversed(rows))  # Langfuse does not promise an order

    def judge_by_words(self, prompt):
        latest = json.loads(prompt)['latest']
        return {'critique': latest, 'should_call_answer': 'yes' if latest in ('which one opens earliest?', 'does it have parking?') else 'no'}

    def test_every_model_call_with_an_output_is_read_oldest_first(self):
        with mock.patch.object(ev.eval_core, '_paged', return_value=self.session()) as paged:
            calls = ev.pull_calls('sess1')
        self.assertEqual([c['call_id'] for c in calls], ['g1', 'g2', 'g3', 'g4', 'g5'])
        flt = paged.call_args[0][0]
        self.assertIn({'type': 'string', 'column': 'name', 'operator': '=', 'value': 'Coordinator: model call'}, flt)
        self.assertIn({'type': 'string', 'column': 'sessionId', 'operator': '=', 'value': 'sess1'}, flt)
        self.assertEqual([(c['trigger'], c['called_answer'], c['has_answer_agent']) for c in calls],
                         [('person_message', False, True), ('scout_report', False, True), ('person_message', True, True), ('person_message', False, True),
                          ('person_message', True, True)])
        self.assertIn('Person: does it have parking?', calls[3]['memory'])
        self.assertNotIn('"type": "function"', calls[3]['memory'])  # the tool definitions are not part of the chat
        self.assertEqual(calls[3]['did'], 'Replied to the person in text: "I cannot check that."')

    def test_one_missed_call_and_one_wrong_call_fail_the_session(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(ev, 'HERE', Path(folder)), mock.patch.object(ev, 'judge_prompt', return_value=FakePrompt()), \
                mock.patch.object(ev.eval_core, '_paged', return_value=self.session()), mock.patch.object(ev.eval_core, '_ask', self.judge_by_words):
            results = ev.run_session('sess1')
            self.assertEqual([r['verdict'] for r in results], ['na', 'na', 'pass', 'fail', 'fail'])  # a search and a relayed report do not apply
            self.assertEqual([r['failure_type'] for r in results if r['verdict'] == 'fail'], ['not_called', 'called_wrongly'])
            saved = json.loads((Path(folder) / 'answer_call_sessions.json').read_text(encoding='utf-8'))['sess1']
            self.assertEqual((saved['verdict'], saved['calls'], saved['failed_calls'], saved['prompt']), ('fail', 5, 2, 'v7'))
            self.assertEqual(saved['judge_model'], ev.eval_core.MODEL)
            self.assertEqual([r['call_id'] for r in json.loads((Path(folder) / 'answer_call_results.json').read_text(encoding='utf-8'))], ['g1', 'g2', 'g3', 'g4', 'g5'])

    def test_an_old_chat_does_not_apply_and_asks_neither_the_judge_nor_for_its_prompt(self):
        m1 = [SYSTEM, user('gyms in Koramangala Bangalore')]
        m3 = m1 + [called('scout_agent', request='gyms'), READY, said('Found 20 gyms.'), user('which one is closest?')]
        rows = [generation('o1', '2026-11-18T09:00:00Z', m1 + OLD_TOOLS, called('scout_agent', request='gyms'), session='old'),
                generation('o2', '2026-11-18T09:01:00Z', m3 + OLD_TOOLS, called('scout_agent', request='closest gym'), session='old')]
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(ev, 'HERE', Path(folder)), \
                mock.patch.object(ev, 'judge_prompt', side_effect=AssertionError('no prompt is needed')), \
                mock.patch.object(ev.eval_core, '_paged', return_value=rows), mock.patch.object(ev.eval_core, '_ask', side_effect=AssertionError('no judge is needed')):
            results = ev.run_session('old')
            self.assertEqual([r['verdict'] for r in results], ['na', 'na'])
            saved = json.loads((Path(folder) / 'answer_call_sessions.json').read_text(encoding='utf-8'))['old']
            self.assertEqual((saved['verdict'], saved['calls'], saved['failed_calls'], saved['prompt']), ('does not apply', 2, 0, None))

    def test_a_second_run_replaces_the_session_s_results_and_keeps_the_others(self):
        m1 = [SYSTEM, user('hello')]
        first = [generation('a1', '2026-11-30T09:00:00Z', m1 + TOOLS, said('Hi!'), session='a')]
        second = [generation('b1', '2026-11-29T09:00:00Z', m1 + TOOLS, said('Hi!'), session='b')]
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(ev, 'HERE', Path(folder)), mock.patch.object(ev, 'judge_prompt', return_value=FakePrompt()):
            for sid, rows, answer in (('a', first, 'no'), ('b', second, 'no'), ('a', first, 'yes')):
                with mock.patch.object(ev.eval_core, '_paged', return_value=rows):
                    ev.run_session(sid, ask=says(answer))
            results = json.loads((Path(folder) / 'answer_call_results.json').read_text(encoding='utf-8'))
            self.assertEqual([(r['call_id'], r['verdict']) for r in results], [('b1', 'na'), ('a1', 'fail')])  # oldest first
            sessions = json.loads((Path(folder) / 'answer_call_sessions.json').read_text(encoding='utf-8'))
            self.assertEqual((sessions['a']['verdict'], sessions['b']['verdict']), ('fail', 'does not apply'))


def result(verdict='pass', **more):
    return {'verdict': verdict, 'failure_type': 'none', 'trigger': 'person_message', 'expected': 'yes', 'did': 'x', 'memory': '', 'source': 'rule', 'critique': '', **more}


class CommandLine(unittest.TestCase):
    def quietly(self, function, *args, **kwargs):
        out = io.StringIO()
        with redirect_stdout(out):
            value = function(*args, **kwargs)
        return value, out.getvalue()

    def test_a_run_over_many_sessions_stops_cleanly_when_the_judge_model_hits_its_limit(self):
        def fake(sid, ask=None):
            if sid == 's2':
                raise RuntimeError('judge model limit reached, try again in 14 min')
            return [result()]
        with mock.patch.object(ev, 'run_session', fake):
            summary, printed = self.quietly(ev.run, ['s1', 's2', 's3'])
        self.assertEqual(summary, {'s1': 'pass'})  # what was done is kept, the rest waits for the next run (--missing)
        self.assertIn('stopped at session s2', printed)

    def test_the_printed_report_shows_every_call_and_explains_the_failures(self):
        results = [result(memory='Person: first'), result('fail', failure_type='not_called', critique='it is a follow-up', memory='Person: second'),
                   result('na', failure_type=None, expected='na', memory='Person: third')]
        with mock.patch.object(ev, 'run_session', return_value=results):
            summary, printed = self.quietly(ev.run, ['s1'])
        self.assertEqual(summary, {'s1': 'fail'})
        self.assertIn('call 2: FAIL', printed)
        self.assertIn('it is a follow-up', printed)
        self.assertIn('does not apply', printed)
        self.assertNotIn('Person: first', printed)  # a pass is not explained without --show
        self.assertNotIn('Person: third', printed)  # nor is a call that does not apply
        with mock.patch.object(ev, 'run_session', return_value=results):
            _, printed = self.quietly(ev.run, ['s1'], show=True)
        self.assertIn('Person: first', printed)

    def test_session_ids_all_and_missing(self):
        everything = [{'session_id': 's2'}, {'session_id': 's1'}, {'session_id': None}, {'session_id': 's2'}]
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(ev, 'HERE', Path(folder)), mock.patch.object(ev, 'run', return_value={}) as run, \
                mock.patch.object(ev, 'pull_calls', return_value=everything):
            (Path(folder) / 'answer_call_sessions.json').write_text(json.dumps({'s1': {'verdict': 'pass'}}), encoding='utf-8')
            for argv, want in ((['abc', 'def'], ['abc', 'def']), (['--all'], ['s1', 's2']), (['--all', '--missing'], ['s2'])):
                self.quietly(ev.main, argv)
                self.assertEqual(run.call_args[0][0], want, argv)
            self.assertFalse(run.call_args[1]['show'])
            self.quietly(ev.main, ['abc', '--show'])
            self.assertTrue(run.call_args[1]['show'])

    def test_no_session_prints_the_usage(self):
        with mock.patch.object(ev, 'run', side_effect=AssertionError('nothing to run')):
            with self.assertRaises(SystemExit) as stop:
                ev.main([])
        self.assertIn('usage:', str(stop.exception))


class Calibration(unittest.TestCase):
    CASES = [{'id': 'd1', 'split': 'dev', 'label': 'yes', 'trigger': 'person_message', 'latest': 'a', 'memory': 'Person: a'},
             {'id': 'd2', 'split': 'dev', 'label': 'yes', 'trigger': 'person_message', 'latest': 'b', 'memory': 'Person: b'},
             {'id': 'd3', 'split': 'dev', 'label': 'no', 'trigger': 'person_answer', 'latest': 'c', 'memory': 'Person answered: c', 'borderline': True},
             {'id': 't1', 'split': 'test', 'label': 'no', 'trigger': 'person_message', 'latest': 'd', 'memory': 'Person: d'},
             {'id': 'tr', 'split': 'train', 'label': 'no', 'trigger': 'person_message', 'latest': 'e', 'memory': 'Person: e'}]

    def run_split(self, split, answers):
        with mock.patch.object(cal, 'load_cases', return_value=self.CASES), mock.patch.object(ev, 'judge_prompt', return_value=FakePrompt()):
            return cal.calibrate(split, ask=lambda p: {'critique': 'c', 'should_call_answer': answers.get(json.loads(p)['latest'])})

    def test_how_many_yes_and_no_cases_the_judge_got_right(self):
        rows, summary = self.run_split('dev', {'a': 'yes', 'b': 'no', 'c': 'no'})
        self.assertEqual([(r['id'], r['agree']) for r in rows], [('d1', True), ('d2', False), ('d3', True)])
        self.assertEqual((summary['yes_right'], summary['labelled_yes'], summary['no_right'], summary['labelled_no']), (1, 2, 1, 1))
        self.assertEqual((summary['tpr'], summary['tnr'], summary['undecided'], summary['prompt']), (0.5, 1.0, 0, 'v7'))

    def test_the_examples_shown_to_the_judge_are_never_scored(self):
        rows, _ = self.run_split('all', {})
        self.assertEqual([r['id'] for r in rows], ['d1', 'd2', 'd3', 't1'])
        self.assertEqual([r['id'] for r in self.run_split('test', {})[0]], ['t1'])

    def test_a_case_the_judge_could_not_answer_is_not_agreement(self):
        _, summary = self.run_split('test', {})
        self.assertEqual((summary['undecided'], summary['tnr'], summary['tpr']), (1, 0.0, None))

    def test_a_stopped_run_keeps_what_was_answered_and_resume_asks_only_the_rest(self):
        asked, broken = [], [True]

        def ask(prompt):
            latest = json.loads(prompt)['latest']
            if latest == 'b' and broken[0]:
                raise TimeoutError()
            asked.append(latest)
            return {'critique': 'c', 'should_call_answer': 'yes'}

        with tempfile.TemporaryDirectory() as folder, mock.patch.object(cal, 'HERE', Path(folder)), mock.patch.object(cal, 'load_cases', return_value=self.CASES), \
                mock.patch.object(ev, 'judge_prompt', return_value=FakePrompt()), mock.patch.object(ev.eval_core, '_ask', ask), mock.patch.object(ev.time, 'sleep'):
            saved_file = Path(folder) / 'answer_call_calibration_dev.json'
            out = io.StringIO()
            with redirect_stdout(out):
                cal.main(['--split', 'dev'])
            self.assertIn('--resume', out.getvalue())  # it says how to carry on
            self.assertEqual([r['id'] for r in json.loads(saved_file.read_text(encoding='utf-8'))['rows']], ['d1'])
            broken[0] = False
            asked.clear()
            with redirect_stdout(io.StringIO()):
                cal.main(['--split', 'dev', '--resume'])
            self.assertEqual(asked, ['b', 'c'])
            self.assertEqual([r['id'] for r in json.loads(saved_file.read_text(encoding='utf-8'))['rows']], ['d1', 'd2', 'd3'])

    def test_saved_answers_from_another_prompt_version_judge_or_case_are_not_reused(self):
        row = {'id': 'd1', 'latest': 'a', 'label': 'yes', 'judge': 'yes'}
        good = {'prompt': 'v7', 'judge_model': ev.eval_core.MODEL}
        for summary, saved_row, counts in ((good, row, True), ({**good, 'prompt': 'v6'}, row, False), ({**good, 'judge_model': 'other'}, row, False),
                                           (good, {**row, 'judge': None}, False), (good, {**row, 'latest': 'changed'}, False), (good, {**row, 'label': 'no'}, False),
                                           (good, {**row, 'id': 'gone'}, False)):
            with tempfile.TemporaryDirectory() as folder, mock.patch.object(cal, 'HERE', Path(folder)), mock.patch.object(cal, 'load_cases', return_value=self.CASES), \
                    mock.patch.object(ev, 'judge_prompt', return_value=FakePrompt()):
                (Path(folder) / 'answer_call_calibration_dev.json').write_text(json.dumps({'summary': summary, 'rows': [saved_row]}), encoding='utf-8')
                self.assertEqual(bool(cal.saved_answers('dev')), counts, (summary, saved_row))


class Cases(unittest.TestCase):
    """The labelled cases the judge is calibrated on (answer_call_cases.json) and the prompt they are kept apart from."""

    def setUp(self):
        self.cases = cal.load_cases()
        self.prompt = (HERE / 'prompts' / 'answer-call-judge.md').read_text(encoding='utf-8')

    def test_cases_are_well_formed(self):
        ids = [c['id'] for c in self.cases]
        self.assertEqual(len(ids), len(set(ids)))
        for c in self.cases:
            self.assertIn(c['split'], ('train', 'dev', 'test'), c['id'])
            self.assertIn(c['label'], ('yes', 'no'), c['id'])
            self.assertIn(c['trigger'], ('person_message', 'person_answer'), c['id'])
            self.assertIsInstance(c['borderline'], bool, c['id'])
            start = 'Person: ' if c['trigger'] == 'person_message' else 'Person answered: '
            self.assertTrue(c['memory'].endswith(start + c['latest']), c['id'])  # the memory ends with what the person said last
            if c['borderline']:
                self.assertTrue(c['note'].strip(), c['id'] + ' is borderline: say how it can be read both ways')

    def test_no_conversation_is_used_twice(self):
        seen = [(c['memory'], c['latest']) for c in self.cases]
        self.assertEqual(len(seen), len(set(seen)))

    def test_the_examples_in_the_prompt_are_the_train_split_and_nothing_else(self):
        for c in self.cases:
            block = f'CONVERSATION:\n{c["memory"]}\nLATEST ({c["trigger"]}): {c["latest"]}\n'
            if c['split'] == 'train':
                self.assertIn(block + 'Critique: ', self.prompt, c['id'])
                self.assertEqual(self.prompt.split(block, 1)[1].split('\nAnswer: ', 1)[1].split('\n', 1)[0], c['label'], c['id'])
            else:
                self.assertNotIn(f'LATEST ({c["trigger"]}): {c["latest"]}\n', self.prompt, f'{c["id"]} is in the prompt but is scored')
        shown = self.prompt.count('LATEST (') - 1  # the last one is the placeholder line
        self.assertEqual(shown, sum(c['split'] == 'train' for c in self.cases))

    def test_no_scored_sentence_is_quoted_anywhere_in_the_prompt(self):
        """Nor as an illustration inside the rules: a judge shown the sentence would flatter itself."""
        for c in self.cases:
            if c['split'] != 'train' and len(c['latest']) > 12:
                self.assertNotIn(c['latest'].lower().rstrip('?!. '), self.prompt.lower(), c['id'])

    def test_dev_and_test_have_enough_of_both_labels(self):
        for split in ('dev', 'test'):
            for label in ('yes', 'no'):
                clear = [c for c in self.cases if c['split'] == split and c['label'] == label and not c['borderline']]
                self.assertGreaterEqual(len(clear), 10, (split, label))

    def test_the_prompt_has_the_placeholders_and_asks_for_the_answer_the_code_reads(self):
        for text in ('{{memory}}', '{{latest}}', '{{trigger}}', '"should_call_answer"'):
            self.assertIn(text, self.prompt)


if __name__ == '__main__':
    unittest.main()
