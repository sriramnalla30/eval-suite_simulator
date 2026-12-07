"""Offline tests for Eval 3 (the Coordinator's hand-offs): what is read from Langfuse, what the judge reads, and how verdicts add up.
No Langfuse, no judge model. Run with the app's Python:

    cd "evals suit/coordinator_handoff" && python -m unittest test_handoff -v
"""
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import handoff_view as hv  # noqa: E402
import handoff_eval as ev  # noqa: E402

GYMS = {'status': 'ready', 'area': 'Labbipet', 'city': 'Vijayawada', 'args': {'query': 'gyms in Labbipet Vijayawada'},
        'search': {'id': 's_gyms', 'count': 20}}
CAFES = {'status': 'ready', 'area': 'Madhapur', 'city': 'Hyderabad', 'args': {'query': 'cafes in Madhapur Hyderabad'},
         'search': {'id': 's_cafes', 'count': 18}}
NEAR = {'status': 'ready', 'use_device_location': True, 'args': {'query': 'manyavar stores'}, 'search': {'id': 's_near', 'count': 2}}


class Chat:
    """Langfuse observations of a made-up chat, in the shape the app writes them."""

    def __init__(self):
        self.obs, self.clock, self.turn = [], 0, 0

    def _add(self, name, kind, inp=None, out=None, **extra):
        self.clock += 1
        self.obs.append({'traceId': f't{self.turn}', 'startTime': f'2026-12-03T10:{self.clock // 60:02d}:{self.clock % 60:02d}Z', 'name': name, 'type': kind,
                         'input': inp if isinstance(inp, str) or inp is None else json.dumps(inp),
                         'output': out if isinstance(out, str) or out is None else json.dumps(out), **extra})
        return self

    def says(self, text, reply=None, asked=None, device=False, model_call=True):
        """A new turn: the Coordinator run. `asked`: the turn ends with that question; `device`: it ends asking the browser."""
        self.turn += 1
        if asked or device:
            call = {'name': 'ask_browser', 'args': {}} if device else {'name': 'ask_user', 'args': {'question': asked}}
            out = {'messages': [{'type': 'human', 'content': text}, {'type': 'ai', 'content': '', 'tool_calls': [call]}]}
        else:
            out = reply or ''
        self._add('Coordinator', 'CHAIN', [{'role': 'user', 'content': text}], out)
        if model_call:
            self._add('Coordinator: model call', 'GENERATION', [], {})
        return self

    def scout(self, request, report):
        return self._add('scout_agent', 'TOOL', {'request': request}, report)

    def answer(self, question, search_ids=None, result=None):
        args = {'question': question} | ({'search_ids': search_ids} if search_ids is not None else {})
        return self._add('answer_agent', 'TOOL', args, result or {'status': 'answered', 'answer': 'Here they are.'})

    def ask_user(self, question, answer=None):
        return self._add('ask_user', 'TOOL', {'question': question}, answer)

    def ask_browser(self, answer=None):
        return self._add('ask_browser', 'TOOL', {}, answer)

    def view(self):
        return hv.build(self.obs)


def handoffs(turn):
    return [s for s in turn['steps'] if s['type'] == 'handoff']


