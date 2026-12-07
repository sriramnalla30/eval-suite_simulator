"""Offline tests for the links of a session on the Evals page: every chat links to its session in Langfuse, besides this
dashboard's own view. Run with the app's Python:

    cd simulator && python -m unittest test_links -v
"""
import io
import json
import sys
import types
import unittest
from unittest import mock

from fastapi.testclient import TestClient

import server
import store

MINE, DEPLOYED = 'a' * 32, 'b' * 32
STATE = {'rows': [{'id': DEPLOYED, 'title': 'deployed chat', 'turns': 1, 'updated': 1.0, 'project_id': 'proj1'}], 'at': 1.0, 'busy': False,
         'error': None, 'host': 'https://langfuse.example', 'project': 'proj1'}


class Links(unittest.TestCase):
    def rows(self, state):
        chats = [{'id': MINE, 'title': 'gyms', 'updated': 2.0}]
        for patch in (mock.patch.object(server, 'chats_list', mock.AsyncMock(return_value=chats)), mock.patch.object(server, 'production_state', return_value=state),
                      mock.patch.object(store, 'list_chats', return_value=[]), mock.patch.object(store, 'load_notes', return_value={})):
            patch.start()
            self.addCleanup(patch.stop)
        return {r['id']: r for r in TestClient(server.app).get('/api/eval/sessions').json()['rows']}

    def test_a_chat_of_this_computer_links_to_its_langfuse_session(self):
        row = self.rows(STATE)[MINE]
        self.assertEqual((row['source'], row['langfuse']), ('app', f'https://langfuse.example/project/proj1/sessions/{MINE}'))

    def test_a_deployed_chat_links_there_too(self):
        row = self.rows(STATE)[DEPLOYED]
        self.assertEqual((row['source'], row['langfuse']), ('production', f'https://langfuse.example/project/proj1/sessions/{DEPLOYED}'))

    def test_no_link_while_the_langfuse_project_is_unknown(self):
        row = self.rows({**STATE, 'rows': [], 'project': ''})[MINE]
        self.assertNotIn('langfuse', row)


class Project(unittest.TestCase):
    def refresh(self, answer):
        fake = types.SimpleNamespace(LANGFUSE='https://langfuse.example', AUTH='Basic x',
                                     list_sessions=lambda environment: [{'id': f'{environment} session', 'updated': len(environment), 'environment': environment}])
        asked = []

        def urlopen(request, timeout=0):
            asked.append((request.full_url, request.headers['Authorization']))
            if isinstance(answer, Exception):
                raise answer
            return io.BytesIO(json.dumps(answer).encode())
        state = {'rows': [], 'at': 0.0, 'busy': True, 'error': None, 'host': '', 'project': ''}
        with mock.patch.dict(sys.modules, {'eval_core': fake}), mock.patch.object(server.urllib.request, 'urlopen', urlopen), mock.patch.object(server, 'PROD', state),                 mock.patch.object(server, 'ENVIRONMENTS', ['production', 'development']):
            server._refresh_production()
        return state, asked

    def test_the_project_of_the_keys_is_read_once_with_the_sessions(self):
        state, asked = self.refresh({'data': [{'id': 'proj1', 'name': 'scout'}]})
        self.assertEqual((state['project'], [r['id'] for r in state['rows']], state['error']), ('proj1', ['development session', 'production session'], None))
        self.assertEqual(asked, [('https://langfuse.example/api/public/projects', 'Basic x')])

    def test_the_sessions_still_come_when_the_project_cannot_be_read(self):
        state, _ = self.refresh(OSError('no answer'))
        self.assertEqual((state['project'], [r['id'] for r in state['rows']], state['error']), ('', ['development session', 'production session'], None))


if __name__ == '__main__':
    unittest.main()
