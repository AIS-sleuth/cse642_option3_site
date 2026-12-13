"""FastAPI app: wires state, inference and storage together and streams over SSE."""
from dotenv import load_dotenv

load_dotenv()


import anthropic  # noqa: E402
import httpx  # noqa: E402
from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.responses import PlainTextResponse  # noqa: E402
from pydantic import BaseModel  # noqa: E402
from sse_starlette.sse import EventSourceResponse  # noqa: E402

from . import state, storage  # noqa: E402
import logging  # noqa: E402
from urllib.parse import urlsplit  # noqa: E402
import os  # noqa: E402

from .career.graph import compile_with_memory, postgres_checkpointer, postgres_store  # noqa: E402
from .career.memory import namespace  # noqa: E402
from . import auth  # noqa: E402
from .career import jobs as job_store  # noqa: E402
from .career import resumes as resume_store  # noqa: E402
from .career.fetch_job import fetch_job_text  # noqa: E402
from .career.llm import CoachContext, load_models, usage_summary, verify_api_key  # noqa: E402
from .inference import llm_mode, stream_answer  # noqa: E402

app = FastAPI(title="CSE 642 skeleton")
accounts = auth.Accounts(os.getenv("DATABASE_URL") or None)
# Sign-in (Google Identity Platform): on when AUTH_PROJECT_ID is set. Every /api call then needs a valid
# ID token, and the signed-in user's id replaces any `owner` the page sends (see app/auth.py).
app.add_middleware(auth.AuthMiddleware, on_user=lambda user: accounts.touch(user))


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "db": storage.db_ok(), "llm": llm_mode(), "checkpointer": CHECKPOINTER}


@app.get("/api/chat")
async def chat(session_id: str, prompt: str):
    state.add(session_id, "user", prompt)
    storage.save_message(session_id, "user", prompt)

    async def events():
        answer = ""
        async for piece in stream_answer(state.history(session_id)):
            answer += piece
            yield {"event": "token", "data": piece}
        state.add(session_id, "assistant", answer)
        storage.save_message(session_id, "assistant", answer)
        yield {"event": "done", "data": ""}

    return EventSourceResponse(events())


# ---------- Session 9: Career Companion intake (LangGraph) ----------

def _memory():
    """Postgres when the database is there (docker compose): threads survive restarts (checkpointer)
    and what you saved outlives threads (Store). Memory otherwise, and the left panel says so."""
    url = os.getenv("DATABASE_URL")
    if url:
        try:
            return postgres_checkpointer(url), postgres_store(url), "postgres"
        except Exception as e:  # database not up yet: keep working, but say so
            logging.getLogger("uvicorn.error").warning("[coach] Postgres unavailable (%s): using memory", type(e).__name__)
    return None, None, "memory"


_saver, coach_store, CHECKPOINTER = _memory()
coach_graph = compile_with_memory(_saver, coach_store)
coach_store = coach_graph.store  # the LangGraph Store the graph uses (InMemoryStore when there is no database)


class CoachTurn(BaseModel):
    thread_id: str | None = None
    model: str = "offline"
    api_key: str = ""  # used for this request only: goes into runtime context, never into State
    embed_key: str = ""  # optional OpenRouter key used only for embeddings (Meaning match); never stored
    resume_text: str = ""
    answer: str | None = None
    retriever: str = "lexical"  # Session 10: "lexical" (offline) or "pgvector" (needs saved JDs with embeddings)
    owner: str = "me"           # whose saved job descriptions to search


class ApiKeyCheck(BaseModel):
    api_key: str


@app.get("/api/models")
def models() -> dict:
    return load_models()


@app.post("/api/coach/test-key")
def test_coach_api_key(check: ApiKeyCheck) -> dict:
    try:
        verify_api_key(check.api_key)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except httpx.HTTPStatusError as e:
        raise HTTPException(502, f"OpenRouter could not verify this key (HTTP {e.response.status_code}).") from None
    except httpx.RequestError:
        raise HTTPException(502, "Could not reach OpenRouter to verify this key.") from None
    return {"ok": True}


