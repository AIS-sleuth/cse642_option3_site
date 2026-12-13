# Deploy: Cloud Run + Supabase + your own domain

Everything below runs in your browser: the Supabase dashboard, the Google Cloud console and
[Cloud Shell](https://shell.cloud.google.com). Nothing is installed on your own computer.

## How it works

- The app is **two containers plus a database**. `frontend` is the React site served by nginx;
  `backend` is the FastAPI + LangGraph coach. Locally, `docker compose up` runs both plus a Postgres.
- On Google Cloud, **Cloud Run** runs the same two containers as public `https://...run.app` services.
  They start when someone visits and scale to zero when nobody does.
- **Supabase** replaces the local Postgres.
- `deploy/cloudrun.sh` connects them. Run it in **Cloud Shell** (a terminal in the Google Cloud
  console), not in Google AI Studio: AI Studio is for Gemini prompts and cannot run this project.
  - `setup` does the first deploy in one go: `secret`, then `migrate`, then `deploy`.
  - `secret` stores the Supabase connection string in Secret Manager.
  - `migrate` creates the app's tables in Supabase (skipped when they already exist).
  - `deploy` builds both Docker images from this repo with Cloud Build and deploys them to Cloud Run.
  - `status`, `logs` and `down` check, debug and turn off the site (section 4).
  - `domain` maps your own domain to the frontend and prints the DNS records to add.

What you end up with:

```
https://app.example.com  ->  career-frontend (Cloud Run, nginx + React)
                                 | /api
                                 v
                             career-backend (Cloud Run, FastAPI + LangGraph)
                                 |
                                 v
                             Supabase Postgres (schema cse642, pgvector)
```

## This deployment's settings

The values used for this repo's live site. `deploy/project.env` holds the first two, so the script
needs no `export`. Change that file if you ever deploy to another project.

| Setting | Value | Where it's used |
|---|---|---|
| Google Cloud project ID | `cse642-final-option3` (created by hand in the console) | `deploy/project.env` |
| Region | `us-central1` | `deploy/project.env` |
| Branch deployed | `gcp-deploy` (merge into `main` once the cloud site works) | `git clone -b gcp-deploy ...` |
| Cloud Run services | `career-backend`, `career-frontend` | Cloud Run page in the console |
| Database secret | `career-database-url` (the Supabase Session pooler string) | Security > Secret Manager |
| Image storage | Artifact Registry repository `career-companion` | Artifact Registry page |
| Cloud Shell folder | `~/cse642_option3_site` | where you run the script |
| Sign-in | Google Identity Platform in the same project; on when the backend has `AUTH_PROJECT_ID` | `./deploy/cloudrun.sh auth` (section 5) |
| Sign-in methods | **Google only** (chosen 2026-12-12). Email and password can be added any time | `AUTH_PROVIDERS` on the backend (section 5, "Sign-in methods") |

None of these are secret: they only name things. The database password lives in Secret Manager only.

## Where secrets live

| Secret | Where it goes | Never put it in |
|---|---|---|
| Supabase connection string (has the DB password) | Google **Secret Manager** as `career-database-url`, via `./deploy/cloudrun.sh secret`. Cloud Run gives it to the backend as `DATABASE_URL`. View it under Security > Secret Manager. | this repo, `frontend/`, plain Cloud Run env vars |
| OpenRouter or Anthropic API key | Nowhere, locally or on GCP. The coach prompts each user for their own key and keeps it in that browser tab's sessionStorage (erased when the tab closes), sent per request. Keep yours in a password manager. | Cloud Run, this repo |
| Identity Platform web API key (`AIza...`) | Only in the backend's Cloud Run setting `AUTH_API_KEY`, via `./deploy/cloudrun.sh auth`. Not a secret (every visitor's browser receives it to show sign-in), but kept out of the repo because GitHub flags Google keys. Restrict it (section 5, step 6). | this repo |
| Passwords of people who sign up | Google Identity Platform only. The app never sees or stores a password. | anywhere |
| Supabase `anon` / `service_role` keys | Leave them in the Supabase dashboard. The app does not use them (the backend talks to Postgres directly). | anywhere public |
| Supabase and GCP logins, DB password | A password manager. Cloud Shell signs in through your browser, so no key files are needed. Do not create service-account JSON keys. | this repo, chat |

