# Putting the demo online

This is how to host ClaimsPilot on Vercel with a Postgres database, so a link can be shared
with people who will run real model calls on your API key.

The configuration in this repository follows the Vercel documentation as of November 2026. It
has been tested locally in the same shape (demo mode, Postgres storage, streamed reviews); the
deployment itself has to be done from your own Vercel account.

## What changes when it is hosted

| | Local | Hosted |
|---|---|---|
| Storage | `claimspilot.db` (SQLite) | Postgres, from `DATABASE_URL` |
| Who sees what | one shared workspace | a separate sandbox per browser |
| Model spend | unlimited | capped per visitor and per day |
| How it starts | `claimspilot serve` | Vercel loads `app.py` |

Demo mode switches on by itself on Vercel. Nothing in the code path differs otherwise.

## Steps

1. **Put the project on GitHub.** `.env` and `*.db` are already in `.gitignore`. Before the first
   push, run `git status` and confirm neither is listed.

   ```bash
   git init && git add . && git commit -m "ClaimsPilot AI"
   git remote add origin https://github.com/<you>/claimspilot-ai.git
   git push -u origin main
   ```

2. **Create a separate API key for the demo.** In the Claude Console, make a workspace for the
   demo, set a monthly spend limit on it, and create a key inside it. A shared link should never
   run on your main key. If the key is ever exposed, you revoke one workspace key and nothing else.

3. **Import the repository in Vercel.** New Project, pick the repository, deploy. Vercel detects
   FastAPI from `pyproject.toml` and loads the app from `app.py`. No build settings are needed.

4. **Add a database.** In the project, open Storage, add Neon (Postgres) from the Marketplace on
   its free plan, and connect it to the project. This sets `DATABASE_URL`, which the app picks up.
   Choose a database region near the Vercel function region, so each query is a short hop.

5. **Set environment variables** (Project Settings, Environment Variables):

   | Variable | Value |
   |---|---|
   | `ANTHROPIC_API_KEY` | the demo key from step 2 |
   | `CLAIMSPILOT_AUTHOR_NAME` | your name, shown in the footer |
   | `CLAIMSPILOT_AUTHOR_URL` | your LinkedIn profile (optional) |
   | `CLAIMSPILOT_REPO_URL` | the GitHub repository (optional) |
   | `CLAIMSPILOT_DEMO_DAILY_BUDGET_USD` | optional, default `2.0` |
   | `CLAIMSPILOT_DEMO_RUNS_PER_VISITOR` | optional, default `15` |

6. **Redeploy**, so the new variables and the database are picked up.

7. **Check it.** Open the link:
   - the header shows no "Offline baseline" label;
   - "Try a claim" runs CLM-1006, stops at the coverage sign-off, and finishes after you sign;
   - each model step names its model, and the strip under the steps shows calls, tokens and cost;
   - a different browser does not see the first one's review.

## What protects your key

- The key stays on the server. The browser never receives it.
- Each visitor gets 15 model runs a day. After that their runs use the offline rules baseline, and
  the page says so.
- All visitors together share a daily budget (default $2). Past it, everyone is on the baseline
  until the next day (UTC). One real review of CLM-1006 with the default routing cost 1.6 cents,
  so the default covers on the order of a hundred reviews a day.
- A run is counted against the budget when it starts, with an estimate of its cost, and settled at
  its real cost when it ends. A burst of parallel requests cannot all slip past the check.
- The per-visitor count is a courtesy limit: clearing cookies starts a new count. The daily budget
  and the spend limit on the Console workspace are what bound the cost.
- Visitors can only run the seeded synthetic claims and ask questions about them. Questions are
  capped at 1,000 characters and six agent steps.

## What visitors can and cannot do

- Everything a visitor runs, approves or edits is stored under a random cookie and is invisible to
  other visitors. It is deleted after seven days. "Reset my sandbox" in the footer clears it at once.
- Editing a client's workflow rules changes the visitor's own copy only.
- The cookie isolates strangers sharing a link. It is not a login.

## If something is off

| Symptom | Likely cause |
|---|---|
| Header says "Offline baseline" | `ANTHROPIC_API_KEY` is missing, or the day's budget is used up. Hover the label for the reason. |
| Footer warns that no database is connected | `DATABASE_URL` is not set. The app is using a temporary file, and a paused review can be lost. Connect the database and redeploy. |
| A review errors after about two minutes | The function time limit in `vercel.json` (`maxDuration`). A review normally takes 10 to 20 seconds. |
| Model calls fail with a 400 | A model name in `config/routing.toml` is not available to your key. |

## Trying the hosted behaviour locally

```bash
CLAIMSPILOT_DEMO_MODE=true claimspilot serve
# with Postgres instead of the SQLite file:
CLAIMSPILOT_DATABASE_URL=postgresql://user:password@localhost/claimspilot CLAIMSPILOT_DEMO_MODE=true claimspilot serve
```

The storage tests run against Postgres when `CLAIMSPILOT_TEST_DATABASE_URL` points at a database
that can be wiped. CI provides one.

## Other hosts

Nothing here is specific to Vercel except `app.py`, `vercel.json` and the automatic demo mode.
On a host with a long-running process (Render, Fly, a container), run `claimspilot serve`, set
`CLAIMSPILOT_DEMO_MODE=true` and `CLAIMSPILOT_DATABASE_URL`, and the behaviour is the same.
