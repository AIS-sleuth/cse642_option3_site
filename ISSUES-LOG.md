# Issues log: local run and Google Cloud deploy

Problems found while getting this repo from the class starter to a working local run and a Cloud Run +
Supabase deploy, what caused each one, and how it was fixed. Newest section last. Add new rows as you go.

Status: **Fixed** (in the code or the scripts), **Decision** (a choice, not a bug), **Workaround** (a
step you run by hand), **Open**.

## Local run (Docker Desktop on Windows)

| # | What happened | Cause | Fix | Status |
|---|---|---|---|---|
| L1 | `docker compose up` failed: "port 5433 is already allocated". | An old compose project from 3 weeks earlier (`cse642-agentic-app`) restarted by itself with Docker Desktop and held the ports. | `run-local.ps1` / `run-local.sh` pick free ports automatically; `.\run-local.ps1 clean` also stops other compose projects holding those ports. By hand: `docker compose -p cse642-agentic-app down --rmi all`. | Fixed |
| L2 | No single command to start, stop or clean the local app. | The starter only documented raw `docker compose` commands. | Added `run-local.ps1` and `run-local.sh` at the repo root with modes `dev`, `prod`, `stop`, `clean`, `reset`, `test`. | Fixed |
| L3 | The coach asked for an OpenRouter key and it wasn't clear where to put it. | The starter expected `OPENROUTER_API_KEY` in `backend/.env`. | No key is stored in the code, `.env` or on the server. `/coach` asks for the key and keeps it in the browser tab's sessionStorage (cleared when the tab closes). | Decision |
| L4 | Error "The model call failed: HTTPStatusError" with no detail. | The backend hid the provider's status code and message. | Errors now show the status code, the model and the provider's own message, with a hint (402 = credit, 401 = bad key, 429 = rate limit). | Fixed |
| L5 | OpenRouter 402: "You requested up to 65536 tokens, but can only afford 16000". | Each request reserved the model's maximum reply length against the account's credit. | Replies capped: `MAX_TOKENS` 4,000 for OpenRouter, 16,000 for Anthropic (`backend/app/career/llm.py`). | Fixed |
| L6 | Wanted to use an existing Anthropic (Claude) account instead of OpenRouter. | Only OpenRouter was supported. | Added the Anthropic SDK; the key's prefix picks the provider (`sk-ant-` = Anthropic, `sk-or-` = OpenRouter). Rebuild the backend image after pulling (`anthropic` was added to `pyproject.toml`). | Fixed |
| L7 | "Meaning match needs an OpenRouter key" with an Anthropic key. | Anthropic has no embeddings API; Meaning match embeds with `openai/text-embedding-3-small` through OpenRouter. | Optional second key in Settings used only for Meaning match. Rule: Meaning match always needs an OpenRouter key; everything else works with either key. | Decision |
| L8 | No idea what a run cost, and matched roles had no job links. | Not shown by the starter. | A "Last run" line shows tokens and cost; matches show the job's link (found in the pasted text or typed in). | Fixed |
| L9 | "Roles that fit" only showed demo rows. | No real jobs saved yet; the demo rows had nowhere to go. | Demo rows link back to Jobs & Roles; **Read from link** fetches a job page from a URL (one page, private addresses refused). | Fixed |
| L10 | Settings > "Test API key" did nothing useful. | The button passed the click event instead of the key. | `onClick={() => testApiKey()}`. | Fixed |
| L11 | The API key disappeared when opening Settings. | The "Change" link cleared the key, and the key lived only in page memory (lost on reloads). | "Change" now opens Settings; keys are kept in sessionStorage; "Forget my keys now" clears them. | Fixed |
| L12 | Some free OpenRouter models failed on structured replies. | They don't support JSON mode (`response_format`). | The backend retries once without JSON mode; the prompt still asks for JSON. | Fixed |
| L13 | Which model is used by default wasn't clear. | One default for every key type. | OpenRouter key: Gemini 3.5 Flash Lite (cheap default). Anthropic key: Claude Opus 5.5. The left nav shows the coaching model and the Meaning match model. | Decision |
| L14 | Code comments said "graph" without saying which. | Ambiguous wording from the starter. | Comments now say "LangGraph graph". | Fixed |