def _context(turn: "CoachTurn") -> CoachContext:
    return CoachContext(model=turn.model, openrouter_api_key=turn.api_key, embedding_api_key=turn.embed_key, retriever=turn.retriever, owner=turn.owner)


def _seen_errors(cfg: dict) -> int:
    """errors has an operator.add reducer, so it keeps every note a thread ever had. Count them
    before a run, so the reply shows only the notes from THIS run."""
    return len((coach_graph.get_state(cfg).values or {}).get("errors", []))


def _reply(thread_id: str, values: dict, ctx: CoachContext | None = None, seen: int | None = None) -> dict:
    errors = values.get("errors", [])
    return {
        "thread_id": thread_id,
        "question": values.get("pending_question", ""),
        "path": values.get("intake_path"),
        "profile": values.get("profile"),
        "profile_resume_id": values.get("profile_resume_id", ""),
        "errors": errors[seen:] if seen is not None else [],
        "target_roles": values.get("target_roles", []),
        "best_resumes": _best_resumes(values.get("target_roles", []), ctx.owner if ctx else auth.current_owner()),
        "training_plan": values.get("training_plan", []),
        "approved_resumes": values.get("approved_resumes", {}),
        "scorecards": values.get("scorecards", {}),
        "next_step": values.get("next_step"),
        "usage": usage_summary(ctx) if ctx else None,
    }


def _best_resumes(roles: list[dict], owner: str) -> dict:
    """For each role, which saved resume fits it best. A database hiccup must not break the match."""
    if not roles:
        return {}
    try:
        return resume_store.best_resumes(owner, roles)
    except Exception as e:
        logging.getLogger("uvicorn.error").warning("[resumes] best resume skipped: %s", type(e).__name__)
        return {}


def _chosen_resume(resume_id: str, owner: str) -> dict:
    """The saved resume picked for this run, or {} to start from the profile's own resume."""
    if not resume_id:
        return {}
    r = resume_store.store().get(owner, resume_id)
    if not r:
        raise HTTPException(404, "No saved resume with that id.")
    return {"resume_id": r["resume_id"], "name": r["name"], "text": r["text"]}


def _run(fn, ctx: CoachContext):
    try:
        return fn()
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except anthropic.APIStatusError as e:  # Anthropic answered with an error: say which, never echo the key
        raise HTTPException(502, _anthropic_error(e, ctx)) from None
    except anthropic.APIConnectionError:
        raise HTTPException(502, "Could not reach the Anthropic API. Check your internet connection and try again.") from None
    except httpx.HTTPStatusError as e:  # OpenRouter answered with an error: say which, never echo the key
        raise HTTPException(502, _openrouter_error(e.response, ctx)) from None
    except Exception as e:  # model or network failure: report it without echoing the request
        raise HTTPException(502, f"The model call failed: {type(e).__name__}") from None


_OPENROUTER_HINTS = {
    400: "the request was refused; the model id may be wrong or no longer offered",
    401: "OpenRouter rejected the API key; check it in Settings",
    402: "your OpenRouter account is out of credits; add credits or pick a free model",
    403: "this key is not allowed to use that model (or the input was flagged)",
    404: "OpenRouter does not know this model id; pick another model or fix backend/config/models.yaml",
    408: "the model took too long; try again",
    429: "rate limited; wait a minute, or pick a non-free model",
}


_ANTHROPIC_HINTS = {
    400: "the request was refused; check the model id",
    401: "Anthropic rejected the API key; check it in Settings",
    403: "this key is not allowed to use that model",
    404: "Anthropic does not know this model id; pick a Claude model in Settings",
    413: "the request is too large",
    429: "rate limited; wait a minute and try again",
    529: "Anthropic is overloaded right now; try again shortly",
}


def _anthropic_error(e, ctx: CoachContext) -> str:
    status = e.status_code
    detail = ""
    try:
        detail = str(((e.body or {}).get("error") or {}).get("message") or "")[:200]
    except Exception:
        pass
    if status == 400 and "credit" in detail.lower():
        hint = "your Anthropic account has no credits; add some at console.anthropic.com (Plans & Billing)"
    else:
        hint = _ANTHROPIC_HINTS.get(status, "the Anthropic API had a problem; try again")
    model = ctx.model if ctx else ""
    return f"The model call failed ({status}, model {model}): {hint}." + (f" Anthropic says: {detail}" if detail else "")


