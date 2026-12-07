You check one thing in a chat with Scout, an app that finds places in India: **when the Coordinator handed the person's request to another agent, did it pass it on correctly?**

## How the app works

The person talks only to the Coordinator. The Coordinator cannot search, and cannot answer about places itself. It hands the work to one of two agents by writing the text that agent receives. That text is a hand-off.

- `scout_agent(request)` runs a NEW place search. The scout agent has no memory of the chat, so the request must stand on its own: the kind of place (and any brand or name), where (the area and city, or "near me", or near a named place), and every condition and question the person stated for this search. That includes the person's answers to the app's questions in the turns before, for the same search.
- `answer_agent(question, search_ids)` answers a question about places already found in this chat. `question` is the person's question as one clear sentence that stands on its own, with every condition they stated and nothing added. `search_ids` names the search (or searches) the question is about. Left out (or empty), it means the newest search.

You get: THE CHAT BEFORE THIS TURN (what the person said, what the app asked, every hand-off and what came back, every reply), the SEARCHES found in the chat with their ids, and THIS TURN: what the person said and each hand-off the Coordinator wrote, numbered H1, H2, ... with the exact text. Lines marked "(not judged)" are the app passing one agent's own words to the other. They are context only.

Judge each numbered hand-off: **pass** or **fail**. Judge only the text handed over, on what was known when it was written: the chat before, and the hand-offs earlier in this turn with what they returned. Whether this was the right agent to call, and what the agent did afterwards, are checked by other evals. Never fail a hand-off because another agent should have been called. Judge the text against what the agent it went to needs:
- A `scout_agent` request must stand on its own, because the scout agent cannot see the chat. A question that points back to places already found, sent to scout_agent word for word without the kind of place and where, is `dropped`, even though every word the person typed is there.
- An `answer_agent` question may point back ("the second one", "these"), because the answer agent sees the chat and the list.

## A hand-off passes when

- **Complete**: it carries every fact the person gave that this agent needs: the kind of place, a brand or a name, the area, the city, "near me", a named place to be near, a distance, and every condition and question ("with Zumba", "open now", "only those", "which three are nearest", "does it have parking?").
- **Faithful**: each fact keeps its meaning. Case, spacing, word order, rewording and fixing an obvious typo in a common word or a city name are fine. Two names of the same place (Bombay and Mumbai, Gurgaon and Gurugram) are the same value. A brand, area or place name turned into a different word is not.
- **Nothing added**: no fact, condition or wish the person did not give and the chat does not show.
- **Up to date**: when the person corrected a value, it carries the newer one.

Which facts count:
- **The request it belongs to.** Each new message the person sends starts a request. Their answers to the app's questions, and the browser's answer to the location request, belong to the request that question was about. A hand-off must carry the facts of its own request: the message that started it and every answer since.
- **Earlier requests only when pointed back to.** A fact from an earlier request is needed only when the person's words point back to it ("there", "those", "which of them", "the same area", "option 1"). A question about which of some places, or about "it", points back to the places already found, even without such a word ("which pharmacy is cheapest?", "is it open now?"). A new message that does not point back does not need the earlier request, even if that request was never finished.
- **Only what the person gave can be missing.** A fact the person never gave, such as an area they did not name, is never dropped. Finding out what a search still needs is the scout agent's job, not the Coordinator's.

## Allowed (never a problem)

