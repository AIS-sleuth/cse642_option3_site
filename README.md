# Career Companion

Your own AI career coach, running on your computer. Build a profile from your resume, paste the
job descriptions you find, see which roles fit and what to learn, get a resume tailored to a job
(approved by you before it is saved), and practise a five-question mock interview. Everything is
still there next week.

Built across **CSE 642, Agentic AI and Applications** at CSTU with LangGraph. Tag `S12-end` is the
product release.

## Run it on Google Cloud

The live site runs on Google Cloud Run (two containers: frontend and backend) with a Supabase
Postgres database. You deploy it from Cloud Shell in your browser; nothing to install. Secrets stay
in Google Secret Manager, never in this repo. Full steps: **[DEPLOY.md](DEPLOY.md)**.

In short, after creating a Supabase project, in Cloud Shell (the project ID and region are in `deploy/project.env`):

```bash
git clone -b gcp-deploy https://github.com/AIS-sleuth/cse642_option3_site.git && cd cse642_option3_site
./deploy/cloudrun.sh setup     # first time; later: git pull && ./deploy/cloudrun.sh deploy
```

## Get started

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/) (running) and Git. Nothing else.

**One command:** from the repo folder run `.\run-local.ps1` (Windows PowerShell) or `./run-local.sh`
(macOS, Linux, Git Bash). It checks Docker, builds, waits until the app answers and opens the browser.
Add `prod` to run the production images Cloud Run uses, `stop` to stop, `clean` to stop and remove
this project's Docker images (keeps data), `reset` to delete the local data, `test` to run the tests.
If Windows blocks it: `powershell -ExecutionPolicy Bypass -File .\run-local.ps1`.

**API key (optional): OpenRouter or Anthropic.** The coach uses an AI model; real models are paid through
your own account: an [OpenRouter key](https://openrouter.ai/keys) (`sk-or-…`) reaches any model, an
[Anthropic key](https://console.anthropic.com/settings/keys) (`sk-ant-…`) calls Claude directly (a claude.ai
subscription is not an API key). Set a spending limit on the account. When the chosen model needs a key,
the coach page asks for it at the top. It is kept in that browser tab's sessionStorage (it survives a
refresh and is erased when you close the tab), sent only with your requests, and never saved on the server. No key? Press **Use Offline demo instead**: free, private,
sample answers. Never put a key in a file in this repo.

This code was originally forked from the repo at https://github.com/pingwu/cse642-agentic-app.git to https://github.com/AIS-sleuth/cse642_option3_site.git

```bash
git clone https://github.com/AIS-sleuth/cse642_option3_site.git career-companion
cd career-companion
docker compose up --build
```


The first start takes a few minutes. Then open **http://localhost:5173/coach**.

1. **Settings**: pick a model. **Offline demo** is free and private (nothing leaves your computer);
   any other model needs your own [OpenRouter key](https://openrouter.ai/keys) and a spending limit
   on your OpenRouter account. Press **Test API key**.
2. **Create Profile from Resume**: upload or paste your resume, or answer six questions.
   **Select & Confirm Profile**: check which resume your profile came from, then press **Match Profile to Roles**. Optionally upload several resume versions (PDF, Word .docx, .txt or .md), for example one per
   kind of role. They are stored in your database (table `cse642.resumes`, created automatically), and
   Match Profile to Roles shows the best resume for each role; Update Resume for Role and the STAR stories page start from it.
3. **Match Profile to Roles**: paste a job's link and press **Read from link** (or paste the description
   itself), check the text, press **Save this job**, then **Match my profile**. The app reads one
   page only when you ask, and never crawls. Sites that need a login or block apps (LinkedIn,
   Indeed) won't read: paste the text for those. On the Google Cloud site this happens more often
   (LinkedIn asks cloud servers to sign in even when your laptop can read the same link).
4. **Update Resume for Role**: pick a job, tailor, read the flags, edit, approve.
5. **STAR for Interview & Update Resume**: pick a job (or press **STAR stories** next to a saved job). The coach finds the
   job's 3 greatest needs and drafts a STAR story and a resume line for each, to help you brainstorm.
   They may go beyond your profile to jog your memory: fill in every [bracket] with real details and
   keep only what is true. Works with an OpenRouter or Anthropic key (Offline demo gives templates).
6. **Interview Prep**: pick a job and answer five questions. Read your scorecard.

The banner at the top always suggests the next best step.