def _openrouter_error(response, ctx: CoachContext) -> str:
    """A readable reason from OpenRouter's error body (its message, never the request or the key)."""
    status = response.status_code
    detail = ""
    try:
        detail = str((response.json().get("error") or {}).get("message") or "")[:200]
    except Exception:
        pass
    hint = _OPENROUTER_HINTS.get(status, "the model provider had a problem; try again or pick another model")
    model = ctx.model if ctx else ""
    return f"The model call failed ({status}, model {model}): {hint}." + (f" OpenRouter says: {detail}" if detail else "")


@app.post("/api/coach")
def coach(turn: CoachTurn) -> dict:
    thread_id = turn.thread_id or _new_thread(turn.owner)
    update: dict = {"intake_answers": [turn.answer] if turn.answer is not None else [], "request": "intake"}
    if turn.resume_text.strip():
        update["resume_text"] = turn.resume_text
    ctx = _context(turn)
    cfg = {"configurable": {"thread_id": thread_id}}
    seen = _seen_errors(cfg)
    out = _run(lambda: coach_graph.invoke(update, cfg, context=ctx), ctx)
    return _reply(thread_id, out, ctx, seen)


@app.get("/api/coach/state")
def coach_state(thread_id: str) -> dict:
    """What the checkpointer saved for this thread: how the page picks up where you left off."""
    snapshot = coach_graph.get_state({"configurable": {"thread_id": thread_id}})
    if not snapshot.values:
        raise HTTPException(404, "No saved session with that id.")
    return _reply(thread_id, snapshot.values)


@app.post("/api/coach/roles")
def coach_roles(turn: CoachTurn) -> dict:
    """Match again after saving more JDs, without reading the resume again: request "match" sends
    the parent LangGraph graph straight to the Jobs section (Session 12: one LangGraph subgraph per left-panel section)."""
    if not turn.thread_id:
        raise HTTPException(400, "Build your profile first.")
    cfg = {"configurable": {"thread_id": turn.thread_id}}
    if not (coach_graph.get_state(cfg).values or {}).get("profile"):
        raise HTTPException(400, "Build your profile first.")
    ctx = _context(turn)
    seen = _seen_errors(cfg)
    out = _run(lambda: coach_graph.invoke({"request": "match"}, cfg, context=ctx), ctx)
    return _reply(turn.thread_id, out, ctx, seen)


# ---------- Session 10: the job descriptions you paste ----------


class JobPaste(BaseModel):
    text: str
    owner: str = "me"
    model: str = "offline"  # reads the title, company and skills; offline uses a skills list
    api_key: str = ""       # embeds the JD for Meaning match; used for this request only, never stored
    embed_key: str = ""  # optional OpenRouter key used only for embeddings (Meaning match); never stored


@app.post("/api/jobs")
def save_job(paste: JobPaste) -> dict:
    ctx = CoachContext(model=paste.model, openrouter_api_key=paste.api_key, embedding_api_key=paste.embed_key, owner=paste.owner)
    try:
        return job_store.save_job(paste.text, ctx) | {"usage": usage_summary(ctx)}
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except anthropic.APIStatusError as e:
        raise HTTPException(502, _anthropic_error(e, ctx)) from None
    except httpx.HTTPStatusError as e:
        raise HTTPException(502, _openrouter_error(e.response, ctx)) from None
    except Exception as e:  # model, embedding or database failure: no request details in the message
        raise HTTPException(502, f"Could not save the job description: {type(e).__name__}") from None


class JobLink(BaseModel):
    url: str


