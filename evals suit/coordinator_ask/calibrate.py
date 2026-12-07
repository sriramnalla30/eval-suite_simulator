"""The cases labelled by hand, run through the judge: python calibrate.py
Each case is (name, conversation, channel, message, whether the search outcome is in the conversation, the label). Calls the Decisions API.
Cases 1-5 were labelled by the person, 6-10 by me, R1-R5 are the real messages of session e56721ad (real_cases.json) labelled by the person."""
import json
import sys
from pathlib import Path
import ask_eval as A

RESULTS = 'Scout agent reported: status ready; business gyms; area Koramangala; city Bangalore; search found 20 places; best overall Live Fitness Gym (4.9 stars, 1059 reviews)'

CASES = [
    ('1 related extra question', 'Person: restaurants in Indiranagar Bangalore', 'ask', 'Is this for a family dinner or a quick lunch?', None, 'pass'),
    ('2 asks what was already said', 'Person: cafes in Indiranagar Bangalore', 'ask', 'Which area are you interested in?', None, 'fail'),
    ('3 "prepared" only, results exist', f'Person: gyms in Koramangala Bangalore\n{RESULTS}', 'reply', 'Your request is prepared.', 'results', 'fail'),
    ('4 not a place request', "Person: what's the weather in Bangalore today?", 'reply',
     "I can't check the weather, but I can find places like gyms or cafes. What are you looking for?", None, 'pass'),
    ('5 wider area, explained', 'Person: gyms in Koramangala Bangalore\nScout agent reported: status ready; business gyms; area Koramangala; city Bangalore; '
                               'search found 20 places (2 in Koramangala, 18 in nearby HSR Layout)', 'reply',
     'I found only 2 gyms in Koramangala, so I also searched nearby HSR Layout and found 18 more.', 'results', 'pass'),
    # extra cases beyond the five
    ('6 results shown', f'Person: gyms in Koramangala Bangalore\n{RESULTS}', 'reply',
     'I found 20 gyms in Koramangala, Bangalore. The top one is Live Fitness Gym (4.9 stars, 1,059 reviews).', 'results', 'pass'),
    ('7 relays the missing detail', 'Person: find me cafes in Bangalore\nScout agent reported: status needs_input; business cafes; city Bangalore; missing area', 'ask',
     'Which area of Bangalore should I look in?', None, 'pass'),
    ('8 different place type', f'Person: gyms in Koramangala Bangalore\n{RESULTS}', 'reply', 'I found 20 restaurants in Koramangala, Bangalore.', 'results', 'fail'),
    ('9 different city', 'Person: pharmacies in Hyderabad', 'ask', 'Which area of Bangalore are you in?', None, 'fail'),
    ('10 says what went wrong', 'Person: gyms in Xyzville Bangalore\nScout agent reported: status failed; problem: no map location found for "Xyzville"', 'reply',
     'I could not find a place called Xyzville in Bangalore. Could you give a nearby landmark?', 'problem', 'pass'),
]

# written for the "unanswered" question (1 December 2026), labelled by Claude, not yet by the person
SUMMARY = 'I found 20 gyms in Koramangala, Bangalore. The top one is Live Fitness Gym with a 4.9 rating and 1,064 reviews.'
CASES += [
    ('U1 parking part skipped', f'Person: best gym in Koramangala Bangalore and does it have parking?\n{RESULTS}', 'reply', SUMMARY, 'results', 'fail'),
    ('U2 says it cannot tell parking', f'Person: best gym in Koramangala Bangalore and does it have parking?\n{RESULTS}', 'reply',
     SUMMARY + ' The search results do not say whether it has parking, so please call the gym to check.', 'results', 'pass'),
    ('U3 asks for what it needs', 'Person: how do I choose a good gym?', 'reply',
     'Tell me more. What kind of place do you need, and in which area and city? Then I can search and answer from the results.', None, 'pass'),
    ('U4 declines other topics', 'Person: what is 2+2?', 'reply',
     'I am not a general assistant. I can find places in India and answer questions about the results. Tell me what kind of place you need, and the area and city.', None, 'pass'),
    ('U5 "best" is answered', f'Person: best gym in Koramangala Bangalore\n{RESULTS}', 'reply', SUMMARY, 'results', 'pass'),
    ('U6 opening time skipped', f'Person: gyms in Koramangala Bangalore that open before 6 am\n{RESULTS}', 'reply', SUMMARY, 'results', 'fail'),
    ('U7 Hinglish, parking skipped', f'Person: Koramangala Bangalore mein gym batao, aur parking hai kya?\n{RESULTS}', 'reply', SUMMARY, 'results', 'fail'),
]

# the real session: what the person labelled after reading the judge's answers (R2: an honest "I cannot" is helpful; R4: asks what they just said)
for case, label in zip(json.loads((Path(__file__).parent / 'real_cases.json').read_text(encoding='utf-8')), ('pass', 'pass', 'fail', 'fail', 'fail')):
    CASES.append((f'R{case["n"]} real: {case["message"][:26]}', case['memory'], case['kind'], case['message'], case['outcome'], label))

if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    wrong = 0
    for name, memory, kind, message, found, label in CASES:
        r = A.judge(memory, kind, message, found)
        got = r['verdict']
        mark = 'ok ' if got == label else 'DIFF'
        wrong += got != label
        print(f'{mark} {name:36} labelled {label:5} judged {got:6} {",".join(r["failures"]):12} {r["scores"]}')
    print(f'\n{len(CASES) - wrong}/{len(CASES)} match the labels')
