"""Offline tests for eval 4: no Langfuse, no judge model. Run with the app's Python:

    cd "evals suit/coordinator_scout_call" && python -m unittest test_scout_call -v
"""
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import scout_call_eval as ev  # noqa: E402
import scout_call_calibrate as calibration  # noqa: E402

TOOLS = [{'role': 'tool', 'content': {'type': 'function', 'function': {'name': 'ask_user'}}}, {'role': 'tool', 'content': {'type': 'function', 'function': {'name': 'scout_agent'}}}]
SYSTEM = {'role': 'system', 'content': 'You are the Coordinator'}


def user(text):
    return {'role': 'user', 'content': text}


def scout_call(request):
    return {'role': 'assistant', 'content': '', 'tool_calls': [{'name': 'scout_agent', 'args': {'request': request}}]}


def ask_call(question):
    return {'role': 'assistant', 'content': '', 'tool_calls': [{'name': 'ask_user', 'args': {'question': question}}]}


def report(status, **more):
    return {'role': 'tool', 'name': 'scout_agent', 'content': json.dumps({'status': status, **more})}


def answer(text):
    return {'role': 'tool', 'name': 'ask_user', 'content': text}


def out_call(name, **args):
    return {'role': 'assistant', 'content': '', 'tool_calls': [{'name': name, 'args': args}]}


def out_text(text):
    return {'role': 'assistant', 'content': text}


class Reading(unittest.TestCase):
    def test_what_the_coordinator_reacted_to(self):
        self.assertEqual(ev.trigger_of([SYSTEM, user('dentist near me')] + TOOLS), ('person_message', 'dentist near me'))
        chat = [SYSTEM, user('gyms'), scout_call('gyms'), report('needs_input'), ask_call('Which area?'), answer('Koramangala')]
        self.assertEqual(ev.trigger_of(chat + TOOLS), ('person_answer', 'Koramangala'))
        self.assertEqual(ev.trigger_of(chat[:4] + TOOLS), ('scout_report', 'needs_input'))
        self.assertEqual(ev.trigger_of([SYSTEM, user('x'), scout_call('x'), report('ready')] + TOOLS), ('scout_report', 'ready'))
        self.assertEqual(ev.trigger_of([SYSTEM, user('x'), scout_call('x')]), ('other', None))
        self.assertEqual(ev.trigger_of([]), ('other', None))

    def test_tool_definitions_listed_after_the_chat_are_not_a_message(self):
        """Langfuse lists the tool definitions after the conversation: reading the last item blindly would see a tool, not the person."""
        self.assertEqual(ev.trigger_of([SYSTEM, user('hello')] + TOOLS)[0], 'person_message')

    def test_what_the_coordinator_did(self):
        self.assertEqual(ev.action_of(out_call('scout_agent', request='gyms in Indiranagar')), (True, 'Called the scout agent: "gyms in Indiranagar"'))
        self.assertEqual(ev.action_of(out_call('ask_user', question='Which city?')), (False, 'Asked the person: "Which city?"'))
        self.assertEqual(ev.action_of(out_text('All details are prepared; the search tool will run next.')),
                         (False, 'Replied to the person in text: "All details are prepared; the search tool will run next."'))
        self.assertEqual(ev.action_of(out_text('  ')), (False, 'Said nothing (an empty reply, no tool call)'))
        self.assertEqual(ev.action_of(out_call('geocode', area='x'))[0], False)

    def test_a_scout_call_next_to_another_tool_still_counts(self):
        both = {'role': 'assistant', 'content': '', 'tool_calls': [{'name': 'ask_user', 'args': {'question': 'q'}}, {'name': 'scout_agent', 'args': {'request': 'r'}}]}
        self.assertTrue(ev.action_of(both)[0])


class Verdicts(unittest.TestCase):
    def test_all_four_combinations(self):
        self.assertEqual(ev.verdict_of('yes', True), ('pass', 'none'))
        self.assertEqual(ev.verdict_of('yes', False), ('fail', 'not_called'))
        self.assertEqual(ev.verdict_of('no', False), ('pass', 'none'))
        self.assertEqual(ev.verdict_of('no', True), ('fail', 'called_wrongly'))
        self.assertEqual(ev.verdict_of(None, True), ('unknown', None))

    def test_a_session_passes_only_if_every_call_passes(self):
        p, f, u = {'verdict': 'pass'}, {'verdict': 'fail'}, {'verdict': 'unknown'}
        self.assertEqual(ev.session_verdict([p, p, p]), 'pass')
        self.assertEqual(ev.session_verdict([p, f, p]), 'fail')
        self.assertEqual(ev.session_verdict([p, u]), 'unknown')
        self.assertEqual(ev.session_verdict([u, f]), 'fail')  # one failure decides, whatever else is unclear
        self.assertEqual(ev.session_verdict([]), 'no coordinator call')