class ReadingHandOffs(unittest.TestCase):
    def test_a_scout_hand_off_is_read_from_the_tool_call_even_when_no_model_call_was_logged(self):
        # a turn that resumes after the browser answered has no "Coordinator: model call" in Langfuse, but its tool call is there
        chat = Chat().says('Manyavar STORES NEAR ME', device=True).scout('Manyavar stores near me', {'status': 'needs_input', 'missing': ['location']}).ask_browser()
        chat.says('HITL answer: Position received.', reply='Found 2 stores near you.', model_call=False).ask_browser('Position received.')
        chat.scout('Manyoval stores near me. Position received.', NEAR)
        turns = chat.view()['turns']
        self.assertEqual([h['request'] for h in handoffs(turns[1])], ['Manyoval stores near me. Position received.'])
        self.assertEqual((turns[1]['kind'], turns[1]['said']), ('device', 'Position received.'))
        self.assertEqual(hv.judged(turns[1])[0]['agent'], 'scout_agent')

    def test_an_answer_hand_off_keeps_its_question_and_search_ids(self):
        chat = Chat().says('gyms in Labbipet Vijayawada', reply='Found 20 gyms.').scout('gyms in Labbipet Vijayawada', GYMS)
        chat.says('is the 2nd one open on sunday?', reply='Yes.').answer('Is the 2nd gym open on Sunday?', ['s_gyms'])
        [h] = handoffs(chat.view()['turns'][1])
        self.assertEqual((h['agent'], h['question'], h['search_ids']), ('answer_agent', 'Is the 2nd gym open on Sunday?', ['s_gyms']))

    def test_search_ids_left_out_are_kept_as_left_out(self):
        chat = Chat().says('gyms in Labbipet Vijayawada', reply='Found.').scout('gyms in Labbipet Vijayawada', GYMS)
        chat.says('which is open now?', reply='Two are.').answer('Which gym is open now?')
        self.assertIsNone(handoffs(chat.view()['turns'][1])[0]['search_ids'])

    def test_the_searches_of_the_chat_are_numbered_in_the_order_they_were_found(self):
        chat = Chat().says('gyms in Labbipet Vijayawada', reply='Found.').scout('gyms in Labbipet Vijayawada', GYMS)
        chat.says('cafes in Madhapur Hyderabad', reply='Found.').scout('cafes in Madhapur Hyderabad', CAFES)
        view = chat.view()
        self.assertEqual(list(view['searches']), ['s_gyms', 's_cafes'])
        self.assertEqual(view['searches']['s_cafes']['label'], 'S2')
        self.assertEqual((view['searches']['s_gyms']['area'], view['searches']['s_gyms']['count'], view['searches']['s_gyms']['turn']), ('Labbipet', 20, 1))


class WhoWroteIt(unittest.TestCase):
    def test_the_answer_agents_own_request_passed_on_to_the_scout_agent_is_not_judged(self):
        chat = Chat().says('Manyavar stores near me', reply='Found.').scout('Manyavar stores near me', NEAR)
        chat.says('nearest gym to option 1?', reply='Here.').answer('Which gym is nearest to the first Manyavar store?', ['s_near'],
                                                                     {'status': 'needs_search', 'answer': '', 'search_again': 'gyms near Manyavar & Mohey Labbipet'})
        chat._add('ask_scout', 'TOOL', {'request': 'gyms near Manyavar & Mohey Labbipet'}, {'search_again': 'gyms near Manyavar & Mohey Labbipet'})
        chat.scout('gyms near Manyavar & Mohey Labbipet', GYMS)
        turn = chat.view()['turns'][1]
        self.assertEqual([h['agent'] for h in handoffs(turn)], ['answer_agent', 'scout_agent'])
        self.assertEqual([h['agent'] for h in hv.judged(turn)], ['answer_agent'])
        self.assertEqual(handoffs(turn)[1]['relay'], 'answer_agent')

    def test_the_scout_agents_question_passed_on_to_the_answer_agent_is_not_judged(self):
        chat = Chat().says('gyms in Labbipet Vijayawada with zumba', reply='Two have Zumba.')
        chat.scout('gyms in Labbipet Vijayawada. Which have Zumba?', {**GYMS, 'ask_about': 'Which have Zumba?'})
        chat.answer('Which have Zumba?', ['s_gyms'])
        turn = chat.view()['turns'][0]
        self.assertEqual([h['agent'] for h in hv.judged(turn)], ['scout_agent'])
        self.assertEqual(handoffs(turn)[1]['relay'], 'scout_agent')

    def test_a_request_the_code_built_from_the_persons_answer_is_judged(self):
        chat = Chat().says('Hospitals in Hyderabad', asked='Which area?').scout('Hospitals in Hyderabad', {'status': 'needs_input', 'missing': ['area'], 'question': 'Which area?'})
        chat.ask_user('Which area?')
        chat.says('HITL answer: gachibowli', reply='Found.', model_call=False).ask_user('Which area?', 'gachibowli').scout('Hospitals in Hyderabad. Answer: gachibowli', GYMS)
        turn = chat.view()['turns'][1]
        self.assertEqual((turn['kind'], turn['said']), ('answer', 'gachibowli'))
        self.assertEqual([h['request'] for h in hv.judged(turn)], ['Hospitals in Hyderabad. Answer: gachibowli'])


