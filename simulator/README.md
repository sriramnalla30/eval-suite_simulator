# Scout simulator

A fake user that drives the real Scout chat page. Three pages:

1. **Test cases** (`/`): 5 happy-flow and 5 ambiguity cases, each with the messages the fake user will type, what is expected, and its last result. Press **Run** on a card for one case, or **Run all** at the right end of a group's title row to run that group's cases one after another. The top bar has **Open Scout app**, the only link between the two projects (the app itself never links to the simulator).
2. **Run page** (`/run/<id>`): an exact copy of the app's page (`ui/` is a byte-for-byte copy of `Place_Discover_Negotiating-AGENT/static/`), so you see what a real user sees. The fake user types letter by letter, reads the coordinator's questions, answers them, and is then checked. A small card at the bottom-left shows progress, Pause, Stop and the checks. In a Run all batch the next case opens by itself after 5 seconds (Cancel queue stops it).
3. **All runs** (`/runs`): every run, newest first, with totals (total, passed, failed, errored), filters, and an **Open** button per row. Open shows that run's saved chat in the app's page, read-only, with the coordinator's thinking and the final arguments (`/chat/<chat id>`). **Timeline** shows the same run as plain steps: who talked to whom, what each was given and what it returned, grouped by turn (`/timeline/<chat id>`).

4. **Evals** (`/evals`): one row per chat session, one compact result per eval. A card per eval at the top shows its counts and runs it on every session not yet run; press a result to open a side drawer with what was checked (the request, the judge's critique, the coordinator's memory). Press an eval's card or column title to focus the filters on that eval. Each eval says what it checks (Stated details: only the first scout call of the session; Helpful conversation: the whole chat as the person saw it, checked by a judge model against the data behind every list, one verdict per session; Hand-off arguments: every turn where the coordinator handed work to the scout agent or the answer agent, judged turn by turn (a chat passes only when every checked turn passes; its drawer shows one card per turn); Near me detected: the scout's first call for every message, a judge model on the person's words against the scout's report; Browser asked: every step where the scout asked for the location, a rule with no judge model; Answer agent called: every model call of the coordinator, whether it should have called answer_agent there and whether it did, not whether the answer is right). A result **Does not apply** means the eval had nothing to check in that session. The page lists every chat in Langfuse under "production" (the deployed app) and "development" (the app on this computer, port 8000), and **runs every eval by itself** on each chat once its whole trace is in Langfuse (all turns ended, 90 seconds quiet); see "Auto-run" in `evals suit/evals.md`. Every Gemini judge uses the same keys in turn: the app's `GEMINI_API_KEY`, `EVAL2_GEMINI_KEY`, then `EVAL_GEMINI_KEYS` (comma-separated keys of other accounts), from the environment or the app's `.env`; a key at its daily limit is skipped. `JUDGE_MODEL` in the environment overrides the `.env` one for Evals 1, 4, 5 and 7. A run that failed because every key reached its daily limit waits for the reset (midnight Pacific time) and is then tried again. Each session also has your own note (**+ Add note**, under its title): free text up to 10,000 characters, saved as you type and shown on the row, kept on this machine only in `data/notes.json` (not in git).

To add an eval to the page: write a function that turns its results into drawer items and a function that evaluates one session, then add one entry to `EVALS` in `server.py`. The page itself needs no change.

## Run it

Start the app first (it is the thing under test), then the simulator:

```powershell
cd ..\Place_Discover_Negotiating-AGENT ; .\.venv\Scripts\python -m app.server     # http://127.0.0.1:8000
cd ..\simulator ; .\start.ps1                                                       # http://127.0.0.1:8100
```

`APP_URL` points the simulator at another app instance (default `http://127.0.0.1:8000`). `SIM_PORT` changes the simulator's port.

The app answers only signed-in accounts, so the simulator signs in as `APP_EMAIL` / `APP_PASSWORD`. `start.ps1` fills them from the first account in `SEED_USERS` of the app's `.env` when they are not set.

## Coordinator routing: background runs

The `routing` group of `cases.json` holds "search, then recommend" requests. Each says which agents the coordinator should call, in order (`expect.route`: scout_agent, then answer_agent). These run without a browser, several at once, and the evals start by themselves after each one. They have no cards on the Test cases page yet; the results show on **All runs** and **Evals**.

With the app and the simulator running:

```powershell
# start all routing cases (3 at a time, every eval)
Invoke-RestMethod -Method Post http://127.0.0.1:8100/api/batch -ContentType 'application/json' -Body '{"group":"routing"}'
# progress, and each chat's eval results so far
(Invoke-RestMethod http://127.0.0.1:8100/api/batch).cases | ConvertTo-Json -Depth 5
```

The body may also have `"ids": ["routing-1"]` (only these cases), `"parallel": 6` (1 to 12 at once) and `"evals": false` or a list such as `["ask_browser"]`.

A run passes when the search finished, the agents were called in the expected order and answer_agent answered. **Errored** means something broke (the app, the model's limit, the place search), so it says nothing about routing; errored runs get no evals. The evals wait until the chat is in Langfuse, so tracing must be on in the app under test, and they run one at a time (rule-only ones first): a judge model that has reached its limit holds back the ones behind it.

## What is checked

For each run the simulator reads the app's event stream and checks: the scout agent's decisions in order (`ready`, or `needs_input` then `ready`), how many questions the coordinator asked, which details the first question was about, that the final result has a map pin (lat and lng), and that business, area and city are what the fake user said. A case passes only if every check holds. A model error (for example a rate limit) shows as **Errored**, not Failed.

## Files

| File | Purpose |
|---|---|
| `cases.json` | The test cases: what the fake user types and what is expected. Edit it to add cases. A case may have `position` for the fake device when the app asks for the person's location: `granted` (gives a position), `denied` (Block, the default), `timeout` (never finds the person), `silent` (the popup is ignored). `expect` may have `browser` (how many times the app asks the device) and `aroundYou` (the search runs around the person). |
| `server.py` | Serves the dashboard and run page, forwards `/api/chat` to the app, keeps the simulator's own history and results. |
| `sim.js` | The fake user (typing, answering, checking). Injected into the run page at serve time, so `ui/` stays an exact copy. |
| `batch.py` | The background fake user: runs routing cases against the app's API, several at once, and checks which agents were called. |
| `dashboard.html`, `dash.js`, `dash.css` | The test-case dashboard (`dash.css` styles the All runs page too). |
| `runs.html`, `runs.js` | The All runs page. |
| `timeline.html`, `timeline.js`, `timeline.css` | The timeline page of a saved chat. |
| `replay.js` | Opens a saved chat read-only (injected into the app's page at `/chat/<id>`). |
| `ui/` | Copy of the app's page. After changing the app's UI, copy `static/*` here again. |
| `data/` | Simulator chats (`chats/`), every run (`runs.json`, newest 500) and each case's last result (`results.json`). Not the app's data. |

Each run uses the real app and the real model, so it spends model quota. The fake user's script is fixed, not model-written, so the same case is a fair repeat test.