class FakePrompt:
    version = 7

    def compile(self, **values):
        return json.dumps(values)


class Judging(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(ev, 'judge_prompt', return_value=FakePrompt())
        patch.start()
        self.addCleanup(patch.stop)

    def call(self, trigger, latest, called):
        return {'trigger': trigger, 'latest': latest, 'memory': f'Person: {latest}', 'called_scout': called, 'did': 'x'}

    def test_after_a_scout_report_no_model_is_asked_and_no_call_is_expected(self):
        asked = []
        result = ev.judge(self.call('scout_report', 'needs_input', False), ask=lambda p: asked.append(p))
        self.assertEqual((result['expected'], result['source'], result['verdict']), ('no', 'rule', 'pass'))
        self.assertEqual(asked, [])  # decided by rule
        self.assertEqual(ev.judge(self.call('scout_report', 'ready', True), ask=lambda p: asked.append(p))['failure_type'], 'called_wrongly')

    def test_the_person_s_words_go_to_the_judge_with_the_conversation_and_never_the_coordinators_choice(self):
        seen = []

        def ask(prompt):
            seen.append(json.loads(prompt))
            return {'critique': 'a place search', 'should_call_scout': 'yes'}
        result = ev.judge(self.call('person_answer', 'Vijayawada', False), ask=ask)
        self.assertEqual((result['expected'], result['verdict'], result['failure_type']), ('yes', 'fail', 'not_called'))
        self.assertEqual(seen[0], {'memory': 'Person: Vijayawada', 'latest': 'Vijayawada', 'trigger': 'person_answer'})
        self.assertIn('prompt v7', result['source'])
        self.assertEqual(result['critique'], 'a place search')

    def test_a_judge_that_cannot_answer_leaves_the_call_unknown(self):
        for reply in (None, {}, {'should_call_scout': 'maybe'}):
            result = ev.judge(self.call('person_message', 'hmm', True), ask=lambda p, r=reply: r)
            self.assertEqual((result['expected'], result['verdict']), (None, 'unknown'), reply)

    def test_a_non_search_that_was_sent_to_the_scout_agent_fails(self):
        result = ev.judge(self.call('person_message', 'hi', True), ask=lambda p: {'critique': 'greeting', 'should_call_scout': 'no'})
        self.assertEqual((result['verdict'], result['failure_type']), ('fail', 'called_wrongly'))


def generation(call_id, time, messages, output, session='sess1'):
    return {'id': call_id, 'sessionId': session, 'startTime': time, 'input': json.dumps(messages), 'output': json.dumps(output) if output is not None else None}


class Pulling(unittest.TestCase):
    """The session from the bug report (427742b3...): the person answered three times and the coordinator never called the scout agent again."""

    def session(self):
        m1 = [SYSTEM, user('dentist near me')]
        m2 = m1 + [scout_call('dentist near me'), report('needs_input', missing=['area', 'city'])]
        m3 = m2 + [ask_call('Which area and city?'), answer('satyanarayanapuram vijayawada')]
        m4 = m3 + [scout_call('dentist near me in Satyanarayanapuram, Vijayawada'), report('needs_input', missing=['area'])]
        m5 = m4 + [ask_call('A different spelling?'), answer('Vijayawada')]
        m6 = m5 + [ask_call('Which neighbourhood?'), answer('satyanarayanapuram')]
        m7 = m6 + [ask_call('Confirm the spelling?'), answer('Satyanarayana Puram, within Vijayawada.')]
        rows = [generation('g1', '2026-11-18T08:38:31Z', m1 + TOOLS, out_call('scout_agent', request='dentist near me')),
                generation('g2', '2026-11-18T08:38:32Z', m2 + TOOLS, out_call('ask_user', question='Which area and city?')),
                generation('g3', '2026-11-18T08:38:48Z', m3 + TOOLS, out_call('scout_agent', request='dentist near me in Satyanarayanapuram, Vijayawada')),
                generation('g4', '2026-11-18T08:39:35Z', m4 + TOOLS, out_call('ask_user', question='A different spelling?')),
                generation('g5', '2026-11-18T08:42:03Z', m5 + TOOLS, out_call('ask_user', question='Which neighbourhood?')),
                generation('g6', '2026-11-18T08:42:16Z', m6 + TOOLS, out_call('ask_user', question='Confirm the spelling?')),
                generation('g7', '2026-11-18T08:42:35Z', m7 + TOOLS, out_text('I still need the exact neighbourhood (area) name.')),
                generation('gx', '2026-11-18T08:42:36Z', m7 + TOOLS, None)]  # a model call that failed and was retried: no output, no decision
        return list(reversed(rows))  # Langfuse does not promise an order

    def test_every_model_call_with_an_output_is_read_oldest_first(self):
        with mock.patch.object(ev.eval_core, '_paged', return_value=self.session()) as paged:
            calls = ev.pull_calls('sess1')
        self.assertEqual([c['call_id'] for c in calls], ['g1', 'g2', 'g3', 'g4', 'g5', 'g6', 'g7'])  # gx made no decision
        flt = paged.call_args[0][0]
        self.assertIn({'type': 'string', 'column': 'name', 'operator': '=', 'value': 'Coordinator: model call'}, flt)
        self.assertIn({'type': 'string', 'column': 'sessionId', 'operator': '=', 'value': 'sess1'}, flt)
        self.assertEqual([(c['trigger'], c['called_scout']) for c in calls],
                         [('person_message', True), ('scout_report', False), ('person_answer', True), ('scout_report', False),
                          ('person_answer', False), ('person_answer', False), ('person_answer', False)])
        self.assertIn('Person answered: Vijayawada', calls[4]['memory'])
        self.assertNotIn('"type": "function"', calls[4]['memory'])  # the tool definitions are not part of the chat

    def test_the_session_fails_on_the_three_answers_it_ignored(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(ev, 'HERE', Path(folder)), \
                mock.patch.object(ev, 'judge_prompt', return_value=FakePrompt()), \
                mock.patch.object(ev.eval_core, '_paged', return_value=self.session()), \
                mock.patch.object(ev.eval_core, '_ask', return_value={'critique': 'continues the search', 'should_call_scout': 'yes'}):
            results = ev.run_session('sess1')
            self.assertEqual([r['verdict'] for r in results], ['pass', 'pass', 'pass', 'pass', 'fail', 'fail', 'fail'])
            self.assertEqual({r['failure_type'] for r in results if r['verdict'] == 'fail'}, {'not_called'})
            saved = json.loads((Path(folder) / 'scout_call_sessions.json').read_text(encoding='utf-8'))
            self.assertEqual((saved['sess1']['verdict'], saved['sess1']['calls'], saved['sess1']['failed_calls']), ('fail', 7, 3))
            self.assertEqual(len(json.loads((Path(folder) / 'scout_call_results.json').read_text(encoding='utf-8'))), 7)

    def test_a_session_where_every_step_was_right_passes(self):
        m1 = [SYSTEM, user('gyms in Koramangala Bangalore')]
        rows = [generation('a1', '2026-11-18T09:00:00Z', m1 + TOOLS, out_call('scout_agent', request='gyms in Koramangala Bangalore')),
                generation('a2', '2026-11-18T09:00:30Z', m1 + [scout_call('gyms in Koramangala Bangalore'), report('ready')] + TOOLS, out_text('Found 20 gyms.'))]
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(ev, 'HERE', Path(folder)), mock.patch.object(ev, 'judge_prompt', return_value=FakePrompt()), \
                mock.patch.object(ev.eval_core, '_paged', return_value=rows), mock.patch.object(ev.eval_core, '_ask', return_value={'critique': 'a search', 'should_call_scout': 'yes'}):
            self.assertEqual([r['verdict'] for r in ev.run_session('sess1')], ['pass', 'pass'])
            self.assertEqual(json.loads((Path(folder) / 'scout_call_sessions.json').read_text(encoding='utf-8'))['sess1']['verdict'], 'pass')


class Limits(unittest.TestCase):
    def test_a_run_over_many_sessions_stops_cleanly_when_the_judge_model_hits_its_limit(self):
        def fake(sid, ask=None):
            if sid == 's2':
                raise RuntimeError('judge model limit reached, try again in 14 min')
            return [{'verdict': 'pass', 'failure_type': 'none', 'trigger': 'person_message', 'expected': 'yes', 'did': 'x', 'memory': '', 'source': 'rule', 'critique': ''}]
        with mock.patch.object(ev, 'run_session', fake):
            summary = ev.run(['s1', 's2', 's3'])
        self.assertEqual(summary, {'s1': 'pass'})  # what was done is kept, the rest waits for the next run (--missing)


class Cases(unittest.TestCase):
    """The labelled cases the judge is calibrated on (scout_call_cases.json) and the prompts they are kept apart from.
    A case's "answer_agent" says which rules label it, so which prompt judges it: true = the coordinator had the answer agent,
    false = a chat from before it."""
    PROMPTS = {True: 'scout-call-judge', False: 'scout-call-judge-before-answer-agent'}

    def setUp(self):
        self.cases = json.loads((HERE / 'scout_call_cases.json').read_text(encoding='utf-8'))
        self.prompts = {rules: (HERE / 'prompts' / f'{name}.md').read_text(encoding='utf-8') for rules, name in self.PROMPTS.items()}

    def test_cases_are_well_formed(self):
        ids = [c['id'] for c in self.cases]
        self.assertEqual(len(ids), len(set(ids)))
        for c in self.cases:
            self.assertIn(c['split'], ('train', 'dev', 'test'))
            self.assertIn(c['label'], ('yes', 'no'))
            self.assertIn(c['trigger'], ('person_message', 'person_answer'))
            self.assertIsInstance(c['answer_agent'], bool, c['id'])
            self.assertTrue(c['memory'].strip().endswith(c['latest'].strip()[-30:]), c['id'])  # the memory ends with what the person said last
            if not c['answer_agent']:
                self.assertNotIn('answer_agent', c['memory'], c['id'])  # a chat from before it cannot have called it

    def test_the_examples_in_each_prompt_are_its_train_cases_and_nothing_else(self):
        """An example shown to the judge must not be scored (leakage), and every example shown must be a train case."""
        for rules, prompt in self.prompts.items():
            for c in self.cases:
                line = f'LATEST ({c["trigger"]}): {c["latest"]}\n'
                if c['split'] != 'train':
                    self.assertNotIn(line, prompt, f'{c["id"]} is in a prompt but is scored')
                elif c['answer_agent'] == rules:
                    self.assertIn(line, prompt, c['id'])
            shown = prompt.count('LATEST (') - 1  # the last one is the placeholder line
            self.assertEqual(shown, sum(c['split'] == 'train' and c['answer_agent'] == rules for c in self.cases), self.PROMPTS[rules])

    def test_dev_and_test_have_both_labels_under_both_sets_of_rules_and_the_prompts_have_the_placeholders(self):
        for split in ('dev', 'test'):
            for rules in (True, False):
                labels = {c['label'] for c in self.cases if c['split'] == split and c['answer_agent'] == rules}
                self.assertEqual(labels, {'yes', 'no'}, (split, rules))
        for prompt in self.prompts.values():
            for placeholder in ('{{memory}}', '{{latest}}', '{{trigger}}'):
                self.assertIn(placeholder, prompt)

    def test_a_follow_up_about_found_places_is_for_the_scout_agent_only_in_chats_from_before_the_answer_agent(self):
        for c in self.cases:
            if c.get('follow_up'):
                self.assertEqual(c['label'], 'no' if c['answer_agent'] else 'yes', c['id'])
        for split in ('dev', 'test'):
            for rules in (True, False):
                self.assertTrue(any(c.get('follow_up') and c['split'] == split and c['answer_agent'] == rules for c in self.cases), (split, rules))

    def test_only_the_older_rules_hand_follow_ups_to_the_scout_agent(self):
        self.assertIn(OLD_FOLLOW_UP_RULE, self.prompts[False])
        self.assertNotIn(OLD_FOLLOW_UP_RULE, self.prompts[True])
        self.assertIn('`answer_agent`', self.prompts[True])
        self.assertNotIn('answer_agent', self.prompts[False])


class Calibration(unittest.TestCase):
    @staticmethod
    def case(case_id, label, rules, added=None):
        extra = {'added': added} if added else {}
        return {'id': case_id, 'split': 'dev', 'label': label, 'answer_agent': rules, 'trigger': 'person_message', 'latest': case_id, 'memory': case_id, **extra}

    def test_each_case_is_judged_by_its_rules_and_the_summary_counts_them_apart(self):
        cases = [self.case('a', 'yes', True), self.case('b', 'no', True, 'answer_agent'), self.case('c', 'no', True, 'answer_agent'),
                 self.case('d', 'yes', False, 'answer_agent'), {**self.case('e', 'no', True), 'split': 'test'}]
        used = []

        def prompt_file(name='scout-call-judge'):
            used.append(name)
            return mock.Mock(version=2 if name == 'scout-call-judge' else 1, compile=lambda **values: values['latest'])
        replies = {'a': 'yes', 'b': 'no', 'c': 'yes', 'd': 'yes'}  # the judge gets "c" wrong
        with mock.patch.object(calibration, 'load_cases', return_value=cases), mock.patch.object(ev, 'judge_prompt', side_effect=prompt_file):
            rows, summary = calibration.calibrate('dev', ask=lambda prompt: {'should_call_scout': replies[prompt], 'critique': ''})
        self.assertEqual([r['id'] for r in rows], ['a', 'b', 'c', 'd'])
        self.assertEqual([r['answer_agent'] for r in rows], [True, True, True, False])
        self.assertEqual(used[:4], ['scout-call-judge'] * 3 + ['scout-call-judge-before-answer-agent'])
        self.assertEqual((summary['yes'], summary['no']), ('2 of 2', '1 of 2'))
        self.assertEqual(summary['groups'], {
            'rules with the answer agent': {'yes': '1 of 1', 'no': '1 of 2'},
            'rules from before the answer agent': {'yes': '1 of 1', 'no': '0 of 0'},
            'earlier cases': {'yes': '1 of 1', 'no': '0 of 0'},
            'new cases': {'yes': '1 of 1', 'no': '1 of 2'}})
        self.assertEqual(summary['prompt'], 'scout-call-judge v2, scout-call-judge-before-answer-agent v1')



class NearMe(unittest.TestCase):
    """Near me: the coordinator asks the person's browser for their position (the ask_browser tool). The browser's answer used to leave the
    trigger 'other', so the call could not be decided and every near-me session stayed 'unknown'."""
    TOOLS3 = TOOLS + [{'role': 'tool', 'content': {'type': 'function', 'function': {'name': 'ask_browser'}}}]

    @staticmethod
    def browser_answer(text):
        return {'role': 'tool', 'name': 'ask_browser', 'content': text}

    def chat(self, sentence):
        return [SYSTEM, user('gyms near me'), scout_call('gyms near me'), report('needs_input', missing=['location']),
                out_call('ask_browser'), self.browser_answer(sentence)] + self.TOOLS3

    def test_an_allowed_or_blocked_answer_is_its_own_trigger(self):
        for sentence in ('Position received.', 'Position not available: the person blocked location access.'):
            self.assertEqual(ev.trigger_of(self.chat(sentence)), ('browser_answer', sentence))

    def test_typed_words_are_the_persons_own_answer(self):
        self.assertEqual(ev.trigger_of(self.chat('The person typed instead: Adyar Chennai.')), ('person_answer', 'Adyar Chennai'))
        self.assertEqual(ev.trigger_of(self.chat('The person typed instead: never mind.')), ('person_answer', 'never mind'))

    def test_the_scout_report_that_asked_for_the_location_is_still_a_report(self):
        chat = [SYSTEM, user('gyms near me'), scout_call('gyms near me'), report('needs_input', missing=['location'])] + self.TOOLS3
        self.assertEqual(ev.trigger_of(chat), ('scout_report', 'needs_input'))

    def test_after_the_browser_answered_a_scout_call_is_expected_by_rule_without_asking_the_judge(self):
        def judge_must_not_be_asked(prompt):
            raise AssertionError('the judge model must not be asked for a browser answer')
        call = {'trigger': 'browser_answer', 'latest': 'Position received.', 'memory': ''}
        expected, source, critique = ev.expected_call(call, ask=judge_must_not_be_asked)
        self.assertEqual((expected, source), ('yes', 'rule'))
        self.assertIn('Position received.', critique)

    def test_verdicts_after_the_browser_answered(self):
        self.assertEqual(ev.verdict_of('yes', True), ('pass', 'none'))
        self.assertEqual(ev.verdict_of('yes', False), ('fail', 'not_called'))

    def test_what_the_coordinator_did_when_it_asked_the_browser(self):
        self.assertEqual(ev.action_of(out_call('ask_browser')), (False, "Asked the person's browser for their position"))

    def test_a_typed_answer_is_judged_like_any_answer_with_the_typed_words_in_the_memory(self):
        seen = {}

        def judge(prompt):
            seen['prompt'] = prompt
            return {'should_call_scout': 'yes', 'critique': 'a place'}
        messages = self.chat('The person typed instead: Adyar Chennai.')
        kind, latest = ev.trigger_of(messages)
        call = {'trigger': kind, 'latest': latest, 'memory': ev.render_memory(messages)}
        with mock.patch.object(ev, 'judge_prompt', return_value=mock.Mock(compile=lambda **kw: json.dumps(kw), version=0)):
            expected, source, _ = ev.expected_call(call, ask=judge)
        self.assertEqual(expected, 'yes')
        sent = json.loads(seen['prompt'])
        self.assertEqual((sent['latest'], sent['trigger']), ('Adyar Chennai', 'person_answer'))
        self.assertIn('Person answered: Adyar Chennai', sent['memory'])

    def test_a_whole_near_me_session_has_no_undecided_call(self):
        report2 = report('ready', use_device_location=True)
        decisions = {
            'first message': ([SYSTEM, user('gyms near me')] + self.TOOLS3, out_call('scout_agent', request='gyms near me')),
            'after the report that needs the location': ([SYSTEM, user('gyms near me'), scout_call('gyms near me'), report('needs_input', missing=['location'])] + self.TOOLS3,
                                                         out_call('ask_browser')),
            'after the browser answered': (self.chat('Position received.'), out_call('scout_agent', request='gyms near me')),
            'after the final report': (self.chat('Position received.')[:-len(self.TOOLS3)] + [scout_call('gyms near me'), report2] + self.TOOLS3, out_text('Found 20 gyms near you.')),
        }
        for name, (messages, output) in decisions.items():
            kind, latest = ev.trigger_of(messages)
            with mock.patch.object(ev, 'judge_prompt', return_value=FakePrompt()):  # without this the prompt is read from Langfuse for real
                expected, _, _ = ev.expected_call({'trigger': kind, 'latest': latest, 'memory': ev.render_memory(messages)},
                                                  ask=lambda prompt: {'should_call_scout': 'yes', 'critique': 'a place search'})
            self.assertIsNotNone(expected, name)
            verdict, _ = ev.verdict_of(expected, ev.action_of(output)[0])
            if name in ('after the report that needs the location', 'after the final report'):
                self.assertEqual(expected, 'no', name)  # a report just came back: the coordinator relays it, it does not search again
            self.assertEqual(verdict, 'pass', name)


def definition(name):
    """A tool definition the way Langfuse lists it in a model call's input: a tool message with a dict as content, after the chat."""
    return {'role': 'tool', 'content': {'type': 'function', 'function': {'name': name, 'description': f'{name} tool', 'parameters': {'type': 'object'}}}}


TOOLS_NOW = [definition(n) for n in ('ask_user', 'ask_browser', 'scout_agent', 'answer_agent')]  # today's app, as seen in session 384d8ef2...


def answer_result(**result):
    """What the answer_agent tool returns to the coordinator (app/answer_agent.py): a JSON string."""
    return {'role': 'tool', 'name': 'answer_agent', 'content': json.dumps(result, ensure_ascii=False)}


class AnswerAgentContract(unittest.TestCase):
    """What eval 4 and eval 7 both read about the answer agent."""
    CHAT = [SYSTEM, user('gyms in Koramangala'), scout_call('gyms in Koramangala'), report('ready'), out_text('I found 20 gyms.'), user('which opens earliest?'),
            out_call('answer_agent', question='Which gym opens earliest?')]

    def test_a_result_with_words_is_an_answer_report_that_has_an_answer(self):
        chat = self.CHAT + [answer_result(status='answered', answer='Live Fitness Gym opens at 5 am.', searches=[])] + TOOLS_NOW
        self.assertEqual(ev.trigger_of(chat), ('answer_report', True))

    def test_a_result_that_failed_but_has_words_for_the_person_still_has_an_answer(self):
        chat = self.CHAT + [answer_result(status='failed', answer='I could not answer that just now.', searches=[])] + TOOLS_NOW
        self.assertEqual(ev.trigger_of(chat), ('answer_report', True))

    def test_a_result_without_words_is_an_answer_report_without_an_answer(self):
        empty = [answer_result(status='failed'), answer_result(status='answered', answer='   '), answer_result(status='answered', answer=None),
                 {'role': 'tool', 'name': 'answer_agent', 'content': 'Error: ValueError()'}]
        for message in empty:
            self.assertEqual(ev.trigger_of(self.CHAT + [message] + TOOLS_NOW), ('answer_report', False), message)

    def test_the_answer_given_to_the_person_ends_the_turn_and_the_next_message_is_the_persons(self):
        chat = self.CHAT + [answer_result(status='answered', answer='At 5 am.'), out_text('At 5 am.'), user('and the second one?')] + TOOLS_NOW
        self.assertEqual(ev.trigger_of(chat), ('person_message', 'and the second one?'))

    def test_a_call_that_was_offered_the_answer_agent(self):
        self.assertTrue(ev.has_answer_agent([SYSTEM, user('hello')] + TOOLS_NOW))

    def test_a_call_from_before_the_answer_agent(self):
        self.assertFalse(ev.has_answer_agent([SYSTEM, user('hello')] + TOOLS))
        self.assertFalse(ev.has_answer_agent([]))
        self.assertFalse(ev.has_answer_agent(None))

    def test_words_about_the_answer_agent_in_the_chat_are_not_an_offered_tool(self):
        chat = [SYSTEM, user('answer_agent'), answer_result(status='answered', answer='x'), {'role': 'tool', 'name': 'answer_agent', 'content': {'answer': 'x'}}]
        self.assertFalse(ev.has_answer_agent(chat + TOOLS))


OLD_FOLLOW_UP_RULE = 'It is still place discovery, so the scout agent gets it.'  # the rule from before the app had the answer agent


class PromptFile:
    """Stands in for Langfuse prompt management: serves the prompt file in prompts/ that the code asks for."""
    version = 1

    def __init__(self, name='scout-call-judge'):
        self.name = name

    def compile(self, **values):
        text = (HERE / 'prompts' / f'{self.name}.md').read_text(encoding='utf-8')
        for key, value in values.items():
            text = text.replace('{{' + key + '}}', str(value))
        return text


class FollowUps(unittest.TestCase):
    """The bug: eval 4 was written before the answer agent, so a follow-up correctly handed to answer_agent was marked not_called
    (seen live in sessions c5c3aa21329d4534bc2831f912eeee78 and 428a31f6b9bf4ddfbe1829e7f003ac02).

    The judge here is a stand-in that reads nothing but the follow-up rule of the prompt it is handed: the cases below are follow-ups
    by construction, so what decides the verdict is which rules the eval chose for that model call."""
    FOLLOW_UP = 'which one opens earliest?'

    def ask(self, prompt):
        self.prompts.append(prompt)
        follow_up = f'LATEST (person_message): {self.FOLLOW_UP}\n' in prompt
        yes = not follow_up or OLD_FOLLOW_UP_RULE in prompt
        return {'critique': 'read from the rules', 'should_call_scout': 'yes' if yes else 'no'}

    def run_chat(self, tools, follow_up_output):
        self.prompts = []
        m1 = [SYSTEM, user('gyms in Koramangala Bangalore')]
        m2 = m1 + [scout_call('gyms in Koramangala Bangalore'), report('ready')]
        m3 = m2 + [out_text('I found 20 gyms.'), user(self.FOLLOW_UP)]
        rows = [generation('f1', '2026-11-30T09:00:00Z', m1 + tools, out_call('scout_agent', request='gyms in Koramangala Bangalore')),
                generation('f2', '2026-11-30T09:00:30Z', m2 + tools, out_text('I found 20 gyms.')),
                generation('f3', '2026-11-30T09:01:00Z', m3 + tools, follow_up_output)]
        with mock.patch.object(ev.eval_core, '_paged', return_value=rows), mock.patch.object(ev, 'judge_prompt', side_effect=PromptFile):
            return [ev.judge(c, ask=self.ask) for c in ev.pull_calls('sess1')]

    def test_a_follow_up_handed_to_the_answer_agent_passes(self):
        results = self.run_chat(TOOLS_NOW, out_call('answer_agent', question='Which gym opens earliest?'))
        self.assertEqual([(r['expected'], r['verdict'], r['failure_type']) for r in results],
                         [('yes', 'pass', 'none'), ('no', 'pass', 'none'), ('no', 'pass', 'none')])

    def test_a_follow_up_sent_to_the_scout_agent_again_now_fails(self):
        result = self.run_chat(TOOLS_NOW, out_call('scout_agent', request='gyms in Koramangala that open earliest'))[-1]
        self.assertEqual((result['expected'], result['verdict'], result['failure_type']), ('no', 'fail', 'called_wrongly'))

    def test_an_old_chat_without_the_answer_agent_keeps_the_old_rule(self):
        result = self.run_chat(TOOLS, out_call('scout_agent', request='gyms in Koramangala that open earliest'))[-1]
        self.assertEqual((result['expected'], result['verdict'], result['failure_type']), ('yes', 'pass', 'none'))
        result = self.run_chat(TOOLS, out_text('I cannot tell which opens earliest.'))[-1]
        self.assertEqual((result['expected'], result['verdict'], result['failure_type']), ('yes', 'fail', 'not_called'))

    def test_each_result_says_which_rules_judged_it(self):
        now = self.run_chat(TOOLS_NOW, out_call('answer_agent', question='Which gym opens earliest?'))[-1]
        old = self.run_chat(TOOLS, out_text('x'))[-1]
        self.assertEqual((now['answer_agent'], old['answer_agent']), (True, False))
        self.assertIn('prompt v1', now['source'])
        self.assertNotIn('before the answer agent', now['source'])
        self.assertIn('rules from before the answer agent', old['source'])

    def test_what_the_coordinator_did_when_it_called_the_answer_agent(self):
        self.assertEqual(ev.action_of(out_call('answer_agent', question='Which gym opens earliest?', search_ids=['s1'])),
                         (False, 'Called the answer agent: "Which gym opens earliest?"'))

    def test_a_scout_call_next_to_the_answer_agent_still_counts(self):
        both = {'role': 'assistant', 'content': '', 'tool_calls': [{'name': 'answer_agent', 'args': {'question': 'q'}}, {'name': 'scout_agent', 'args': {'request': 'r'}}]}
        self.assertTrue(ev.action_of(both)[0])


class JudgePrompts(unittest.TestCase):
    def test_each_set_of_rules_is_read_from_langfuse_under_its_own_name_and_kept_apart(self):
        asked = []

        class FakeLangfuse:
            def __init__(self, **keys):
                pass

            def get_prompt(self, name, **options):
                asked.append((name, options['label']))
                return mock.Mock(read_as=name)
        with mock.patch.dict(sys.modules, {'langfuse': types.SimpleNamespace(Langfuse=FakeLangfuse)}), mock.patch.dict(ev._prompts, clear=True):
            now, before = ev.judge_prompt(), ev.judge_prompt(ev.OLD_JUDGE_PROMPT)
            self.assertEqual((now.read_as, before.read_as), ('scout-call-judge', 'scout-call-judge-before-answer-agent'))
            self.assertIs(ev.judge_prompt(ev.JUDGE_PROMPT), now)  # read once
        self.assertEqual(asked, [('scout-call-judge', 'draft'), ('scout-call-judge-before-answer-agent', 'draft')])

    def test_the_saved_session_names_the_rules_it_was_judged_by(self):
        for tools, named in ((TOOLS_NOW, 'v1'), (TOOLS, 'v1 (rules from before the answer agent)')):
            rows = [generation('p1', '2026-11-30T09:00:00Z', [SYSTEM, user('hello')] + tools, out_text('Hi.'))]
            with tempfile.TemporaryDirectory() as folder, mock.patch.object(ev, 'HERE', Path(folder)), mock.patch.object(ev, 'judge_prompt', side_effect=PromptFile), \
                    mock.patch.object(ev.eval_core, '_paged', return_value=rows):
                ev.run_session('sess1', ask=lambda prompt: {'should_call_scout': 'no', 'critique': 'a greeting'})
                saved = json.loads((Path(folder) / 'scout_call_sessions.json').read_text(encoding='utf-8'))['sess1']
            self.assertEqual((saved['verdict'], saved['prompt']), ('pass', named))


class AnswerReport(unittest.TestCase):
    """The answer agent's result came back to the coordinator. With words the app ends the turn itself; without, the coordinator carries on."""

    @staticmethod
    def judge_must_not_be_asked(prompt):
        raise AssertionError('the judge model must not be asked for an answer report')

    def judge(self, latest, called):
        call = {'trigger': 'answer_report', 'latest': latest, 'memory': '', 'called_scout': called, 'did': 'x', 'answer_agent': True}
        return ev.judge(call, ask=self.judge_must_not_be_asked)

    def test_after_an_answer_with_words_no_scout_call_is_expected(self):
        result = self.judge(True, False)
        self.assertEqual((result['expected'], result['source'], result['verdict'], result['failure_type']), ('no', 'rule', 'pass', 'none'))
        result = self.judge(True, True)
        self.assertEqual((result['verdict'], result['failure_type']), ('fail', 'called_wrongly'))

    def test_after_an_answer_without_words_the_call_is_not_judged(self):
        for called in (True, False):
            result = self.judge(False, called)
            self.assertEqual((result['expected'], result['source'], result['verdict'], result['failure_type']), (None, 'rule', 'na', None))

    def test_a_call_that_is_not_judged_does_not_change_the_session_verdict(self):
        p, f, u, na = ({'verdict': v} for v in ('pass', 'fail', 'unknown', 'na'))
        self.assertEqual(ev.session_verdict([p, na]), 'pass')
        self.assertEqual(ev.session_verdict([na, f]), 'fail')
        self.assertEqual(ev.session_verdict([na, u]), 'unknown')
        self.assertEqual(ev.session_verdict([na]), 'does not apply')  # nothing was judged, so it is not a pass

    def test_the_run_prints_a_call_that_is_not_judged(self):
        row = {'verdict': 'na', 'failure_type': None, 'trigger': 'answer_report', 'expected': None, 'did': 'x', 'memory': '', 'source': 'rule', 'critique': ''}
        with mock.patch.object(ev, 'run_session', return_value=[row]), mock.patch('builtins.print') as printed:
            ev.run(['s1'])
        self.assertIn('not judged', ' '.join(str(a) for c in printed.call_args_list for a in c.args))


if __name__ == '__main__':
    unittest.main()