class TurnsWithNothingToJudge(unittest.TestCase):
    """The 'not applicable' side of this eval: a turn without a hand-off gets no verdict at all (the code decides, no judge)."""

    def test_a_greeting_answered_by_the_coordinator(self):
        self.assertEqual(hv.judged(Chat().says('hi', reply='Hello! I find places.').view()['turns'][0]), [])

    def test_an_answer_the_coordinator_kept_and_asked_its_own_question_again(self):
        chat = Chat().says('lighting shops', asked='Which city?').scout('lighting shops', {'status': 'needs_input', 'missing': ['city'], 'question': 'Which city?'}).ask_user('Which city?')
        chat.says('HITL answer: use my location', asked='Which city and area?').ask_user('Which city?', 'use my location').ask_user('Which city and area?')
        turn = chat.view()['turns'][1]
        self.assertEqual(hv.judged(turn), [])
        self.assertEqual([s['type'] for s in turn['steps']], ['ask'])

    def test_a_question_the_coordinator_answered_itself(self):
        chat = Chat().says('gyms in Labbipet Vijayawada', reply='Found.').scout('gyms in Labbipet Vijayawada', GYMS)
        self.assertEqual(hv.judged(chat.says('what are the doctor names?', reply='I cannot tell that.').view()['turns'][1]), [])

    def test_an_app_error_before_any_hand_off(self):
        chat = Chat().says('gyms in Koramangala Bangalore')
        chat.obs[0].update(level='ERROR', statusMessage='RateLimitError')
        turn = chat.view()['turns'][0]
        self.assertEqual((hv.judged(turn), bool(turn['error'])), ([], True))

    def test_a_turn_where_the_app_only_passed_one_agents_words_to_the_other(self):
        chat = Chat().says('gyms in Labbipet Vijayawada', reply='Found.').scout('gyms in Labbipet Vijayawada', GYMS)
        chat.turn += 1  # a turn whose only hand-off is the relay (the code made it, not the Coordinator)
        chat._add('Coordinator', 'CHAIN', [{'role': 'user', 'content': 'x'}], 'ok')
        chat._add('answer_agent', 'TOOL', {'question': 'q'}, {'status': 'needs_search', 'search_again': 'gyms near the lake'}).scout('gyms near the lake', GYMS)
        turn = chat.view()['turns'][1]
        self.assertEqual([h['agent'] for h in hv.judged(turn)], ['answer_agent'])  # the answer_agent call itself is the Coordinator's
        self.assertEqual(hv.judged({**turn, 'steps': turn['steps'][1:]}), [])


class WhatTheJudgeReads(unittest.TestCase):
    def chat(self):
        chat = Chat().says('gyms in Labbipet Vijayawada', reply='Found 20 gyms. The best is Span.').scout('gyms in Labbipet Vijayawada', GYMS)
        chat.says('cafes in Madhapur Hyderabad', reply='Found 18 cafes.').scout('cafes in Madhapur Hyderabad', CAFES)
        chat.says('back to the gyms: which has zumba?', reply='#16 and #20.').answer('Which gyms have Zumba?', ['s_gyms'])
        return chat.view()

    def test_this_turn_names_each_hand_off_with_the_exact_text_written(self):
        text = hv.render(self.chat(), 3)
        self.assertIn('THIS TURN (turn 3)', text)
        self.assertIn('The person wrote: "back to the gyms: which has zumba?"', text)
        self.assertIn('H1. Coordinator -> answer_agent', text)
        self.assertIn('question: "Which gyms have Zumba?"', text)
        self.assertIn('search_ids: ["s_gyms"] = S1 "gyms in Labbipet Vijayawada"', text)

    def test_the_chat_before_holds_earlier_messages_hand_offs_and_replies_but_not_later_turns(self):
        text = hv.render(self.chat(), 2)
        before = text.split('THIS TURN (turn')[0]
        self.assertIn('Turn 1. The person wrote: "gyms in Labbipet Vijayawada"', before)
        self.assertIn('Coordinator -> scout_agent: request "gyms in Labbipet Vijayawada"', before)
        self.assertIn('Reply the person read: "Found 20 gyms. The best is Span."', before)
        self.assertNotIn('zumba', text.lower())

    def test_the_searches_list_gives_each_search_its_id_and_where(self):
        text = hv.render(self.chat(), 3)
        self.assertIn('S1 (id s_gyms): "gyms in Labbipet Vijayawada", area Labbipet, city Vijayawada, 20 places, found in turn 1', text)
        self.assertIn('S2 (id s_cafes)', text)

    def test_a_relay_is_shown_as_not_judged(self):
        chat = Chat().says('nearest gym to option 1?', reply='Here.').answer('Which gym is nearest to the first store?', None,
                                                                          {'status': 'needs_search', 'answer': '', 'search_again': 'gyms near X'})
        chat.scout('gyms near X', GYMS)
        text = hv.render(chat.view(), 1)
        self.assertIn('H1. Coordinator -> answer_agent', text)
        self.assertIn('not judged', text)
        self.assertNotIn('H2.', text)

    def test_a_search_found_later_in_the_same_turn_says_which_hand_offs_could_not_name_it(self):
        chat = Chat().says('nearest gym to option 1?', reply='Here.').answer('Which gym is nearest to the first store?', None,
                                                                          {'status': 'needs_search', 'answer': '', 'search_again': 'gyms near X'})
        chat.scout('gyms near X', GYMS)
        self.assertIn('S1 (id s_gyms): "gyms in Labbipet Vijayawada", area Labbipet, city Vijayawada, 20 places, found in this turn after H1, so H1 and earlier '
                      'hand-offs could not name it', hv.render(chat.view(), 1))

    def test_a_search_found_by_a_hand_off_of_this_turn_can_be_named_only_after_it(self):
        chat = Chat().says('gyms in Labbipet Vijayawada', reply='Found.').scout('gyms in Labbipet Vijayawada', GYMS)
        self.assertIn('found in this turn by H1, so only a later hand-off could name it', hv.render(chat.view(), 1))

    def test_the_answer_to_the_apps_question_shows_the_question(self):
        chat = Chat().says('Hospitals in Hyderabad', asked='Which area?').scout('Hospitals in Hyderabad', {'status': 'needs_input', 'missing': ['area'], 'question': 'Which area?'})
        chat.ask_user('Which area?')
        chat.says('HITL answer: gachibowli', reply='Found.', model_call=False).ask_user('Which area?', 'gachibowli').scout('Hospitals in Hyderabad. Answer: gachibowli', GYMS)
        text = hv.render(chat.view(), 2)
        self.assertIn('The app asked the person: "Which area?"', text)
        self.assertIn('The person answered the app\'s question: "gachibowli"', text)