Changed the database password? Run `./deploy/cloudrun.sh secret` again, then `./deploy/cloudrun.sh deploy`.
If a key ever lands in a commit, rotate it: deleting the file does not remove it from git history.
Turn on GitHub push protection (repo Settings > Code security) to block pushes that contain keys.

## Before you start

- A Google Cloud project with billing on (note its **project ID**).
- A Supabase account.
- Your code pushed to GitHub, so Cloud Shell can clone it.
- Optional: a domain you own.

## 0. Test it locally first

Needs Docker Desktop running. From the repo folder, the easy way:

```
.\run-local.ps1          # Windows PowerShell (./run-local.sh on macOS/Linux): dev version
.\run-local.ps1 prod     # the same images Cloud Run runs
.\run-local.ps1 stop
```

The coach asks for your OpenRouter or Anthropic key in the browser when the chosen model needs one, and keeps
it in that tab's sessionStorage only, erased when the tab closes (or press **Use Offline demo instead**). No key is ever saved to disk.

**No sign-in locally.** Sign-in (section 5) is on only when the backend has `AUTH_PROJECT_ID`, and only
the Cloud Run service gets it. Locally /coach opens straight away as one shared user (`owner = "me"`),
exactly as before sign-in was added, and the tests run the same way. To try real sign-in on your laptop,
see "Sign-in on your laptop (optional)" in section 5.

Or the same thing by hand:

```bash
docker compose up --build                            # dev version: http://localhost:5173/coach
docker compose down
docker compose -f docker-compose.prod.yml up --build # the same images Cloud Run runs: http://localhost:8080/coach
docker compose -f docker-compose.prod.yml down -v    # stop and delete this test database
```

If the production version works here, the Cloud Run deploy should too: only the database address
changes. The Supabase connection is the one part you check after deploying (step 2.3).

## 1. Supabase

