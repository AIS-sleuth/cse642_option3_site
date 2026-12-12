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
  - `secret` stores the Supabase connection string in Secret Manager.
  - `deploy` builds both Docker images from this repo with Cloud Build and deploys them to Cloud Run.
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

## Where secrets live

| Secret | Where it goes | Never put it in |
|---|---|---|
| Supabase connection string (has the DB password) | Google **Secret Manager** as `career-database-url`, via `./deploy/cloudrun.sh secret`. Cloud Run gives it to the backend as `DATABASE_URL`. View it under Security > Secret Manager. | this repo, `frontend/`, plain Cloud Run env vars |
| OpenRouter or Anthropic API key | Nowhere, locally or on GCP. The coach prompts each user for their own key and keeps it in that browser tab's sessionStorage (erased when the tab closes), sent per request. Keep yours in a password manager. | Cloud Run, this repo |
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
2. Open **SQL Editor** and run these three files from `supabase/migrations/`, one at a time, in this order:
   1. `20261111000000_messages.sql`
   2. `20261205000000_job_postings.sql`
   3. `20261215000000_cse642_schema.sql` (moves the tables into a private `cse642` schema)
3. Check: **Table Editor** should show `messages` and `job_postings` under the `cse642` schema,
   and nothing new under `public`.
4. Press **Connect** at the top of the project and copy the **Session pooler** connection string
   (port 5432, user `postgres.<project-ref>`). Put your password in place of `[YOUR-PASSWORD]`.
   - Use the Session pooler, not the Direct connection: the direct host is IPv6-only and Cloud Run
     connects over IPv4.
   - Not the Transaction pooler (port 6543) either: LangGraph's checkpointer keeps session state.
   - If the password has characters such as `@ : / ? #`, URL-encode them, or reset it to letters and digits.

LangGraph creates its own checkpoint and Store tables on the backend's first start. They land in
`cse642` because the last migration puts that schema first on the `postgres` role's search path.

## 2. Google Cloud

1. In the [console](https://console.cloud.google.com), pick or create a project and make sure
   billing is linked. Note the **project ID** (not the name).
2. Open Cloud Shell (the `>_` button top right) and run:

```bash
git clone https://github.com/AIS-sleuth/cse642_option3_site.git
cd cse642_option3_site
export PROJECT_ID=your-project-id
export REGION=us-central1
./deploy/cloudrun.sh secret    # paste the Session pooler string from step 1.4
./deploy/cloudrun.sh deploy    # about 5-10 minutes the first time
```

3. Open the backend URL it prints with `/api/health`. You want `"db": true` and
   `"checkpointer": "postgres"`. If it says `memory`, the connection string is wrong:
   run `./deploy/cloudrun.sh secret` again, then `deploy` again.
4. Open the frontend URL with `/coach` and try the Offline demo model.

To ship a change later: push to GitHub, then in Cloud Shell `git pull && ./deploy/cloudrun.sh deploy`.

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
   with `gcloud beta run domain-mappings describe --domain=$DOMAIN --region=$REGION`.

Cloud Run domain mapping is a preview feature and only works in some regions (`us-central1`,
`us-east1`, `us-east4`, `us-west1`, `europe-west1`, `europe-west4`, `asia-east1`,
`asia-northeast1` among them). If you need another region, put a Global external Application
Load Balancer with a serverless NEG in front of the frontend instead (it costs about $18 a month).

## Before you share the link

- **There is no login.** Everyone who opens the site works as the same user (`owner = "me"`), so
  visitors can see each other's saved jobs. Fine for a class demo; add auth before real users.
- **Do not set `OPENROUTER_API_KEY` on Cloud Run.** Anyone could spend it through `/ask`. Visitors
  type their own key in Settings, and the Offline demo needs none.
- Both services scale to zero and are capped at 2 instances, so an idle site costs close to nothing.
  Set a [budget alert](https://console.cloud.google.com/billing/budgets) anyway.