class Verdicts(unittest.TestCase):
    def test_a_hand_off_with_a_problem_fails_even_if_the_judge_wrote_pass(self):
        answer = {'handoffs': [{'id': 'H1', 'problem': 'dropped', 'verdict': 'pass', 'why': 'x'}, {'id': 'H2', 'problem': 'none', 'verdict': 'pass', 'why': 'y'}]}
        self.assertEqual([h['verdict'] for h in ev.handoff_verdicts(answer, 2)], ['fail', 'pass'])

    def test_a_hand_off_the_judge_left_out_is_an_error_not_a_pass(self):
        with self.assertRaises(ev.JudgeUnclear):
            ev.handoff_verdicts({'handoffs': [{'id': 'H1', 'problem': 'none', 'verdict': 'pass', 'why': 'x'}]}, 2)

    def test_an_answer_that_leaves_out_a_hand_off_is_asked_again_once(self):
        chat = Chat().says('gyms in Labbipet Vijayawada', reply='Found 20.').scout('gyms in Labbipet Vijayawada', GYMS)
        chat.says('which is open now and its phone?', reply='#2.').answer('Which gym is open now?').answer('Phone of the gym open now?')
        one = {'needed': 'x', 'handoffs': [{'id': 'H1', 'checks': 'c', 'problem': 'none', 'verdict': 'pass', 'why': 'ok'}]}
        both = {'needed': 'x', 'handoffs': one['handoffs'] + [{'id': 'H2', 'checks': 'c', 'problem': 'none', 'verdict': 'pass', 'why': 'ok'}]}
        from unittest import mock
        with mock.patch.object(ev, 'ask_judge', side_effect=[one, both]) as judge:
            got = ev.judge_turn(chat.view(), 2)
        self.assertEqual((judge.call_count, [h['verdict'] for h in got['handoffs']]), (2, ['pass', 'pass']))
        with mock.patch.object(ev, 'ask_judge', side_effect=[one, one]), self.assertRaises(ev.JudgeUnclear):
            ev.judge_turn(chat.view(), 2)

    def test_a_turn_fails_when_any_hand_off_fails(self):
        self.assertEqual(ev.turn_verdict([{'verdict': 'pass'}, {'verdict': 'fail'}]), 'fail')
        self.assertEqual(ev.turn_verdict([{'verdict': 'pass'}, {'verdict': 'pass'}]), 'pass')

    def test_a_chat_passes_only_when_every_checked_turn_passed(self):
        self.assertEqual(ev.session_verdict([{'verdict': 'pass'}, {'verdict': 'pass'}]), 'pass')
        self.assertEqual(ev.session_verdict([{'verdict': 'pass'}, {'verdict': 'pass'}, {'verdict': 'fail'}]), 'fail')
        self.assertEqual(ev.session_verdict([]), 'no hand-off')


if __name__ == '__main__':
    unittest.main()