1. Create a project at [supabase.com/dashboard](https://supabase.com/dashboard). Save the database
   password somewhere safe. Pick the region closest to your Cloud Run region.
2. Press **Connect** at the top of the project and copy the **Session pooler** connection string
   (port 5432, user `postgres.<project-ref>`). Put your password in place of `[YOUR-PASSWORD]`.
   Keep it in your clipboard or password manager for step 2: you paste it once into Cloud Shell.
   - Use the Session pooler, not the Direct connection: the direct host is IPv6-only and Cloud Run
     connects over IPv4.
   - Not the Transaction pooler (port 6543) either: LangGraph's checkpointer keeps session state.
   - If the password has characters such as `@ : / ? #`, URL-encode them, or reset it to letters and digits.
3. That's all in Supabase. `./deploy/cloudrun.sh setup` in step 2 creates the tables for you.
   If you'd rather do it by hand: open **SQL Editor** and run the three files in `supabase/migrations/`
   one at a time, oldest first. Run them only once: the last one moves the tables into `cse642`.

LangGraph creates its own checkpoint and Store tables on the backend's first start. They land in
`cse642` because the last migration puts that schema first on the `postgres` role's search path.

## 2. Google Cloud

1. Give this app its own project, so it stays apart from your other projects (billing, secrets, logs):
   1. Open [console.cloud.google.com](https://console.cloud.google.com) and sign in.
   2. Click the project picker in the top bar (it shows the current project's name), then **New project**.
   3. Enter a project name. Under it, the console shows a **Project ID**; press **Edit** to choose it
      (lowercase letters, digits and hyphens only; unique across Google Cloud). This repo's project is
      `cse642-final-option3`. The script needs the ID, not the name: if you use another one, put it in
      `deploy/project.env`.
   4. Choose your **Billing account**, leave Location as it is, and press **Create**.
   5. When the notification says it's ready, pick the new project in the project picker. Check that the
      top bar now shows the new project before you do anything else.
   6. Billing check: menu (top left) > **Billing**. If it says the project has no billing account,
      press **Link a billing account**.
   7. Budget: **Billing** > **Budgets & alerts** > **Create budget**. Scope it to this project only,
      set an amount such as $10, keep the 50 / 90 / 100% alerts, and press **Finish**.
   You don't need to turn on any APIs by hand: the script does that.
2. Open Cloud Shell (the `>_` **Activate Cloud Shell** button top right; press **Authorize** if asked) and run
   (`-b gcp-deploy` deploys that branch; leave it out to deploy `main`):

```bash
git clone -b gcp-deploy https://github.com/AIS-sleuth/cse642_option3_site.git
cd cse642_option3_site
./deploy/cloudrun.sh setup     # paste the Session pooler string from step 1.2 when it asks
```

   `setup` stores the string in Secret Manager, creates the tables in Supabase, then builds and
   deploys both services (about 5-10 minutes the first time). If Cloud Shell asks to authorize
   `gcloud`, press **Authorize**.
3. At the end it prints the backend health check. You want `"db": true` and
   `"checkpointer": "postgres"`. If it says `memory`, the connection string is wrong:
   run `./deploy/cloudrun.sh secret` again, then `./deploy/cloudrun.sh deploy`.
4. Open the site URL it prints (ending in `/coach`). Try **Use Offline demo instead** first, then your own key:
   - An **OpenRouter** key (`sk-or-...`) starts on Gemini 3.5 Flash Lite, the cheap default.
   - An **Anthropic** key (`sk-ant-...`) starts on Claude Opus 5.5.
   - **Meaning match** always needs an OpenRouter key (it embeds with `openai/text-embedding-3-small`).
     With an Anthropic main key, add an OpenRouter key in Settings for it.
   - Keys stay in that browser tab's sessionStorage, exactly as locally. Nothing is stored on Cloud Run.

The script reads the project ID and region from `deploy/project.env`. If you exported a different
`PROJECT_ID` earlier in the same Cloud Shell session, it wins: run `unset PROJECT_ID REGION` first.
Cloud Shell's home folder is kept between visits, so next time just `cd ~/cse642_option3_site`.

## 3. Your domain

You need a domain you own, from any registrar (Cloud Domains, Cloudflare, Namecheap, Squarespace...).
A subdomain such as `app.example.com` is easiest.

1. Prove you own the domain to Google (once per domain), in Cloud Shell:
   `gcloud domains verify example.com` and follow the link. Use the same Google account as GCP.
2. Map it:

```bash
export DOMAIN=app.example.com
./deploy/cloudrun.sh domain
```

3. Add the DNS records it prints at your registrar (a `CNAME` to `ghs.googlehosted.com.` for a
   subdomain; several `A`/`AAAA` records for a bare `example.com`).
4. Wait for DNS to spread and Google to issue the HTTPS certificate (usually 15-60 minutes). Check
   with `gcloud beta run domain-mappings describe --domain=$DOMAIN --region=us-central1`.

Cloud Run domain mapping is a preview feature and only works in some regions (`us-central1`,
`us-east1`, `us-east4`, `us-west1`, `europe-west1`, `europe-west4`, `asia-east1`,
`asia-northeast1` among them). If you need another region, put a Global external Application
Load Balancer with a serverless NEG in front of the frontend instead (it costs about $18 a month).

## 4. Updating, checking and turning it off

From `~/cse642_option3_site` in Cloud Shell:

```bash
git pull && ./deploy/cloudrun.sh deploy   # ship what you pushed to GitHub (no Supabase step needed)
./deploy/cloudrun.sh status               # URLs and the health check
./deploy/cloudrun.sh logs                 # last 50 backend log lines (LINES=200 for more)
./deploy/cloudrun.sh down                 # delete both services; Supabase data and the secret stay
```

If you add a new file to `supabase/migrations/` later, run it once in the Supabase SQL Editor.
`migrate` only sets up an empty database. Exception: the saved resumes table (`cse642.resumes`) is
created by the backend itself on first use, so a deploy is enough for that one.

## 5. Sign-in (Google Identity Platform)

Accounts so that each person has their own profile, resumes, roles and sessions. People sign in with
**Google** (the default, and the only button shown). Email and password can be added later (step 2).
Free up to 50,000
monthly active users; there is no SMS or phone sign-in, so nothing is charged per message.

How it works: the page signs people in with the Firebase JS SDK, then sends a short-lived ID token on
every `/api` call. The backend (`backend/app/auth.py`) checks the token's signature against Google's
public keys and uses the account id as the owner of all data, whatever the page sends. Sessions carry
the account in their id, so one account can't open another's session (403). The backend keeps a small
`cse642.accounts` table (email, sign-in method, role, created, last seen), created on first use.

1. Console > **Identity Platform** (search for it) > **Enable Identity Platform** in project
   `cse642-final-option3`. Stay on the free tier: do not turn on multi-factor SMS.
2. Optional, skip it for Google-only sign-in: **Providers > Add a provider > Email / Password**:
   Enabled, *Allow passwordless login* off. Save. Then run step 7 as
   `AUTH_PROVIDERS=google,password ./deploy/cloudrun.sh auth` so the page also shows the email form
   (people must verify their email before they can sign in).
3. **Providers > Add a provider > Google**: it asks for a **Web Client ID** and **Web Secret**.
   - Click **Configure screen** first and fill in the consent screen (app name "Career Companion",
     your email as support and developer contact; audience **External**; publish it to **In production**
     so anyone with a Google account can sign in. Only basic scopes are used, so no Google review is needed).
   - APIs & Services > **Credentials > Create credentials > OAuth client ID > Web application**.
     Authorized JavaScript origins: `https://career-frontend-hd56vtxqka-uc.a.run.app` and
     `https://www.skillspivot.com`. Authorized redirect URI: `https://cse642-final-option3.firebaseapp.com/__/auth/handler`.
   - Paste the new client ID and secret into the Google provider. Save.
4. **Settings > Security > Authorized domains > Add domain**: `career-frontend-hd56vtxqka-uc.a.run.app`
   and `www.skillspivot.com` (and `skillspivot.com` if you map it too). Leave `localhost` out of production.
5. **Providers > Application setup details** (right side): copy the `apiKey` value (starts with `AIza`).
6. Restrict that key: APIs & Services > **Credentials** > the key ("Browser key", auto created) >
   Application restrictions: **Websites**, add `https://career-frontend-hd56vtxqka-uc.a.run.app/*`,
   `https://www.skillspivot.com/*` and `https://cse642-final-option3.firebaseapp.com/*`;
   API restrictions: **Identity Toolkit API** and **Token Service API**. Save.
7. In Cloud Shell, after `git pull && ./deploy/cloudrun.sh deploy` (the new code must be live first):

   ```bash
   ./deploy/cloudrun.sh auth        # paste the apiKey; give your email as admin
   ```

   It turns on the Identity Toolkit API and sets `AUTH_PROJECT_ID`, `AUTH_API_KEY`, `AUTH_DOMAIN`,
   `ADMIN_EMAILS` and `AUTH_PROVIDERS` (default `google`) on the backend. Later deploys keep them. `./deploy/cloudrun.sh auth off` turns sign-in off.
8. Open `/coach`: you should see the sign-in screen. Click **Continue with Google** (the first sign-in
   creates the account). Settings > **Account** shows who you are, Sign out, Delete account and
   (admins) the list of accounts. With email on, also try Create an account and the verification link.

### Sign-in methods: Google, email and password, or both

The page shows the methods listed in the backend setting `AUTH_PROVIDERS`. This deployment uses
**Google only**. Each method must also be enabled in Identity Platform > **Providers**, or sign-in with it fails.

| You want | In the console (Providers) | In Cloud Shell |
|---|---|---|
| Google only (current) | Google enabled | `AUTH_PROVIDERS=google ./deploy/cloudrun.sh auth` (the default) |
| Google and email/password | Google and Email / Password enabled | `AUTH_PROVIDERS=google,password ./deploy/cloudrun.sh auth` |
| Email/password only | Email / Password enabled | `AUTH_PROVIDERS=password ./deploy/cloudrun.sh auth` |

Switching takes effect in a few seconds, with no redeploy (the command only changes the backend setting;
it asks for the apiKey and admin emails again: press Enter to keep the current ones). Existing accounts keep working.
With email on, the page also shows Create an account and Forgot password, and new email accounts must
open a verification link before they can sign in. Locally, put the same line in `backend/.env`.

If Google sign-in says `auth/unauthorized-domain`, the site's host is missing from step 4. If it says
`redirect_uri_mismatch`, the redirect URI in step 3 is missing from the OAuth client.

### Local and Google Cloud, side by side

| | On your laptop (`run-local`, docker compose) | On Google Cloud (Cloud Run) |
|---|---|---|
| Sign-in | Off by default: no `AUTH_PROJECT_ID` | On after `./deploy/cloudrun.sh auth` |
| Who owns the data | One shared user, `owner = "me"` | Each signed-in account (its id), never what the page sends |
| Where the setting lives | `backend/.env` (git-ignored), only if you turn it on | Backend Cloud Run env vars; kept across `deploy` |
| Turn it off | Remove the `AUTH_` lines from `backend/.env`, restart | `./deploy/cloudrun.sh auth off` |
| Tests (`run-local test`, pytest) | Run with sign-in off; `tests/test_auth.py` fakes Google's token check | Not run on Cloud Run |

Test the app's features locally with sign-in off, and test sign-in itself on the deployed site.

### Sign-in on your laptop (optional)

Only if you want to see the sign-in screen locally, after steps 1 to 5 above are done:

1. Add to `backend/.env` (git-ignored, read by both docker compose files):

   ```
   AUTH_PROJECT_ID=cse642-final-option3
   AUTH_API_KEY=AIza...            # the same key as step 5
   ADMIN_EMAILS=you@example.com    # optional: shows the accounts list in Settings > Account
   AUTH_PROVIDERS=google           # or google,password (see "Sign-in methods")
   ```

2. Identity Platform > Settings > Security > **Authorized domains**: add `localhost` for now.
   If you restricted the key in step 6, also add `http://localhost:5173/*` and `http://localhost:8080/*` to its websites.
3. `.\run-local.ps1 stop` then `.\run-local.ps1` (the backend reads `.env` only at start), and open
   http://localhost:5173/coach. Accounts you create here are real accounts in the project (delete them in
   Identity Platform > **Users**); their data goes to the local database, not Supabase.
4. When you are done, delete the `AUTH_` lines from `backend/.env`, remove `localhost` from the authorized
   domains (and the key's websites), and restart.

### Data saved before sign-in

Data saved before sign-in was turned on stays under owner `me`; each account starts fresh (use Settings >
Export before turning sign-in on, and Import after signing in, to carry it over).

Delete account removes that person's saved roles, resumes, profile memory, sessions, the accounts row and
their sign-in. Users and sign-in methods can also be managed by hand in Identity Platform > **Users**.

## Before you share the link

- **Turn on sign-in (section 5)** before real users: without it, everyone who opens the site works as
  the same user (`owner = "me"`) and can see each other's saved jobs and resumes.
- **Do not put an OpenRouter or Anthropic key on Cloud Run** (`OPENROUTER_API_KEY` or any other).
  Anyone could spend it through `/ask`. Visitors type their own key in /coach, and the Offline demo needs none.
- **Read from link** fetches job pages from the backend. It refuses private and internal addresses
  (including Cloud Run's metadata server), so a visitor can't use it to look inside Google Cloud.
  On Cloud Run it fails for sites that ask cloud servers to sign in, such as LinkedIn, even though the
  same link reads fine when you run locally. The Jobs page says so: copy and paste the job text instead.
- Both services scale to zero and are capped at 2 instances, so an idle site costs close to nothing.
  Set a [budget alert](https://console.cloud.google.com/billing/budgets) anyway.