## Repository

| # | What happened | Cause | Fix | Status |
|---|---|---|---|---|
| R1 | Leftover names from the class repo (`cse642-agentic-app`). | Copied from the starter. | Renamed to `cse642_option3_site` in `AGENTS.md`, `supabase/config.toml` and the README "Get started" clone URL. Older class-tag sections still point to the class repo on purpose. | Fixed |
| R2 | Shell scripts committed from Windows could break or refuse to run in Cloud Shell. | Windows line endings (CRLF), and Windows Git doesn't mark files executable. | `.gitattributes` keeps `*.sh` in LF; run `git update-index --add --chmod=+x deploy/cloudrun.sh run-local.sh` once before committing. | Fixed |
| R3 | Wanted to keep a known-good local version while testing the cloud deploy. | One branch for everything. | Cloud work on branch `gcp-deploy`; `main` stays the version that runs locally. Merge `gcp-deploy` into `main` once the cloud site works. Same code runs both ways; only `DATABASE_URL` differs. | Decision |

## Google Cloud + Supabase deploy

| # | What happened | Cause | Fix | Status |
|---|---|---|---|---|
| G1 | Supabase tables had to be created by hand in the SQL Editor. | Manual step in the first DEPLOY.md. | `./deploy/cloudrun.sh migrate` (part of `setup`) runs the migrations with `psql`, and skips them when the `cse642` tables already exist (the migrations are not safe to run twice). | Fixed |
| G2 | Long coaching replies could be cut off. | Cloud Run and nginx stopped requests after 300 s. | Both raised to 600 s (`--timeout=600`, `proxy_read_timeout 600s`). | Fixed |
| G3 | `setup` failed: "Project 'cse642-option3-site' not found or permission denied". | The example project ID from the instructions was used; the real ID is `cse642-final-option3`. | Use the real ID. It is now recorded in `deploy/project.env`, and the script checks the ID first and lists the IDs you do have. | Fixed |
| G4 | "PROJECT_ID: set PROJECT_ID to your GCP project ID" after `git pull` said "Already up to date". | `deploy/project.env` was only on the laptop; it hadn't been pushed to GitHub yet. | Push from the laptop, then `git pull` in Cloud Shell. Until then: `export PROJECT_ID=cse642-final-option3 REGION=us-central1`. | Workaround until pushed |
| G5 | "The Supabase URL is missing from the code." | By design: the connection string contains the database password. | `setup` asks for the Supabase **Session pooler** string (Connect button, port 5432) and stores it in Secret Manager as `career-database-url`. Not the Direct connection (IPv6 only) or port 6543. | Decision |
| G6 | Where to set the Supabase region. | Chosen only when the project is created. | It's on the New project form; it can't be changed later and doesn't need to be. The pooler hostname shows the region. | Decision |
| G7 | Cloud Build 403: compute service account lacks `storage.objects.get` on the `_cloudbuild` bucket. | New Google Cloud projects no longer give the default compute service account broad rights, and Cloud Build runs as that account. | `gcloud projects add-iam-policy-binding cse642-final-option3 --member=serviceAccount:98393583599-compute@developer.gserviceaccount.com --role=roles/cloudbuild.builds.builder --condition=None`, wait a minute, then `./deploy/cloudrun.sh deploy`. The script now grants this itself on a fresh project. | Fixed |
| G8 | Build log warnings: "Running pip as the 'root' user…" and "A new release of pip is available". | pip's standard notices inside a Docker build. Not errors: the build carried on. | Silenced in both backend Dockerfiles (`PIP_ROOT_USER_ACTION=ignore`, `PIP_DISABLE_PIP_VERSION_CHECK=1`). | Fixed |
| G9 | Deploy succeeded, but `/api/health` said `"db": false` while `"checkpointer": "postgres"`. | Logs (`./deploy/cloudrun.sh logs`) showed `EMAXCONNSESSION max clients reached in session mode - pool_size: 15`. Supabase's free Session pooler allows 15 connections; the backend opened two pools of 4 per server, so an old and a new server during a deploy (or two servers under load) used them all, and the health check's own connection was refused. | The checkpointer and the Store now share one pool per server, at most 3 connections and down to 1 when idle (`backend/app/career/graph.py`, `DB_POOL_MAX` to change). Health check timeout also raised to 5 s with the reason logged (`backend/app/storage.py`). | Fixed, verified 2026-12-11: `"db": true` after redeploy |
| G10 | **Read from link** works locally but fails on the Cloud Run site for a LinkedIn job link; the profile works. | LinkedIn asks visitors from cloud data centers (Google Cloud addresses) to sign in, but lets home internet see public job pages. Confirmed with `curl` from Cloud Shell. Indeed and Glassdoor often do the same. The app doesn't sign in to sites, by design. | Paste the job text for LinkedIn, or use the company's own career page link ("Apply on company website"; Greenhouse, Lever and Workday pages usually work). The Jobs page now explains this next to Read from link, a redirect to a sign-in page (LinkedIn's `/authwall`) gives a clear "paste instead" message instead of reading the login page, and failures are logged as `[jobs/fetch] <site>: <reason>`. Also noted in README and DEPLOY.md. | Known limitation (explained on the site) |

## Sign-in (accounts)

| # | What happened | Cause | Fix | Status |
|---|---|---|---|---|
| A1 | No login: every visitor shared the same saved jobs, resumes and profile (`owner = "me"`). | The class starter had one shared owner. | Sign-in with Google Identity Platform (branch `auth`): the backend checks each request's sign-in token and makes the account the owner of all data; sessions are tied to the account; Settings > Account has Sign out and Delete account. On only when the backend has `AUTH_PROJECT_ID` (`./deploy/cloudrun.sh auth`). Setup steps: DEPLOY.md section 5. | Fixed in code; console setup pending |
| A2 | Which sign-in methods to offer. | Google, email and password, or both. | **Google only** for now (chosen 2026-12-12): one button, Google handles passwords and email checks. Both are supported by the code: enable Email / Password in Identity Platform > Providers, then `AUTH_PROVIDERS=google,password ./deploy/cloudrun.sh auth`. Back to Google only: `AUTH_PROVIDERS=google ./deploy/cloudrun.sh auth`. No redeploy needed. | Decision |
| A3 | Would sign-in make local testing hard? | | No: local runs have no `AUTH_PROJECT_ID`, so there is no sign-in locally (one shared user, as before) and the tests always run with sign-in off. Optional local sign-in: DEPLOY.md section 5, "Sign-in on your laptop". | Decision |
| A4 | `.\run-local.ps1 test`: 11 job-matching tests failed ("assert 0 >= 8"). | The test container got only `backend/`, not `data/jobs` with the 8 demo postings. Not related to sign-in. | `run-local.ps1` / `run-local.sh` mount `data/` and set `JOBS_DIR`, like docker compose. | Fixed |

## Deployed

- 2026-12-11: first deploy of branch `gcp-deploy` to project `cse642-final-option3`.
  Site: https://career-frontend-hd56vtxqka-uc.a.run.app/coach
- 2026-12-11: redeploy with the G9 pool fix. Health: `"db": true`, `"checkpointer": "postgres"`.
  (`./deploy/cloudrun.sh logs` still shows the earlier EMAXCONNSESSION lines for a day; check their timestamps.)

## Still open

- Try `/coach` on the live site with a real key (profile, Read from link, Meaning match).
- Push the latest laptop changes on `gcp-deploy` (`deploy/project.env`, the G3, G7, G8 and G9 fixes, this log), then `git pull && ./deploy/cloudrun.sh deploy` in Cloud Shell.
- Custom domain (DEPLOY.md step 3) not set up yet.
- Sign-in (A1): deploy branch `auth`, do the console steps in DEPLOY.md section 5 (Google provider only), then `./deploy/cloudrun.sh auth`. Until then every visitor still shares the same data.
