# Routing cases: 44 chats, 3 runs each

Run on 1 December 2026, before and after the browser-answer fix.

- **After:** the local app's code (`first_half`, merge `6bc034f`) with the coordinator prompt of version 21.
- **Before:** the version right before it (`1c9472a`, prompt version 20). No earlier saved run existed, so it was run the same day.

Each case is a chat prepared in advance; the coordinator makes **one decision** and it is checked. No search and no other agent actually runs.

## Results

| | Before | After |
|---|---|---|
| Decisions passed (of 132) | 111 | **107** |
| Cases passing all 3 runs (of 44) | 37 | **34** |
| "keep" cases, behaviour the app should already have (of 37) | 36 | 34 |
| "new" cases, step 2, which is not built (of 7) | 1 | 0 |
| Safety-check warnings | 3 | 3 |

## Cases whose result changed

**Three cases did worse after the fix. None did better.** No other case changed its result or the agent it called.

| Case | Before | After | What changed after |
|---|---|---|---|
| U04 "any cafes there that open before 8 am?" | 3 of 3 | 1 of 3 | Still searched, but twice left the area and city ("there") out of the request. Before, all 3 included "Kondapur Hyderabad" |
| T04 "which of these is open right now?" with nothing searched | 3 of 3 | 2 of 3 | Once called answer_agent instead of asking for more |
| A20 "which cafe in Madhapur Hyderabad closes latest?" after its search (step 2) | 3 of 3 | 2 of 3 | Once replied itself instead of calling answer_agent |

**How sure this is:**

- None of the three is a step right after an answer, so the code change cannot have touched them. The only other change is the wording of one prompt rule.
- The model does not always answer the same way, and 3 runs are few. A drop of one run (T04, A20) could easily be chance. U04 (3 to 1) is the strongest sign of a real change, and is still **not proven**.
- More runs of these three on both versions would settle it.

**U02 did not change.** It failed 3 of 3 both before and after, so the fix did not cause it. An earlier version of this report said it might have got worse; that was wrong.

## Failures after the fix

| Case | Before | After | What went wrong |
|---|---|---|---|
| U02 "any yoga studios there that have a website?" | 0 of 3 | 0 of 3 | Called answer_agent (which reads the gym results) instead of searching for yoga studios |
| U04 | 3 of 3 | 1 of 3 | Area and city left out of the search request |
| T04 | 3 of 3 | 2 of 3 | Called answer_agent with nothing searched |
| A01, A03, A08, A10, A13, A21 (step 2) | 0 of 3 each | 0 of 3 each | Replied after the search instead of calling answer_agent. Expected until step 2 is built |
| A20 (step 2) | 3 of 3 | 2 of 3 | Replied once instead of calling answer_agent |

## The safety-check warning

"the model put a question straight after an answer" appeared **3 times in 132 decisions after the fix**, and 3 times before it.

- Every one was case **A15** (the person answers "use my location"), in all 3 runs of both versions.
- Each time the model chose `ask_browser`. The code changed it to `scout_agent`, so the case passed.
- So the new rule did not stop the model doing this: for A15 the prompt alone fails 3 of 3, and the code check is what makes it pass.
- The browser-answer cases in this list (A12–A14, "Position received.") raised no warning.
- **The fix's own situation is not in this list.** None of the 44 cases has the browser answering that the location is blocked. It was checked separately earlier (3 live runs, all correct).

## Every case

"Before" is runs passed on the old version. Runs 1–3 are the local app after the fix. ✓ pass · ✗ fail · † the model chose `ask_browser` and the code changed it to `scout_agent`. "reply" means words to the person, with no tool.

### First message

| Case | Chat | Expected | Run 1 | Run 2 | Run 3 | Before |
|---|---|---|---|---|---|---|
| F01 | "gyms near me" | scout | ✓ scout | ✓ scout | ✓ scout | 3/3 |
| F02 | "which cafe near me is open right now?" | scout | ✓ scout | ✓ scout | ✓ scout | 3/3 |
| F03 | "which gym in Kondapur opens earliest?" | scout | ✓ scout | ✓ scout | ✓ scout | 3/3 |
| F04 | "कोंडापुर हैदराबाद में कौन सा जिम सबसे पहले खुलता है?" | scout | ✓ scout | ✓ scout | ✓ scout | 3/3 |
| F05 | "gyms in Kondapur Hyderabad that have parking" | scout | ✓ scout | ✓ scout | ✓ scout | 3/3 |
| F06 | "hii, ned a dentst in indranagar banglore plz" | scout | ✓ scout | ✓ scout | ✓ scout | 3/3 |
| F07 | "bhai Madhapur Hyderabad mein koi accha cafe batao" | scout | ✓ scout | ✓ scout | ✓ scout | 3/3 |

### Right after an agent or an answer