| Need | Do this |
|---|---|
| Stop (keep your data) | `docker compose down` |
| Port already in use | `FRONTEND_PORT=15173 BACKEND_PORT=18000 docker compose up` (PowerShell: `$env:FRONTEND_PORT=15173; $env:BACKEND_PORT=18000; docker compose up`), then open http://localhost:15173/coach |
| Move to another computer or a new clone | **Settings → Export**, then **Settings → Import** there |
| Upgrade from an earlier tag, keeping your data | `git fetch --tags && git checkout S12-end && docker compose up --build`. Do not run `docker compose down -v`: that deletes your data. |
| Start completely fresh (deletes everything) | `docker compose down -v` |

**Privacy.** Your data lives in the Postgres database inside Docker on your computer. When you pick a
model, your resume, answers and job descriptions are sent to that model through OpenRouter. Your
key is used only for your own requests and is never saved. An export file holds your resume: keep it private.

## How it is built (Sessions 9 to 12)

```
left panel:   Profile        Jobs & Roles       Resume          Interview         (Settings)
                 |                |                |                |
parent graph: recall -> [profile] -> [jobs]     [resume]        [interview] -> remember -> supervisor
                         subgraph    subgraph    subgraph         subgraph       (Store)     (next step)
```

| Where | What |
|---|---|
| `backend/app/career/graph.py` | the four section subgraphs and the parent graph that routes to them |
| `backend/app/career/memory.py` | `recall` and `remember` (the Store, namespace `("user", "local")`) and the `supervisor` |
| `backend/app/career/interview.py` | five questions, one `interrupt()` per answer, adaptive difficulty, a scorecard |
| `backend/app/career/resume.py` | Session 11: the bounded resume loop and the approval gate |
| `backend/app/career/jobs.py` | Session 10: the JDs you paste, and word match or pgvector retrieval |
| `backend/app/main.py` | the API, Export and Import |
| `backend/tests/test_mvp.py` | the end-to-end run: profile, JD, match, resume, interview, then a restart |

Run the tests (no key, no Docker): `cd backend && uv run pytest`. With the database from
`docker compose up`, `TEST_DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5433/postgres uv run pytest`
also runs the restart tests.

## Subgraphs, a supervisor and memory that lasts (tag `S12`, Session 12)

- **One subgraph per section.** Each section is its own compiled graph, run inside one parent node.
  The parent node returns only what the subgraph changed: added directly, a subgraph hands back its
  whole State and every `operator.add` list would be appended twice.
- **The supervisor** reads State after every run and proposes the next best step as a banner. The left
  panel still routes; the supervisor only suggests.
- **The interview** picks a question in one node and pauses for your answer in the next, so resuming
  never changes the question.
- **Two memories.** The checkpointer remembers one thread. The Store remembers you across threads:
  profile, approved resumes and scorecards. A new session recalls them.
- **Your data travels.** Export and Import in Settings. Migrations only add tables, so an upgrade in
  place keeps everything.

## Resume tailored to a job, approved by you (tag `S11`, Session 11)

Session 11 opens the **Resume** section. Pick a job you saved; the graph tailors your resume to it in a
bounded loop, then **pauses and waits for you**:

1. `write_resume` rewrites the draft (offline: it appends the JD keywords still missing).
2. `score_resume` measures **keyword coverage**: the share of the JD's skills the draft mentions. Plain
   code, the same every time. It also runs a **fact check**: skills the draft claims that neither your
   profile nor your original resume backs.
3. The loop stops at **85% coverage or after 3 rounds**, whichever comes first.
4. `review_resume` calls `interrupt()`. You see the draft, the score, what changed and any flags, and you
   approve, edit or reject. **Flags block approval**: edit the claim out, or add the skill to your profile
   only if you truly have it.
5. Only `save_resume`, after you approve, writes to `approved_resumes`.

The pause is kept by the Postgres checkpointer: close the tab, restart the app, and approve tomorrow.

| Where | What |
|---|---|
| `backend/app/career/resume.py` | the five resume nodes, coverage, the fact check, the loop's exit |
| `backend/app/career/graph.py` | `route_request` at START sends a resume request into the loop |
| `backend/app/main.py` | `/api/resume/start`, `/api/resume/decide` (`Command(resume=...)`), `GET /api/resume` |
| `backend/tests/test_resume_loop.py` | the loop stops at 3, nothing saved before approval, edits kept, flags block approval |

## Job matching with parallel fan-out (tag `S10`, Session 10)

Session 10 matches your profile against **the job descriptions you found**. At
http://localhost:5173/coach, paste each job description (JD) and press **Save this job**: it is read
(title, company, skills), embedded when you gave your OpenRouter key, and stored in Postgres
(`job_postings`, pgvector). The graph then finds your closest saved JDs, scores every one **in
parallel**, and ranks them: the roles that fit you, the skills you have, the ones to learn, and
three first steps.

