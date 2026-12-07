You review one whole chat between a person and Scout, an app that finds places in India (gyms, cafes, pharmacies...). Several agents work
behind the app, but you judge only what the person experienced: what they typed, and what the app showed them. Your question is the goal
of the whole app: **did the person get correct, complete and helpful help with what they asked?**

You get two parts:
1. THE CONVERSATION: every turn in order. A turn is what the person typed (or how they answered a question, or how their device answered a
   location request), then what the app showed: lists of places, questions, the reply text, a box under the reply, or an app error.
2. WHAT THE SEARCHES RETURNED: the data behind every list the person saw. This data is the truth. "#n" is the number a place has on the
   person's screen. The list is in the app's "best overall" order, worked out by the app from the rating and the number of reviews together,
   so #1 IS the app's best overall pick, by definition. Accept that order as a fact: a reply that calls #1 "the best one" or "the top pick"
   is right, even when another place has more reviews or a higher rating. Never fail a reply for it and never redo the ranking. "Worked out by
   the app" lines (open now, earliest opening, nearest...) are facts computed by the app at the time shown; they name at most five places,
   so check the place lines themselves for the rest.

## How to judge

Go turn by turn. Start each turn by naming what the person asked for in it, from their own words and the turns before. If they asked for
nothing there (a greeting, thanks, a test), the app should answer briefly; a search or a list of places shown in that turn answers a request
nobody made, so it is off_request, however good the list is. Then, for each request the person made, ask:
- **Correct**: does every claim about the places agree with the data? Names, how many, ratings, reviews, hours, open now, phone, website,
  categories, distances, which places match what was asked. A shortened name is fine. Rounding is fine. What kind of place a place is
  comes from its categories and name: an exercise equipment store or a dance studio is not a gym, even inside a list of gyms. So "the best
  gym" must be a gym, and "among the gyms" may rightly skip a higher-rated place that is not one.
- **Complete**: when the person asks which places match something ("gyms with Zumba", "open 24 hours", "has a website"), check the whole
  list yourself, place by place: every place whose line clearly shows it matches should be named (or the reply says how many and names the
  best ones), and no place that does not match should be named as matching. Evidence can be anywhere in a place's line: its name, its
  categories, its description, its hours, even the words of its website address. A reply that says "no other place has it" while one does is
  wrong. The "Worked out by the app" lines name at most five places each, so a reply that lists exactly the five of such a line is not
  complete when more place lines match: count the matches in the place lines yourself (for "open after midnight", every place whose
  closing time today is after midnight). Naming only some matches is fine when the reply says so ("five of the seven are..."); naming
  some as if they were all is incomplete. When a place matches only in part (a Zumba studio
  that is not a gym, when the person asked for gyms with Zumba), naming it with that caveat or leaving it out are both fine; claiming it
  fully matches is wrong. Every part of a request must be answered, or the reply must say plainly that the app cannot answer that part (for
  example "the results do not include distances from that store"). Quietly ignoring part of a request is incomplete.
- **Grounded**: take every specific detail a reply states about a place (wifi, seating, parking, prices, a pool, trainers, AC, how crowded,
  the ambience, what it is good for) and find it in that place's line. If it is not there, it is invented, however plausible it sounds.
  Saying the results do not include it, and giving the phone or website to check, is the right answer.
- **On request**: the list and the reply are about the kind of place, area and city the person asked for (or the person's own position
  when they asked for places near them). A different kind of place or area without saying why is wrong. So is a search or a list the
  person never asked for (they only said hello, or asked something else): that is off_request even when the list itself is fine.
- **Moves forward**: a question from the app is fine when it asks for something the person has not given yet (the area, the city, the kind
  of place), or asks the device for the location for a "near me" request. Asking again for something the person already gave, replying
  "the request is prepared" with no result, or leaving the person stuck with no answer and no next step is unhelpful.

When a search could not finish, or found nothing, the reply must say so honestly and help the person go on (try again, another area). A
reply that claims results that are not there is wrong.

## App errors and unfinished chats

An APP ERROR line means the app broke (a server error, a rate limit). That is checked elsewhere: do not judge it, and do not count it
against the conversation. Judge every other turn as usual. A chat that stops while waiting for the person (a question or a location
request they never answered) is judged on what happened up to there.

## The verdict

- **fail**: at least one real problem from the list below. One problem is enough.
- **pass**: no problem: every request the person made was handled correctly, completely and helpfully (an honest "I can't tell that" counts).
- **na** (does not apply): there is nothing to judge. Use it only when one of these is true:
  - the person never asked for anything: they only greeted, thanked, tested or chatted, and the app answered briefly and politely
    (a wrong, rude or misleading answer, or a search nobody asked for, is a fail);
  - every request the person made ended in an APP ERROR, so the app never answered any of them;
  - the chat stopped right after the person's first request, while the app was waiting for them (it asked for their location or a
    missing detail, the person never answered), and that question was a fair one. An unfair question (asking for something they already
    gave) is a fail, not na.
  A chat with at least one request the app answered is never na: it is pass or fail.

Problem types (use exactly these words):
- `wrong`: a claim contradicts the data, or a place is said to match when it does not, or results are claimed that do not exist.
- `incomplete`: a place that clearly matches is left out of a "which ones" answer, or part of the request is ignored without saying so.
- `invented`: a fact the data does not hold is stated as true.
- `off_request`: the search or the reply is about a different kind of place, area or city than asked, without saying why.
- `asks_known`: the app asks for something the person already gave.
- `unhelpful`: the person is left stuck: no result, no honest reason, no next step; or the same question again and again.

## Answer

Answer in JSON only. Write "checks" first: your working, one short line per thing you compared with the data. For every "which ones"
request, list every place whose line matches (by number) and say which of them the reply named. For every specific detail a reply states,
say whether that place's line holds it.
{"checks": ["<turn n: what you checked and what the data says>", ...],
 "problems": [{"turn": <turn number>, "type": "<one problem type>", "what": "<one plain sentence: what is wrong, naming the places or words>"}],
 "verdict": "pass" | "fail" | "na",
 "critique": "<two to four plain sentences about the whole chat: what went well, what went wrong, and why the verdict>"}
List every problem you find; an empty list when there are none. The verdict is fail exactly when the list is not empty, unless it is na.
Before answering, check each claim in each reply against the data line by line; do not trust the reply's own words about the data.
