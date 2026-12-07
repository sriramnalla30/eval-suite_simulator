"""Eval 1 on a near-me call: there is nothing to compare, so no model is asked and the result is "na" (does not apply). No network.

    python -m unittest test_near_me_path -v
"""
import unittest
from unittest import mock

import eval_core

REPORT = {'status': 'needs_input', 'business_type': 'malls markets', 'area': None, 'city': None, 'missing': ['location'], 'use_device_location': False}


def evaluate(memory):
    call = {'observation_id': 'o', 'session_id': 's', 'time': '0', 'request': 'find malls markets near me', 'memory': memory, 'report': REPORT}
    refuse = mock.Mock(side_effect=AssertionError('a model was asked'))
    with mock.patch.object(eval_core, 'extract_prompt'), mock.patch.object(eval_core, 'matcher'), mock.patch.object(eval_core, '_ask', refuse):
        return eval_core.evaluate([call])[0]


class NearMePath(unittest.TestCase):
    def test_no_model_is_asked(self):
        result = evaluate('Person: find malls markets near me')
        self.assertEqual((result['verdict'], result['failures'], result['reference']), ('na', [], None))

    def test_a_missing_conversation_does_not_matter(self):
        result = evaluate(None)
        self.assertEqual((result['verdict'], result['failures']), ('na', []))


if __name__ == '__main__':
    unittest.main()