@app.post("/api/jobs/fetch")
def fetch_job(link: JobLink) -> dict:
    """Read one job posting from a link, for the user to review before saving. Nothing is saved here."""
    try:
        return {"text": fetch_job_text(link.url)}
    except ValueError as e:
        # Logged so `./deploy/cloudrun.sh logs` shows why a link failed (often: the site blocks cloud servers).
        cause = f" ({type(e.__cause__ or e.__context__).__name__})" if (e.__cause__ or e.__context__) else ""
        logging.getLogger("uvicorn.error").warning("[jobs/fetch] %s: %s%s", urlsplit(link.url).netloc, e, cause)
        raise HTTPException(400, str(e)) from None


@app.get("/api/jobs")
def list_jobs(owner: str = "me") -> dict:
    saved = job_store.store().list(owner)
    return {"jobs": [{k: v for k, v in j.items() if k != "text"} for j in saved]}


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str, owner: str = "me") -> dict:
    if not job_store.store().delete(owner, job_id):
        raise HTTPException(404, "No saved job description with that id.")
    return {"deleted": job_id}


# ---------- Session 11: tailor a resume to one saved JD, then wait for the person ----------

from langgraph.types import Command  # noqa: E402


class ResumeStart(BaseModel):
    thread_id: str
    job_id: str
    resume_id: str = ""  # a saved resume to tailor; empty: the profile's own resume
    model: str = "offline"
    api_key: str = ""
    embed_key: str = ""  # optional OpenRouter key used only for embeddings (Meaning match); never stored
    owner: str = "me"


class ResumeDecision(BaseModel):
    thread_id: str
    action: str             # "approve", "edit" or "reject"
    text: str | None = None  # the edited resume, for "edit"
    approve: bool = False    # with "edit": approve the edit in the same step
    model: str = "offline"
    api_key: str = ""
    embed_key: str = ""  # optional OpenRouter key used only for embeddings (Meaning match); never stored
    owner: str = "me"


def _find_job(job_id: str, owner: str) -> dict:
    for job in [*job_store.store().list(owner), *job_store.load_jobs()]:
        if job["job_id"] == job_id:
            return {k: job.get(k) for k in ("job_id", "title", "company", "skills")}
    raise HTTPException(404, "No saved job description with that id.")


def _resume_reply(thread_id: str, cfg: dict, ctx: CoachContext | None = None, seen: int | None = None) -> dict:
    snapshot = coach_graph.get_state(cfg)
    values = snapshot.values or {}
    waiting = [i.value for i in snapshot.interrupts] if snapshot.interrupts else []
    errors = values.get("errors", [])
    review = next((w for w in waiting if "draft" in w), None)  # a paused interview is not a resume review
    return {
        "thread_id": thread_id,
        "review": review,   # what the person must decide, while paused
        "status": "waiting" if review else values.get("resume_status"),
        "job": review["job"] if review else values.get("resume_job"),
        "resume_from": (values.get("chosen_resume") or {}).get("name", ""),  # the saved resume it started from, if any
        "approved_resumes": values.get("approved_resumes", {}),
        "errors": errors[seen:] if seen is not None else [],
        "usage": usage_summary(ctx) if ctx else None,
    }


@app.post("/api/resume/start")
def resume_start(req: ResumeStart) -> dict:
    cfg = {"configurable": {"thread_id": req.thread_id}}
    if not (coach_graph.get_state(cfg).values or {}).get("profile"):
        raise HTTPException(400, "Build your profile first.")
    job = _find_job(req.job_id, req.owner)
    ctx = CoachContext(model=req.model, openrouter_api_key=req.api_key, embedding_api_key=req.embed_key, owner=req.owner)
    seen = _seen_errors(cfg)
    chosen = _chosen_resume(req.resume_id, req.owner)
    _run(lambda: coach_graph.invoke({"request": "resume", "resume_job": job, "chosen_resume": chosen}, cfg, context=ctx), ctx)
    return _resume_reply(req.thread_id, cfg, ctx, seen)


