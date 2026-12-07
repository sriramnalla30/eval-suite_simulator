"""Every eval the dashboard runs can be loaded. One eval's module importing a helper another eval removed broke Evals 4, 6 and 7 at once
(3 Dec 2026); this test catches that. No network.

    cd simulator && python -m unittest test_evals_load -v
"""
import importlib
import sys
import unittest

import server

MODULES = {'scout_fields': 'eval_core', 'session_helpful': 'helpful_eval', 'coordinator_handoff': 'handoff_eval', 'coordinator_scout_call': 'scout_call_eval',
           'scout_near_me': 'near_me_eval', 'coordinator_browser': 'ask_browser_eval', 'coordinator_answer_call': 'answer_call_eval'}


class EvalsLoad(unittest.TestCase):
    def test_every_eval_module_imports(self):
        for folder in {str(e['dir']) for e in server.EVALS} | {str(server.EVAL_DIR)}:
            if folder not in sys.path:
                sys.path.insert(0, folder)
        for folder, name in MODULES.items():
            with self.subTest(module=name):
                self.assertTrue(any(str(e['dir']).endswith(folder) for e in server.EVALS) or folder == 'scout_fields')
                importlib.import_module(name)


if __name__ == '__main__':
    unittest.main()
