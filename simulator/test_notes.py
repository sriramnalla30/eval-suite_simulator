"""Offline tests for the notes on the Evals page: one free-text note per session, saved by the server. Run with the app's Python:

    cd simulator && python -m unittest test_notes -v
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import server
import store

SID, OTHER = 'sess-aaaa-0001', 'sess-bbbb-0002'
NO_PRODUCTION = {'rows': [], 'at': 1.0, 'busy': False, 'error': None, 'host': ''}


class Notes(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        chats = [{'id': SID, 'title': 'cafes near me', 'updated': 2.0}, {'id': OTHER, 'title': 'gyms', 'updated': 1.0}]
        for patch in (mock.patch.object(store, 'DATA_DIR', self.folder),  # never the person's own notes
                      mock.patch.object(server, 'chats_list', mock.AsyncMock(return_value=chats)),
                      mock.patch.object(server, 'production_state', return_value=NO_PRODUCTION)):
            patch.start()
            self.addCleanup(patch.stop)
        self.client = TestClient(server.app)

    def save(self, text, sid=SID):
        return self.client.put('/api/notes/' + sid, json={'text': text})

    def shown(self, sid=SID):
        """The note the Evals page gets for one session."""
        return next(r for r in self.client.get('/api/eval/sessions').json()['rows'] if r['id'] == sid)['note']

    def test_a_session_starts_with_an_empty_note(self):
        self.assertEqual(self.shown(), '')

    def test_a_saved_note_comes_back_on_its_own_session_only(self):
        self.assertEqual(self.save('Check this one again').status_code, 200)
        self.assertEqual((self.shown(), self.shown(OTHER)), ('Check this one again', ''))

    def test_each_session_keeps_its_note_when_another_is_saved(self):
        self.save('first')
        self.save('second', OTHER)
        self.assertEqual((self.shown(), self.shown(OTHER)), ('first', 'second'))

    def test_saving_again_replaces_the_note(self):
        self.save('Chec')
        self.save('Check this')
        self.assertEqual(self.shown(), 'Check this')

    def test_line_breaks_spaces_and_other_languages_are_kept_exactly(self):
        text = '  Asked twice:\n\n- కాఫీ షాప్\n- "quotes" <b>not bold</b> ☕  '
        self.save(text)
        self.assertEqual(self.shown(), text)

    def test_a_blank_note_removes_it(self):
        self.save('old')
        self.assertEqual(self.save('  \n ').status_code, 200)
        self.assertEqual(self.shown(), '')
        self.assertNotIn(SID, store.load_notes())

    def test_what_cannot_be_saved_is_refused_and_the_old_note_stays(self):
        self.save('keep me')
        for body in ({}, {'text': 5}, {'text': None}, {'text': 'x' * (server.NOTE_MAX + 1)}, ['text']):
            self.assertEqual(self.client.put('/api/notes/' + SID, json=body).status_code, 400, str(body)[:40])
        self.assertEqual(self.client.put('/api/notes/' + SID, content=b'not json').status_code, 400)
        self.assertEqual(self.save('x', 'short').status_code, 400)
        self.assertEqual(self.shown(), 'keep me')

    def test_the_longest_note_is_accepted(self):
        self.assertEqual(self.save('x' * server.NOTE_MAX).status_code, 200)

    def test_a_damaged_notes_file_is_never_written_over(self):
        (self.folder / 'notes.json').write_text('{"half written', 'utf-8')
        reply = self.save('new')
        self.assertEqual(reply.status_code, 500)
        self.assertIn('nothing was saved', reply.json()['error'])
        self.assertEqual((self.folder / 'notes.json').read_text('utf-8'), '{"half written')
        self.assertEqual(self.shown(), '')  # the page still loads


if __name__ == '__main__':
    unittest.main()