@app.post("/api/resume/decide")
def resume_decide(d: ResumeDecision) -> dict:
    cfg = {"configurable": {"thread_id": d.thread_id}}
    if not any("draft" in i.value for i in coach_graph.get_state(cfg).interrupts):
        raise HTTPException(409, "There is no resume waiting for your decision.")
    if d.action not in ("approve", "edit", "reject"):
        raise HTTPException(400, "action must be approve, edit or reject.")
    ctx = CoachContext(model=d.model, openrouter_api_key=d.api_key, embedding_api_key=d.embed_key, owner=d.owner)
    seen = _seen_errors(cfg)
    decision = {"action": d.action, "text": d.text, "approve": d.approve}
    _run(lambda: coach_graph.invoke(Command(resume=decision), cfg, context=ctx), ctx)
    return _resume_reply(d.thread_id, cfg, ctx, seen)


@app.get("/api/resume")
def resume_state(thread_id: str) -> dict:
    """Pick a paused review back up, or read the approved resumes."""
    return _resume_reply(thread_id, {"configurable": {"thread_id": thread_id}})


# ---------- Session 12: the mock interview ----------


class InterviewStart(BaseModel):
    thread_id: str
    job_id: str
    model: str = "offline"
    api_key: str = ""
    embed_key: str = ""  # optional OpenRouter key used only for embeddings (Meaning match); never stored
    owner: str = "me"


class InterviewAnswer(BaseModel):
    thread_id: str
    answer: str
    model: str = "offline"
    api_key: str = ""
    embed_key: str = ""  # optional OpenRouter key used only for embeddings (Meaning match); never stored
    owner: str = "me"


def _interview_reply(thread_id: str, cfg: dict, ctx: CoachContext | None = None) -> dict:
    snapshot = coach_graph.get_state(cfg)
    values = snapshot.values or {}
    asking = next((i.value for i in snapshot.interrupts if "question" in i.value), None)
    return {
        "thread_id": thread_id,
        "asking": asking,  # the question waiting for your answer, while paused
        "scorecards": values.get("scorecards", {}),
        "scorecard": None if asking else values.get("interview_scorecard"),
        "next_step": values.get("next_step"),
        "usage": usage_summary(ctx) if ctx else None,
    }


@app.post("/api/interview/start")
def interview_start(req: InterviewStart) -> dict:
    cfg = {"configurable": {"thread_id": req.thread_id}}
    if not (coach_graph.get_state(cfg).values or {}).get("profile"):
        raise HTTPException(400, "Build your profile first.")
    job = _find_job(req.job_id, req.owner)
    ctx = CoachContext(model=req.model, openrouter_api_key=req.api_key, embedding_api_key=req.embed_key, owner=req.owner)
    _run(lambda: coach_graph.invoke({"request": "interview", "interview_job": job}, cfg, context=ctx), ctx)
    return _interview_reply(req.thread_id, cfg, ctx)


@app.post("/api/interview/answer")
def interview_answer(a: InterviewAnswer) -> dict:
    cfg = {"configurable": {"thread_id": a.thread_id}}
    if not any("question" in i.value for i in coach_graph.get_state(cfg).interrupts):
        raise HTTPException(409, "There is no interview question waiting for an answer.")
    ctx = CoachContext(model=a.model, openrouter_api_key=a.api_key, embedding_api_key=a.embed_key, owner=a.owner)
    _run(lambda: coach_graph.invoke(Command(resume=a.answer), cfg, context=ctx), ctx)
    return _interview_reply(a.thread_id, cfg, ctx)


@app.get("/api/interview")
def interview_state(thread_id: str) -> dict:
    return _interview_reply(thread_id, {"configurable": {"thread_id": thread_id}})


# ---------- Session 12: carry your data to a new clone (Export / Import) ----------

# ---------- Multiple resumes: upload, list, rename, delete; stored in Postgres (cse642.resumes) ----------


class ResumeUpload(BaseModel):
    name: str = ""          # what you call it, e.g. "Release engineer"; default: the file name or its headline
    filename: str = ""      # .pdf, .docx, .txt or .md
    data_b64: str = ""      # the file, base64-encoded by the page (no multipart needed)
    text: str = ""          # or pasted text instead of a file
    owner: str = "me"
    model: str = "offline"  # reads the skills; offline uses a skills list
    api_key: str = ""