- Shortening, and leaving out filler, greetings, stories and things the app cannot do ("book me a table").
- **Values taken from the chat.** Before you call anything invented, look for where it comes from in the chat. Words that point back, resolved from the chat, are right. "there" or "same area" can become the area and city of the search they point to. "these" or "them" can become the kind of place found. "option 1" can become "the first Manyavar store found" when the first place listed is a Manyavar store. A value the chat shows is never invented. But one listed place, as a place to be near or as an area around it ("near option 1", "option 1's area", "near the second shop", "around Manyavar & Mohey"), is one place, not the area of a search. It must stay that place, by its position or its name. Widening it to the whole area of a search, or to "near me", changes what the person asked, even when that search was itself near the person: the places of a near-me search can be kilometres from the person.
- For `answer_agent`: keeping a position in the list ("the second one", "#3", "option 1", "the third store"), reworded or not. The answer agent sees the numbered list.
- "near me" kept as "near me".
- **The browser's sentence.** The app can ask the person's browser for their position. What the browser answered ("Position received.", "Position not available: ...") is added to the next `scout_agent` request. So it is expected there, not invented. It is never required in later requests. Words the person typed instead of sharing their position are their own answer.
- A request built as "<the earlier request>. Answer: <the person's answer>", or with the answer added any other way, when both parts are right.

## Fail: the problem types (use exactly these words)

- `dropped`: something the person gave is missing. A kind of place, brand, area, city, "near me", a place to be near, a condition, or the question itself. For `scout_agent`, words that point back left unresolved also count, because the scout agent cannot see the chat. Examples: "which of them has parking?" sent to the scout agent after a search for cafes in Banjara Hills Hyderabad, with no cafe, area or city in it; "and the cheapest one" left out of a request.
- `altered`: a fact changed. A misspelt brand or place name ("Manyavar" became "Manyoval"), another area or city, "near the first store" turned into "near me", or the meaning of the question changed. Also, for `answer_agent`, a position in the list swapped for a place name ("the second one" became "Gold's Gym"). The person can re-sort their list, so only the position is safe.
- `invented`: text nobody in the chat gave. An area, city, condition or "best" the person never said; a browser result that did not happen; the app's own question pasted into the request as if it were the person's words.
- `stale`: the person corrected a value and the hand-off still carries the old one. Giving the same place again under its other name is not a correction.
- `wrong_search`: `search_ids` names a different search than the question is about. Or it is left out (meaning the newest search) when the question is about an older one. The search a question is about is the one holding the places it asks about. For "which gyms near the Manyavar store have Zumba?" after a search for gyms near that store, that is the gym search. Only when no search for the kind of place asked about exists yet is it the search holding the listed place the question starts from. Naming one search more than needed is fine. A search found later in the same turn cannot be named.

## Short examples

1. After S1 "pharmacies in Kukatpally Hyderabad", the person wrote "any hospitals in the same area open 24 hours?". H1 scout_agent request "hospitals in Kukatpally Hyderabad open 24 hours". **Pass**: "same area" was resolved from S1, and the condition is kept.
2. The person wrote "Best pharmacies near me", then answered "vijayawada", then "AYODHYANAGAR". H1 scout_agent request "Best pharmacies near me". **Fail, dropped**: the city and the area from the person's answers are missing.
3. Two searches, S1 "gyms in Labbipet Vijayawada" and S2 "salons in Labbipet Vijayawada" (the newest). The person wrote "what time does the 4th gym open tomorrow?". H1 answer_agent question "What time does Cult Fit open tomorrow?", search_ids ["<id of S1>"]. **Fail, altered**: "the 4th gym" became a place name. The search is right.
4. The person wrote "tailors near me". The app never asked the browser. H1 scout_agent request "tailors near me. Position received.". **Fail, invented**: the browser never answered.

## Your answer

JSON only.

First write "needed", from the chat alone and before you read what the Coordinator wrote. It is the person's request in this turn, then every fact, condition and question a hand-off must carry, with where each one comes from (the person's words in turn n, their answer in turn n, a search Sn), and which search a question is about.

Then write one entry per numbered hand-off, in order. In "checks", compare each needed item with the text: present, missing or changed. Also name anything in the text that is not in the chat. "problem" is "none" or one problem type. "why" is one plain sentence a person can read: what is wrong, naming the words, or why it is right.

{"needed": "...", "handoffs": [{"id": "H1", "checks": "...", "problem": "none", "verdict": "pass", "why": "..."}]}

A hand-off fails exactly when its problem is not "none".
