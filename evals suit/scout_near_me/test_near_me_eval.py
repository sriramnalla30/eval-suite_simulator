"""Offline tests for eval 5: no Langfuse, no judge model. Run with the app's Python:

    cd "evals suit/scout_near_me" && python -m unittest test_near_me_eval -v
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import near_me_eval as ev  # noqa: E402
import near_me_calibrate as cal  # noqa: E402


class Prompt:
    """Stands in for the Langfuse prompt object."""
    version, is_fallback = 3, False

    def compile(self, **values):
        return 'PROMPT ' + values['memory']


def says(answer, seen=None):
    def ask(prompt):
        if seen is not None:
            seen.append(prompt)
        return {'critique': 'because', 'near_me': answer}
    return ask


def never(prompt):
    raise AssertionError('the judge model must not be asked')


def report(status='needs_input', missing=(), device=False, business='gyms', area=None, **more):
    return {'status': status, 'business_type': business, 'area': area, 'city': None, 'missing': list(missing), 'use_device_location': device, **more}


LOCATION = report(missing=['location'])
AREA_CITY = report(missing=['area', 'city'], question='Which area and city?')
READY = report('ready', area='Indiranagar')


def a_call(scout_report, memory='Person: gyms near me', time='2026-11-28T10:00:00Z', oid='o1'):
    return {'observation_id': oid, 'session_id': 's-near-me', 'time': time, 'request': 'gyms near me', 'memory': memory, 'report': scout_report}


class WithPrompt(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(ev, 'judge_prompt', return_value=Prompt())
        patch.start()
        self.addCleanup(patch.stop)

    def verdict(self, answer, scout_report, **more):
        row = ev.judge(a_call(scout_report, **more), says(answer))
        return row['verdict'], row['failure_type']


class Comparing(WithPrompt):
    def test_near_me_and_the_scout_asks_for_the_location(self):
        self.assertEqual(self.verdict('yes', LOCATION), ('pass', 'none'))

    def test_near_me_and_the_scout_searches_around_the_device(self):
        self.assertEqual(self.verdict('yes', report('ready', device=True)), ('pass', 'none'))

    def test_near_me_but_the_scout_asks_for_area_and_city(self):
        self.assertEqual(self.verdict('yes', AREA_CITY), ('fail', 'missed_near_me'))

    def test_near_me_but_the_scout_searches_a_place(self):
        self.assertEqual(self.verdict('yes', READY), ('fail', 'missed_near_me'))

    def test_named_place_and_the_normal_path(self):
        self.assertEqual(self.verdict('no', READY), ('pass', 'none'))
        self.assertEqual(self.verdict('no', AREA_CITY), ('pass', 'none'))

    def test_named_place_but_the_scout_asks_for_the_location(self):
        self.assertEqual(self.verdict('no', LOCATION), ('fail', 'false_near_me'))
        self.assertEqual(self.verdict('no', report('ready', device=True)), ('fail', 'false_near_me'))

    def test_near_me_with_no_kind_of_place_may_ask_for_the_kind_first(self):
        """The app asks for the kind of place before the location (scout_agent._near_me), so this report is not a missed near me."""
        self.assertEqual(self.verdict('yes', report(missing=['business_type'], business=None)), ('pass', 'none'))
        self.assertEqual(self.verdict('yes', report(missing=['business_type', 'area'], business=None)), ('fail', 'missed_near_me'))

    def test_the_answer_of_the_judge_is_kept_with_the_result(self):
        row = ev.judge(a_call(LOCATION), says('yes'))
        self.assertEqual((row['near_me'], row['critique'], row['prompt'], row['scout_near_me']), ('yes', 'because', 'v3', True))

    def test_the_judge_reads_only_the_persons_side(self):
        seen = []
        ev.judge(a_call(LOCATION, memory='Person: cafes close by'), says('yes', seen))
        self.assertEqual(seen, ['PROMPT Person: cafes close by'])


class WhenThereIsNothingToCompare(WithPrompt):
    def check(self, scout_report, expected, **more):
        row = ev.judge(a_call(scout_report, **more), never)
        self.assertEqual((row['verdict'], row['failure_type'], row['near_me']), (expected, None, None))
        self.assertTrue(row['why'])

    def test_no_report(self):
        self.check(None, 'unknown')

    def test_the_scout_failed_before_deciding(self):
        self.check({'status': 'failed', 'problem': 'the model is rate-limited'}, 'unknown')

    def test_a_chat_from_before_the_app_had_near_me(self):
        old = {'status': 'needs_input', 'business_type': 'dentists', 'area': None, 'city': None, 'missing': ['area', 'city'], 'question': 'Which area?'}
        self.check(old, 'na')

    def test_no_saved_conversation(self):
        self.check(LOCATION, 'unknown', memory=None)

    def test_a_search_around_the_device_that_failed_is_still_judged(self):
        self.assertEqual(self.verdict('yes', report('failed', device=True)), ('pass', 'none'))

    def test_a_judge_answer_that_is_neither_yes_nor_no(self):
        row = ev.judge(a_call(LOCATION), says('maybe'))
        self.assertEqual((row['verdict'], row['failure_type']), ('unknown', None))


def browser_call(conversation, oid='c1'):
    """A raw coordinator model call from Langfuse whose input holds this conversation."""
    return {'id': oid, 'input': json.dumps(conversation)}


def browser_answered_in_the_first_request(sentence):
    return [browser_call([{'role': 'user', 'content': 'gyms near me'}, {'role': 'tool', 'name': 'ask_browser', 'content': sentence}])]


FIRST = 'Person: gyms near me'
ANSWERED = FIRST + '\nCoordinator asked the person: "Which area?"\nPerson answered: Adyar'
SECOND = ANSWERED + '\nPerson: cafes near me'


class Session(WithPrompt):
    def run_session(self, calls, answer='yes', coordinator=(), saved_before=()):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ev, 'HERE', Path(tmp)):
            (Path(tmp) / 'near_me_results.json').write_text(json.dumps(list(saved_before)), 'utf-8')
            with mock.patch.object(ev.eval_core, 'pull_calls', return_value=calls), mock.patch.object(ev, 'pull_coordinator', return_value=list(coordinator)):
                results = ev.run_session('s-near-me', says(answer) if answer else never)
            saved = json.loads((Path(tmp) / 'near_me_results.json').read_text('utf-8'))
            sessions = json.loads((Path(tmp) / 'near_me_sessions.json').read_text('utf-8'))
        return results, saved, sessions['s-near-me']

    def test_verdict_of_a_session(self):
        ok, bad, unsure, skip = ({'verdict': v} for v in ('pass', 'fail', 'unknown', 'na'))
        self.assertEqual(ev.session_verdict([ok, ok]), 'pass')
        self.assertEqual(ev.session_verdict([ok, skip]), 'pass')
        self.assertEqual(ev.session_verdict([ok, bad, unsure]), 'fail')
        self.assertEqual(ev.session_verdict([ok, unsure]), 'unknown')
        self.assertEqual(ev.session_verdict([skip, skip]), 'does not apply')
        self.assertEqual(ev.session_verdict([]), 'no scout call')

    def test_the_first_scout_call_of_every_message_is_judged(self):
        calls = [a_call(LOCATION, memory=SECOND, time='2026-11-28T10:09:00Z', oid='second-request'),
                 a_call(AREA_CITY, memory=ANSWERED, time='2026-11-28T10:05:00Z', oid='after-the-answer'),
                 a_call(LOCATION, memory=FIRST, time='2026-11-28T10:00:00Z', oid='first-request')]
        results, _, session = self.run_session(calls)
        self.assertEqual([(r['observation_id'], r['request_no'], r['verdict']) for r in results], [('first-request', 1, 'pass'), ('second-request', 2, 'pass')])
        self.assertEqual((session['verdict'], session['calls']), ('pass', 2))

    def test_a_later_near_me_message_that_misses_the_path_fails_the_session(self):
        calls = [a_call(LOCATION, memory=FIRST, oid='a'), a_call(AREA_CITY, memory=SECOND, time='2026-11-28T10:09:00Z', oid='b')]
        results, _, session = self.run_session(calls, coordinator=browser_answered_in_the_first_request('Position received.'))
        self.assertEqual([r['verdict'] for r in results], ['pass', 'fail'])
        self.assertEqual(session['verdict'], 'fail')

    def test_after_the_position_was_refused_asking_in_words_is_not_a_failure(self):
        """The app does not ask the browser again for a while after a block or a typed answer: it asks for area and city."""
        calls = [a_call(LOCATION, memory=FIRST, oid='a'), a_call(AREA_CITY, memory=SECOND, time='2026-11-28T10:09:00Z', oid='b')]
        for sentence in ('Position not available: the person blocked location access.', 'The person typed instead: Adyar.'):
            results, _, session = self.run_session(calls, coordinator=browser_answered_in_the_first_request(sentence))
            self.assertEqual([(r['verdict'], r['failure_type']) for r in results], [('pass', 'none'), ('na', None)])
            self.assertEqual(session['verdict'], 'pass')

    def test_a_later_call_without_a_saved_conversation_is_not_counted_as_a_new_message(self):
        calls = [a_call(LOCATION, memory=FIRST, oid='a'), a_call(AREA_CITY, memory=None, time='2026-11-28T10:09:00Z', oid='b')]
        results, _, _ = self.run_session(calls)
        self.assertEqual([r['observation_id'] for r in results], ['a'])

    def test_saving_replaces_this_session_and_keeps_the_others(self):
        before = [{'session_id': 's-near-me', 'observation_id': 'gone', 'time': '2026-11-01'}, {'session_id': 'other', 'observation_id': 'kept', 'time': '2026-11-01'}]
        _, saved, _ = self.run_session([a_call(LOCATION, memory=FIRST, oid='first')], saved_before=before)
        self.assertEqual(sorted(r['observation_id'] for r in saved), ['first', 'kept'])

    def test_a_session_that_never_called_the_scout(self):
        results, _, session = self.run_session([], answer=None)
        self.assertEqual((results, session['verdict']), ([], 'no scout call'))


class PromptAndCases(unittest.TestCase):
    def setUp(self):
        self.text = ev.PROMPT_FILE.read_text(encoding='utf-8')
        self.cases = cal.load_cases()

    def test_every_case_is_labelled_and_unique(self):
        self.assertEqual(len({c['id'] for c in self.cases}), len(self.cases))
        self.assertEqual(len({c['memory'] for c in self.cases}), len(self.cases))
        for c in self.cases:
            self.assertIn(c['label'], ('yes', 'no'), c['id'])
            self.assertIn(c['split'], ('train', 'dev', 'test'), c['id'])
            self.assertTrue(c['memory'].startswith('Person: '), c['id'])

    def test_the_examples_in_the_prompt_are_exactly_the_train_cases(self):
        train = [c for c in self.cases if c['split'] == 'train']
        for c in train:
            self.assertIn(f'CONVERSATION:\n{c["memory"]}\n', self.text, c['id'])
        self.assertEqual(self.text.count('### Example'), len(train))
        self.assertEqual(sum(c['label'] == 'yes' for c in train), sum(c['label'] == 'no' for c in train))

    def test_no_dev_or_test_sentence_is_shown_to_the_judge(self):
        for c in self.cases:
            if c['split'] != 'train':
                for line in c['memory'].splitlines():
                    said = line.split(': ', 1)[1].strip('"').lower()
                    self.assertNotIn(said, self.text.lower(), c['id'])

    def test_every_sentence_of_the_apps_near_me_test_is_a_case(self):
        source = (HERE.parents[1] / 'Place_Discover_Negotiating-AGENT' / 'tests' / 'live_near_me_detection.py').read_text(encoding='utf-8')
        scope = {'YES': 'yes', 'NO': 'no'}
        for name, split in (('DEV', 'dev'), ('HELDOUT', 'test')):
            block = source[source.index(f'\n{name} = ['):]
            rows = eval(block[block.index('['): block.index('\n]') + 2], scope)  # a list of plain tuples in our own repo
            for cid, text, label in rows:
                case = next(c for c in self.cases if c['id'] == 'app-' + cid)
                self.assertEqual((case['memory'], case['label'], case['split']), (f'Person: {text}', label, split))

    def test_the_prompt_takes_the_conversation(self):
        self.assertIn('{{memory}}', self.text)

    def test_a_copy_of_the_prompt_in_the_folder_is_used_when_langfuse_has_none(self):
        asked = {}

        class Client:
            def __init__(self, **keys):
                pass

            def get_prompt(self, name, **options):
                asked.update(name=name, **options)
                return Prompt()
        with mock.patch.object(ev, '_prompt', None), mock.patch('langfuse.Langfuse', Client):
            ev.judge_prompt()
        self.assertEqual((asked['name'], asked['label'], asked['fallback']), ('near-me-judge', 'draft', self.text))


class Calibration(unittest.TestCase):
    def test_tpr_and_tnr_are_counted_per_label(self):
        cases = [{'id': 'a', 'split': 'dev', 'label': 'yes', 'memory': 'Person: a'}, {'id': 'b', 'split': 'dev', 'label': 'yes', 'memory': 'Person: b'},
                 {'id': 'c', 'split': 'dev', 'label': 'no', 'memory': 'Person: c'}, {'id': 'd', 'split': 'test', 'label': 'no', 'memory': 'Person: d'},
                 {'id': 'e', 'split': 'train', 'label': 'no', 'memory': 'Person: e'}]
        with mock.patch.object(ev, 'judge_prompt', return_value=Prompt()), mock.patch.object(cal, 'load_cases', return_value=cases):
            rows, summary = cal.calibrate('dev', ask=says('yes'))
            _, both = cal.calibrate('all', ask=says('yes'))
        self.assertEqual([r['id'] for r in rows], ['a', 'b', 'c'])
        self.assertEqual((summary['tpr'], summary['tnr'], summary['undecided']), (1.0, 0.0, 0))
        self.assertEqual(both['cases'], 4)


if __name__ == '__main__':
    unittest.main()