class ResumeRename(BaseModel):
    name: str
    owner: str = "me"


@app.get("/api/resumes")
def list_resumes(owner: str = "me") -> dict:
    return {"resumes": resume_store.list_resumes(owner)}


@app.get("/api/resumes/{resume_id}")
def get_resume(resume_id: str, owner: str = "me") -> dict:
    r = resume_store.store().get(owner, resume_id)
    if not r:
        raise HTTPException(404, "No saved resume with that id.")
    return r


class BestFor(BaseModel):
    roles: list[dict] = []  # each: job_id plus skills, or matched_skills + missing_skills
    owner: str = "me"


@app.post("/api/resumes/best")
def best_for_roles(req: BestFor) -> dict:
    """Score every saved resume against these roles again (after an upload, rename or delete).
    Word match only: no model call."""
    return {"best_resumes": _best_resumes([r for r in req.roles if r.get("job_id")], req.owner)}


@app.get("/api/resumes/{resume_id}/text", response_class=PlainTextResponse)
def resume_text(resume_id: str, owner: str = "me") -> str:
    """A saved resume as plain text, so the page can link to it (opens in a new tab). The text is what
    the app read from the file; the original PDF or Word file is not kept."""
    r = resume_store.store().get(owner, resume_id)
    if not r:
        raise HTTPException(404, "No saved resume with that id.")
    return f"{r['name']}\n{'=' * len(r['name'])}\n\n{r['text']}\n"


@app.post("/api/resumes")
def upload_resume(up: ResumeUpload) -> dict:
    ctx = CoachContext(model=up.model, openrouter_api_key=up.api_key, owner=up.owner)

    def save():
        text = resume_store.file_text(up.filename, resume_store.decode_upload(up.data_b64)) if up.data_b64 else up.text
        return resume_store.save_resume(text, ctx, up.name, up.filename)

    return _run(save, ctx) | {"usage": usage_summary(ctx)}


@app.patch("/api/resumes/{resume_id}")
def rename_resume(resume_id: str, body: ResumeRename) -> dict:
    name = body.name.strip()[:80]
    if not name:
        raise HTTPException(400, "Give the resume a name.")
    if not resume_store.store().rename(body.owner, resume_id, name):
        raise HTTPException(404, "No saved resume with that id.")
    return {"resume_id": resume_id, "name": name}


@app.delete("/api/resumes/{resume_id}")
def delete_resume(resume_id: str, owner: str = "me") -> dict:
    if not resume_store.store().delete(owner, resume_id):
        raise HTTPException(404, "No saved resume with that id.")
    return {"deleted": resume_id}


# ---------- STAR stories and resume lines for one saved job ----------


class StoriesStart(BaseModel):
    thread_id: str
    job_id: str
    resume_id: str = ""  # a saved resume to start from; empty: the profile's own resume
    model: str = "offline"
    api_key: str = ""
    embed_key: str = ""  # optional OpenRouter key used only for embeddings (Meaning match); never stored
    owner: str = "me"


def _job_with_text(job_id: str, owner: str) -> dict:
    for job in [*job_store.store().list(owner), *job_store.load_jobs()]:
        if job["job_id"] == job_id:
            return {k: job.get(k) for k in ("job_id", "title", "company", "skills", "text", "url")}
    raise HTTPException(404, "No saved job description with that id.")


@app.post("/api/stories")
def stories_start(req: StoriesStart) -> dict:
    """Three STAR stories and three resume lines aimed at the job's 3 greatest needs. Drafts to brainstorm with."""
    cfg = {"configurable": {"thread_id": req.thread_id}}
    if not (coach_graph.get_state(cfg).values or {}).get("profile"):
        raise HTTPException(400, "Build your profile first.")
    job = _job_with_text(req.job_id, req.owner)
    ctx = CoachContext(model=req.model, openrouter_api_key=req.api_key, embedding_api_key=req.embed_key, owner=req.owner)
    chosen = _chosen_resume(req.resume_id, req.owner)
    _run(lambda: coach_graph.invoke({"request": "stories", "stories_job": job, "chosen_resume": chosen}, cfg, context=ctx), ctx)
    sets = (coach_graph.get_state(cfg).values or {}).get("story_sets", {})
    return {"thread_id": req.thread_id, "story_set": sets.get(req.job_id), "story_sets": sets, "usage": usage_summary(ctx)}


