# AGENTS.md -- Rules for cse642_option3_site

1. **The home page introduces Career Companion** -- it lists the six steps and credits Lambert Ma as contributor (LinkedIn link); never reintroduce the fictional "Jordan Rivera" example.
2. **Home page content lives in frontend/src/content.js** -- edit that one file to change what the home page says; the dev server picks it up live.
3. **Public-facing content only** -- the site is public, so use only Lambert's public LinkedIn link; never put private email, phone, salary, employer specifics or keys in app content.
4. **No secrets in the repo** -- the Career Companion (/coach) takes the OpenRouter key from the user in the app, per request, through the graph's runtime context; never put a key in graph State, in config["configurable"] (LangGraph saves it in checkpoints), in code, or in a committed file. The older /ask chat still reads OPENROUTER_API_KEY from the gitignored backend/.env.

## Rules for student collaborators

5. **Never push to main** -- create a branch named `<github-handle>/<short-topic>` (e.g. `keiko-ikeda/add-search-tool`), push it, and open a pull request; Ping reviews and merges.
6. **Leave the owner's content alone** -- do not edit frontend/src/content.js, the home page credits, LICENSE or this file without Lambert's approval in the pull request.
7. **Use your own key** -- type it into the app (or your own gitignored backend/.env for /ask); never commit .env, paste keys into code, or share keys in issues or PRs. Tests use the offline model and need no key.
9. **Change models in backend/config/models.yaml** -- not in code; keep the `offline` entry, the tests depend on it.
10. **Keep `cd backend && uv run pytest` green** -- CI runs it on every pull request; `tests/test_intake.py` includes the key-leak test, which must never be weakened.
8. **One topic per pull request** -- keep each PR small, describe what changed and how you tested it, and make sure the app still starts with `docker compose up` before asking for review.