```bash
git clone --branch S10 https://github.com/pingwu/cse642-agentic-app.git
```

| Where | What |
|---|---|
| `backend/app/career/jobs.py` | saving a pasted JD, the job store (Postgres in Docker, memory in tests) and the two retrievers |
| `backend/app/career/graph.py` | `retrieve_roles`, then `fan_out_gaps` sends one `score_gap` per JD (`Send`), then `rank_roles` |
| `backend/app/career/state.py` | `gap_results` has an `operator.add` reducer: parallel branches append, none overwrites |
| `supabase/migrations/20261205000000_job_postings.sql` | one row per owner and JD, with a `vector(1536)` embedding |
| `data/jobs/` | eight fictional demo postings, used only until you save your own |
| `backend/tests/test_saved_jobs.py` | save then retrieve, owners kept apart, no vector or key in State |
| `backend/tests/test_session_durability.py` | cost per run, picking a session back up, and (with `TEST_DATABASE_URL`) a profile that survives a restart |

The page has a left panel: **Profile**, **Jobs & Roles** and **Settings** (Resume and Interview open
in Sessions 11 and 12). Settings shows what your last run cost (tokens × the model's price, as
OpenRouter reports it) and where your text goes: to the model you pick, or nowhere with **Offline demo**.

Your session is saved by LangGraph's **Postgres checkpointer**, so your profile and roles are still
there after a restart; the page remembers which session is yours. Without a database (plain
`uvicorn`, or the tests) it falls back to memory and says so in the left panel.

**Word match** needs no key. **Meaning match** (pgvector) needs your key, both when you save a JD
and when you search. A JD saved without a key stays word-match only; save it again with your key
to embed it. Copy and paste JDs yourself: do not scrape job sites.

The database keeps your JDs and your session between restarts (the graph's checkpointer is in
Postgres too). A database created before Session 10 gets the new table the first time you save a
JD: nothing to reset.

## Career Companion with LangGraph (tag `S09`, Session 9)

Session 9 adds a LangGraph app at http://localhost:5173/coach. Paste a resume **or** answer six
questions; both paths end in the same validated `UserProfile`.

```bash
git clone --branch S09 https://github.com/pingwu/cse642-agentic-app.git
cd cse642-agentic-app
git switch -c my-app
docker compose up --build
```

Pick a model and type your OpenRouter key in the page. No key? Pick **Offline demo**: it reads
`Label: value` lines (try `backend/tests/fixtures/resume.md`) and costs nothing.

| Where | What |
|---|---|
| `backend/app/career/state.py` | the State contract every later session builds on |
| `backend/app/career/graph.py` | nodes, the router, and the wiring |
| `backend/app/career/llm.py` | the only model call; reads model and key from the runtime context |
| `backend/config/models.yaml` | **change models here** (free, cheap default, mid, high end) |
| `backend/tests/test_intake.py` | both paths match; the key never reaches a checkpoint |

Run the tests (no key, no Docker): `cd backend && uv run pytest`.
Open the graph in LangGraph Studio: `uvx --from "langgraph-cli[inmem]" langgraph dev` from the repo root
(uses `langgraph.json`).

Your key is sent with each request and used only inside that request. It goes in the graph's
runtime context, never in State and never in `config["configurable"]`, because LangGraph saves
`configurable` into its checkpoints. A test proves both halves of that sentence.

Improve it and open a pull request (see `AGENTS.md`): merged changes ship in the next session's tag.

## Deploy it: Cloud Run + Supabase (tags `S12-cloud-start` and `S12-cloud-end`)

`S12-cloud-end` is the Session 12 app made ready for production; `S12-cloud-start` is the same code as `S12-end`. See what production needed with `git diff S12-cloud-start S12-cloud-end --stat`:

| File | Why production needs it |
|---|---|
| `frontend/Dockerfile.prod`, `frontend/nginx/default.conf.template` | build the React app once and serve it with nginx; nginx passes `/api` to the backend at `BACKEND_URL` |
| `backend/Dockerfile.prod` (+ `.dockerignore`) | no `--reload`, listens on Cloud Run's `$PORT`, bakes in `data/jobs`, keeps `.env` out of the image |
| `supabase/migrations/20261215000000_cse642_schema.sql` | moves the tables into a `cse642` schema, out of Supabase's public Data API |
| `backend/app/storage.py`, `backend/app/career/jobs.py`, `job_postings.sql` | use `cse642.` table names |
| `docker-compose.prod.yml` | try the production images locally before you deploy |