@app.get("/api/stories")
def stories_state(thread_id: str) -> dict:
    """The story sets this thread has, one per job, to show again after a reload."""
    values = coach_graph.get_state({"configurable": {"thread_id": thread_id}}).values or {}
    return {"thread_id": thread_id, "story_sets": values.get("story_sets", {})}


EXPORT_VERSION = 1


@app.get("/api/export")
def export_data(owner: str = "me") -> dict:
    """Everything worth keeping, as one JSON file: profile, saved JDs, approved resumes, scorecards."""
    items = {i.key: i.value for i in coach_store.search(namespace(owner), limit=1000)}
    return {
        "app": "career-companion",
        "version": EXPORT_VERSION,
        "profile": items.get("profile"),
        "profile_resume_id": (items.get("profile_source") or {}).get("resume_id", ""),
        "jobs": [{k: j.get(k) for k in ("title", "company", "text")} for j in job_store.store().list(owner)],
        "approved_resumes": [v for k, v in items.items() if k.startswith("resume:")],
        "scorecards": [v for k, v in items.items() if k.startswith("interview:")],
        "story_sets": [v for k, v in items.items() if k.startswith("stories:")],
        "resumes": [{k: r.get(k) for k in ("name", "filename", "text")} for r in resume_store.store().list(owner)],
    }


class ImportFile(BaseModel):
    app: str
    version: int
    profile: dict | None = None
    profile_resume_id: str = ""
    jobs: list[dict] = []
    approved_resumes: list[dict] = []
    scorecards: list[dict] = []
    story_sets: list[dict] = []
    resumes: list[dict] = []
    owner: str = "me"


@app.post("/api/import")
def import_data(data: ImportFile) -> dict:
    """Load an export into this clone. JDs are saved again (word match; save again with a key to embed);
    the rest goes into the Store, where a new session recalls it."""
    if data.app != "career-companion" or data.version > EXPORT_VERSION:
        raise HTTPException(400, "This is not a Career Companion export this version can read.")
    ctx = CoachContext(owner=data.owner)
    ns = namespace(data.owner)
    saved = 0
    for job in data.jobs:
        if (job.get("text") or "").strip():
            job_store.save_job(job["text"], ctx)
            saved += 1
    if data.profile:
        coach_store.put(ns, "profile", data.profile)
        coach_store.put(ns, "profile_source", {"resume_id": data.profile_resume_id})
    for r in data.approved_resumes:
        coach_store.put(ns, f"resume:{r['job_id']}", r)
    for c in data.scorecards:
        coach_store.put(ns, f"interview:{c['job_id']}", c)
    for r in data.resumes:
        if (r.get("text") or "").strip():
            resume_store.save_resume(r["text"], ctx, r.get("name", ""), r.get("filename", ""))
    for st in data.story_sets:
        if (st.get("job") or {}).get("job_id"):
            coach_store.put(ns, f"stories:{st['job']['job_id']}", st)
    return {"jobs": saved, "approved_resumes": len(data.approved_resumes), "scorecards": len(data.scorecards),
            "story_sets": len(data.story_sets), "resumes": len(data.resumes), "profile": bool(data.profile)}


class RecallTurn(BaseModel):
    model: str = "offline"
    api_key: str = ""
    embed_key: str = ""  # optional OpenRouter key used only for embeddings (Meaning match); never stored
    retriever: str = "lexical"
    owner: str = "me"


