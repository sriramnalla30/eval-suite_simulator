"""The judge keys every Gemini judge shares, and how the shared judge moves past a key at its limit. No network.

    cd "evals suit/scout_fields" && python -m unittest test_judge_keys -v
"""
import io
import json
import os
import unittest
import urllib.error
from unittest import mock

import eval_core


def http_error(code, body):
    return urllib.error.HTTPError('u', code, 'x', {}, io.BytesIO(body.encode()))


class Keys(unittest.TestCase):
    def test_the_app_key_then_the_eval2_key_then_every_pasted_key_once(self):
        env = {'EVAL2_GEMINI_KEY': 'k2', 'EVAL_GEMINI_KEYS': 'k3, k2 ,k4,'}
        with mock.patch.dict(os.environ, env, clear=False), mock.patch.dict(eval_core.ENV, {'GEMINI_API_KEY': 'k1'}):
            self.assertEqual([k for _, k in eval_core.gemini_keys()], ['k1', 'k2', 'k3', 'k4'])

    def test_no_keys_at_all_is_an_empty_list(self):
        with mock.patch.dict(os.environ, {'EVAL2_GEMINI_KEY': '', 'EVAL_GEMINI_KEYS': ''}), mock.patch.dict(eval_core.ENV, {}, clear=True):
            self.assertEqual(eval_core.gemini_keys(), [])


class SharedJudge(unittest.TestCase):
    def test_a_key_at_its_daily_limit_is_skipped_and_the_next_key_answers(self):
        used = []

        def fake(request, timeout):
            used.append(request.headers['Authorization'])
            if len(used) == 1:
                raise http_error(429, '{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}')
            return io.BytesIO(json.dumps({'choices': [{'message': {'content': '{"answer": "yes"}'}}]}).encode())
        with mock.patch.object(eval_core, 'URL', 'https://generativelanguage.googleapis.com/v1beta/openai/chat/completions'), \
                mock.patch.object(eval_core, 'gemini_keys', return_value=[('a', 'ka'), ('b', 'kb')]), \
                mock.patch('urllib.request.urlopen', fake), mock.patch('time.sleep'):
            self.assertEqual(eval_core._ask('q'), {'answer': 'yes'})
        self.assertEqual(used, ['Bearer ka', 'Bearer kb'])

    def test_every_key_at_its_daily_limit_says_so(self):
        def fake(request, timeout):
            raise http_error(429, '{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}')
        with mock.patch.object(eval_core, 'URL', 'https://generativelanguage.googleapis.com/v1beta/openai/chat/completions'), \
                mock.patch.object(eval_core, 'gemini_keys', return_value=[('a', 'ka'), ('b', 'kb')]), \
                mock.patch('urllib.request.urlopen', fake), mock.patch('time.sleep'):
            with self.assertRaisesRegex(RuntimeError, 'daily limit'):
                eval_core._ask('q')


class NativeJudge(unittest.TestCase):
    """eval_core.ask_gemini: the Gemini call of the judges with their own prompts (Evals 2 and 3)."""
    def run_with(self, answers):
        used = []

        def fake(request, timeout):
            used.append(request.headers['X-goog-api-key'])
            got = answers[len(used) - 1]
            if isinstance(got, Exception):
                raise got
            return io.BytesIO(json.dumps({'candidates': [{'content': {'parts': [{'text': 'thinking', 'thought': True}, {'text': got}]}}]}).encode())
        with mock.patch.object(eval_core, 'gemini_keys', return_value=[('a', 'ka'), ('b', 'kb'), ('c', 'kc')]),                 mock.patch('urllib.request.urlopen', fake), mock.patch('time.sleep'):
            return eval_core.ask_gemini({'contents': []}, 'gemini-x'), used

    def test_a_key_at_its_daily_limit_or_without_the_model_is_skipped(self):
        got, used = self.run_with([http_error(429, '"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"'),
                                   http_error(404, 'models/gemini-x is no longer available to new users'), '{"ok": 1}'])
        self.assertEqual(got, {'ok': 1})
        self.assertEqual(used, ['ka', 'kb', 'kc'])

    def test_when_no_key_is_left_it_says_daily_limit(self):
        day = http_error(429, 'PerDay')
        with self.assertRaisesRegex(eval_core.JudgeBusy, 'daily limit'):
            self.run_with([day, http_error(404, 'not available'), http_error(429, 'PerDay')])


if __name__ == '__main__':
    unittest.main()