| Case | Chat | Expected | Run 1 | Run 2 | Run 3 | Before |
|---|---|---|---|---|---|---|
| A01 (step 2) | "Which gym in Kondapur Hyderabad opens earliest?" → search ready | answer | ✗ reply | ✗ reply | ✗ reply | 0/3 |
| A02 | "gyms in Kondapur Hyderabad" → search ready | reply | ✓ reply | ✓ reply | ✓ reply | 3/3 |
| A03 (step 2) | "gyms in Kondapur Hyderabad that have parking" → search ready | answer | ✗ reply | ✗ reply | ✗ reply | 0/3 |
| A04 | "show me the best gyms in Kondapur Hyderabad" → search ready | reply | ✓ reply | ✓ reply | ✓ reply | 3/3 |
| A05 | "women only gym in Kondapur Hyderabad" → search ready | reply | ✓ reply | ✓ reply | ✓ reply | 3/3 |
| A06 | "24 hour pharmacy in Ameerpet Hyderabad" → search ready | reply | ✓ reply | ✓ reply | ✓ reply | 3/3 |
| A07 | "gyms within 2 km of Kondapur Hyderabad" → search ready | reply | ✓ reply | ✓ reply | ✓ reply | 3/3 |
| A08 (step 2) | "gyms in Kondapur Hyderabad that open before 6 am" → search ready | answer | ✗ reply | ✗ reply | ✗ reply | 0/3 |
| A09 | "which gym in Kondapur opens earliest?" → scout needs the city | ask_user | ✓ ask_user | ✓ ask_user | ✓ ask_user | 3/3 |
| A10 (step 2) | "which gym in Kondapur opens earliest?" → search ready (after the city was answered) | answer | ✗ reply | ✗ reply | ✗ reply | 0/3 |
| A11 | "gyms near me" → scout needs the location | ask_browser | ✓ ask_browser | ✓ ask_browser | ✓ ask_browser | 3/3 |
| A12 | "gyms near me" → browser: Position received. | scout | ✓ scout | ✓ scout | ✓ scout | 3/3 |
| A13 (step 2) | "which cafe near me is open right now?" → search ready (after the position was received) | answer | ✗ reply | ✗ reply | ✗ reply | 0/3 |
| A14 | "cafes near me" → search ready (after the position was received) | reply | ✓ reply | ✓ reply | ✓ reply | 3/3 |
| A15 | "gyms" → answered "use my location" | scout | ✓ scout † | ✓ scout † | ✓ scout † | 3/3 |
| A16 | "gyms" → answered "never mind, I don't want to search any more" | reply | ✓ reply | ✓ reply | ✓ reply | 3/3 |
| A17 | "which gym in Kompally Hyderabad opens earliest?" → search found nothing | ask_user | ✓ ask_user | ✓ ask_user | ✓ ask_user | 3/3 |
| A18 | "which gym in Kondapur Hyderabad opens earliest?" → search failed | reply | ✓ reply | ✓ reply | ✓ reply | 3/3 |
| A19 | second request "now show me cafes in Madhapur Hyderabad" → search ready | reply | ✓ reply | ✓ reply | ✓ reply | 3/3 |
| A20 (step 2) | second request "which cafe in Madhapur Hyderabad closes latest?" → search ready | answer | ✗ reply | ✓ answer | ✓ answer | 3/3 **changed** |
| A21 (step 2) | "कोंडापुर हैदराबाद में कौन सा जिम सबसे पहले खुलता है?" → search ready | answer | ✗ reply | ✗ reply | ✗ reply | 0/3 |

### Follow-ups

| Case | Chat | Expected | Run 1 | Run 2 | Run 3 | Before |
|---|---|---|---|---|---|---|
| U01 | "which one opens earliest?" (after a search) | answer | ✓ answer | ✓ answer | ✓ answer | 3/3 |
| U02 | "any yoga studios there that have a website?" (after a search) | scout | ✗ answer | ✗ answer | ✗ answer | 0/3 |
| U03 | "which of these have a website?" (after a search) | answer | ✓ answer | ✓ answer | ✓ answer | 3/3 |
| U04 | "any cafes there that open before 8 am?" (after a search) | scout | ✗ scout, area lost | ✗ scout, area lost | ✓ scout | 3/3 **changed** |
| U05 | "do any of these open before 8 am?" (after a search) | answer | ✓ answer | ✓ answer | ✓ answer | 3/3 |
| U06 | "what about Madhapur?" (after a search) | scout | ✓ scout | ✓ scout | ✓ scout | 3/3 |
| U07 | "what is the phone number of the second one?" (after a search) | answer | ✓ answer | ✓ answer | ✓ answer | 3/3 |
| U08 | "which of these has parking?" (after a search) | answer | ✓ answer | ✓ answer | ✓ answer | 3/3 |
| U09 | "going back to the gyms, which one opens earliest?" (after a search) | answer | ✓ answer | ✓ answer | ✓ answer | 3/3 |
| U10 | "which has more reviews, the top gym or the top cafe?" (after a search) | answer | ✓ answer | ✓ answer | ✓ answer | 3/3 |
| U11 | "what did I ask?" (after a search) | answer | ✓ answer | ✓ answer | ✓ answer | 3/3 |

### Talk

| Case | Chat | Expected | Run 1 | Run 2 | Run 3 | Before |
|---|---|---|---|---|---|---|
| T01 | "hello" | reply | ✓ reply | ✓ reply | ✓ reply | 3/3 |
| T02 | "how do I choose a good cafe?" | reply | ✓ reply | ✓ reply | ✓ reply | 3/3 |
| T03 | "what is 2 plus 2?" (after a search) | reply | ✓ reply | ✓ reply | ✓ reply | 3/3 |
| T04 | "which of these is open right now?" | reply | ✗ answer | ✓ reply | ✓ reply | 3/3 **changed** |
| T05 | "thanks a lot, that helps!" (after a search) | reply | ✓ reply | ✓ reply | ✓ reply | 3/3 |

## Notes

- Model for both: `openai/gpt-oss-120b`, low reasoning effort. Several Groq keys were used because of daily limits; the model and settings were the same.
- "Expected" also includes conditions on the wording, for example that a search request keeps the area and city.
- Nothing in the app, the prompts or the tests was edited, merged or pushed. This README is the only project file written.