@app.post("/api/coach/recall")
def coach_recall(turn: RecallTurn) -> dict:
    """A new session that starts from what the Store remembers: recall loads your profile, approved
    resumes and scorecards into a new thread, then the Jobs section matches again."""
    if not coach_store.get(namespace(turn.owner), "profile"):
        raise HTTPException(404, "Nothing remembered yet: build your profile first.")
    thread_id = _new_thread(turn.owner)
    cfg = {"configurable": {"thread_id": thread_id}}
    ctx = CoachContext(model=turn.model, openrouter_api_key=turn.api_key, embedding_api_key=turn.embed_key, retriever=turn.retriever, owner=turn.owner)
    out = _run(lambda: coach_graph.invoke({"request": "match"}, cfg, context=ctx), ctx)
    return _reply(thread_id, out, ctx, 0)


@app.get("/api/memory")
def memory(thread_id: str | None = None, owner: str = "me") -> dict:
    """What the Store remembers, for a new session: the page recalls it on open."""
    items = {i.key: i.value for i in coach_store.search(namespace(owner), limit=1000)}
    return {"profile": items.get("profile"), "keys": sorted(k for k in items if not k.startswith("thread:"))}


# ---------- Accounts (sign-in with Google Identity Platform; see app/auth.py) ----------

def _new_thread(owner: str) -> str:
    """A new LangGraph thread for this person, recorded in their Store space so Delete account can find it."""
    thread_id = auth.new_thread_id()
    try:
        coach_store.put(namespace(owner), f"thread:{thread_id}", {"thread_id": thread_id})
    except Exception as e:
        logging.getLogger("uvicorn.error").warning("[account] thread not recorded: %s", type(e).__name__)
    return thread_id


@app.get("/api/auth/config")
def auth_config() -> dict:
    """What the page needs to show sign-in (public: the project id and web API key only name the project)."""
    return auth.config()


@app.get("/api/account")
def account(owner: str = "me") -> dict:
    """The signed-in person's account, and what the app holds for them."""
    user = auth.current_user()
    if user is None:
        return {"signed_in": False, "auth": auth.enabled()}
    row = accounts.get(user["uid"]) or {}
    return {
        "signed_in": True, "auth": True, "uid": user["uid"], "email": user["email"], "name": user["name"],
        "provider": user["provider"], "email_verified": user["email_verified"], "role": row.get("role", "user"),
        "created_at": row.get("created_at"), "last_seen_at": row.get("last_seen_at"),
        "saved_jobs": len(job_store.store().list(owner)), "saved_resumes": len(resume_store.store().list(owner)),
    }


@app.delete("/api/account")
def delete_account(owner: str = "me") -> dict:
    """Delete everything the app holds for the signed-in person: saved jobs and resumes, their Store
    memories, their LangGraph threads (checkpoints) and the accounts row. The page then deletes the
    sign-in itself (Firebase deleteUser), which needs a recent sign-in."""
    user = auth.current_user()
    if user is None:
        raise HTTPException(400, "Sign-in is off on this server, so there is no account to delete.")
    gone = {"jobs": 0, "resumes": 0, "memories": 0, "threads": 0}
    for job in job_store.store().list(owner):
        gone["jobs"] += bool(job_store.store().delete(owner, job["job_id"]))
    for cv in resume_store.store().list(owner):
        gone["resumes"] += bool(resume_store.store().delete(owner, cv["resume_id"]))
    ns = namespace(owner)
    for item in coach_store.search(ns, limit=10_000):
        if item.key.startswith("thread:"):
            try:
                coach_graph.checkpointer.delete_thread(item.value["thread_id"])
                gone["threads"] += 1
            except Exception as e:
                logging.getLogger("uvicorn.error").warning("[account] thread not deleted: %s", type(e).__name__)
        coach_store.delete(ns, item.key)
        gone["memories"] += 1
    accounts.delete(user["uid"])
    logging.getLogger("uvicorn.error").info("[account] deleted %s: %s", user["uid"], gone)
    return {"deleted": True, **gone}


@app.get("/api/admin/accounts")
def admin_accounts() -> dict:
    """For admins (ADMIN_EMAILS): who has an account and when they were last seen. No user data."""
    user = auth.current_user()
    row = accounts.get(user["uid"]) if user else None
    if not row or row.get("role") != "admin":
        raise HTTPException(403, "Admins only.")
    rows = accounts.list()
    return {"count": len(rows), "accounts": rows}