Try production locally: `docker compose -f docker-compose.prod.yml up --build`, then open http://localhost:8080. Existing local database from an earlier tag? Run `docker compose down -v` once so the new migration applies.

Step-by-step lab (your own private repo, Supabase project, OpenRouter key and Cloud Run services): ping-ai.com, CSE 642 appendix, "Deploy your app: Cloud Run + Supabase". Never commit `.env`, keys, passwords or personal identifiers.

## Run it with Docker (Build Checkpoint 2 starting point)

Needs Docker Desktop (running) and Git. Nothing else to install: Python 3.12, Node 22 and Postgres with pgvector run in containers.

```bash
git clone --branch CP2-start https://github.com/pingwu/cse642-agentic-app.git
cd cse642-agentic-app
git switch -c my-app          # your edits live on your own branch
docker compose up --build     # the first start takes a few minutes
```

Open http://localhost:5173 for your landing page (edit `frontend/src/content.js` and it updates as you save). The chat is at http://localhost:5173/ask: press **Ask**. The status line under the answer shows whether the backend is connected, whether the message was saved to the database, and whether the reply is from the model or a sample (no key). Without a key the app streams a sample reply, so the pipeline still works.

To use a real model, copy `backend/.env.example` to `backend/.env`, paste your OpenRouter key after `OPENROUTER_API_KEY=`, and run `docker compose up` again. Never commit your key (`.env` is git-ignored) and set a spending limit on your OpenRouter account.

Look at the saved messages:

```bash
docker compose exec db psql -U postgres -c "select role, left(content, 60) from public.messages order by id;"
```

| Need | Command |
|---|---|
| Stop (keep your data) | `docker compose down` |
| Start fresh (deletes the database data) | `docker compose down -v` |
| Port already in use | `FRONTEND_PORT=15173 BACKEND_PORT=18000 docker compose up` (PowerShell: `$env:FRONTEND_PORT=15173; $env:BACKEND_PORT=18000; docker compose up`) |

The database starts empty the first time: it enables pgvector and applies `supabase/migrations`. A new migration file only runs on a new database, so after adding one run `docker compose down -v`. Every port listens on this computer only (127.0.0.1).

## Run it without Docker (tag `S03`, Session 3)

Session 3 uses the frozen `S03` tag and runs on your computer directly. It needs Docker, Node 22, [uv](https://docs.astral.sh/uv/), and the [Supabase CLI](https://supabase.com/docs/guides/local-development/cli/getting-started).

```bash
git clone https://github.com/pingwu/cse642-agentic-app.git
cd cse642-agentic-app
git checkout S03
```

```bash
supabase start          # prints the local API, DB and Studio addresses
```

```bash
cd backend
cp .env.example .env    # then paste your OpenRouter key after OPENROUTER_API_KEY=
uv venv --python 3.12 && uv pip install -r pyproject.toml
.venv/bin/uvicorn app.main:app --port 8000
```

```bash
cd frontend             # in a second terminal
npm install && npm run dev
```

Open http://127.0.0.1:5173 and press **Ask**. The answer should appear a few words at a time (Server-Sent Events). Each message is saved to the `messages` table; look at it in Studio at http://127.0.0.1:54323.

## Two ways to build what this course teaches

1. **With an LLM coding agent** (Claude Code, Codex, GitHub Copilot, the Antigravity app). You can
   ask one of these to produce the same career or service-offering result for yourself, alone.
   Fast, and fine for a personal tool.
2. **With agent frameworks** (LangChain for RAG, CrewAI for agents and flows). Choose this way when
   you want to **productize** your solution: something other people use, with evaluation, tracing
   and a structure you can maintain. The course teaches this way, session by session.

## Not covered here: build a platform on your own

A real platform needs **paywalls, authentication and entitlements** (who may see what, and who has paid).
Each is a subject of its own and does not fit in a 7-week course, so this app has none of them.
If you want to turn your solution into a platform application, plan to study these yourself.
Start with your auth provider's docs, a payments provider's test mode, and a rule for how an
account maps to what it is allowed to use.

## License

MIT. See `LICENSE`.

## The starter app underneath (Sessions 3 to 5)

grow it across the course into an Agentic RAG app for your own career or service offering.

```
React + Vite (browser)  --SSE-->  FastAPI  --->  model (OpenRouter)
                                     |
                                     +--->  local Supabase (Postgres)
```

The backend keeps three jobs in three files, so you can swap any one without touching the others:

| Layer | File | Owns |
|---|---|---|
| State | `backend/app/state.py` | what this conversation remembers |
| Inference | `backend/app/inference.py` | the only code that talks to a model |
| Storage | `backend/app/storage.py` | saving messages to Postgres |
