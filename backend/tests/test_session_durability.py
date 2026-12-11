"""Session 10 additions: the cost of a run, picking a session back up, matching again without
re-reading the resume, and (with a database) a profile that survives a restart."""
import os
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.career import llm
from app.career.graph import compile_with_memory
from app.career.llm import CoachContext, record_usage, usage_summary

RESUME = (Path(__file__).parent / "fixtures" / "resume.md").read_text()
JD = """Machine Learning Engineer at Riverbend Health
Build models with Python, SQL and PyTorch, ship them with Docker, and work with clinicians.
"""


def test_usage_prefers_openrouter_cost():
    ctx = CoachContext()
    record_usage(ctx, "some/model", {"prompt_tokens": 100, "completion_tokens": 20, "cost": 0.0012})
    assert usage_summary(ctx) == {"calls": 1, "tokens": 120, "cost_usd": 0.0012, "models": ["some/model"]}


def test_usage_falls_back_to_listed_price(monkeypatch):
    monkeypatch.setattr(llm, "_prices", lambda: {"some/model": (0.000001, 0.000002)})
    ctx = CoachContext()
    record_usage(ctx, "some/model", {"prompt_tokens": 1000, "completion_tokens": 500})
    assert usage_summary(ctx)["cost_usd"] == pytest.approx(0.002)


def test_complete_json_records_usage(monkeypatch):
    class Reply:
        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": "{\"name\": \"Sam\"}"}}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 10, "cost": 0.0001}}

    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: Reply())
    ctx = CoachContext(model="some/model", openrouter_api_key="sk-or-v1-FAKE")
    assert llm.complete_json("system", "user", ctx) == {"name": "Sam"}
    assert usage_summary(ctx)["tokens"] == 60


def test_offline_run_costs_nothing():
    client = TestClient(__import__("app.main", fromlist=["app"]).app)
    out = client.post("/api/coach", json={"resume_text": RESUME}).json()
    assert out["usage"] == {"calls": 0, "tokens": 0, "cost_usd": 0, "models": []}


def test_state_endpoint_picks_a_session_back_up():
    from app.main import app

    client = TestClient(app)
    first = client.post("/api/coach", json={"resume_text": RESUME}).json()
    again = client.get("/api/coach/state", params={"thread_id": first["thread_id"]}).json()
    assert again["profile"] == first["profile"] and again["target_roles"] == first["target_roles"]
    assert client.get("/api/coach/state", params={"thread_id": "nope"}).status_code == 404


def test_match_again_uses_new_jds_without_rereading_the_resume():
    from app.main import app

    client = TestClient(app)
    first = client.post("/api/coach", json={"resume_text": RESUME}).json()
    assert {r["job_id"] for r in first["target_roles"]}.isdisjoint({"riverbend"})  # demo postings only
    saved = client.post("/api/jobs", json={"text": JD}).json()
    again = client.post("/api/coach/roles", json={"thread_id": first["thread_id"]}).json()
    assert again["profile"] == first["profile"]
    assert again["target_roles"][0]["job_id"] == saved["job_id"]


def test_match_again_needs_a_profile():
    from app.main import app

    client = TestClient(app)
    assert client.post("/api/coach/roles", json={"thread_id": "empty"}).status_code == 400


# ---------- with a real database: run with TEST_DATABASE_URL set (docker compose up db) ----------

PG = os.getenv("TEST_DATABASE_URL")


@pytest.mark.skipif(not PG, reason="set TEST_DATABASE_URL to the docker compose database to run")
def test_profile_survives_a_restart_and_no_key_is_saved():
    import psycopg

    from app.career.graph import postgres_checkpointer

    thread = f"restart-{uuid.uuid4()}"
    cfg = {"configurable": {"thread_id": thread}}
    ctx = CoachContext(openrouter_api_key="sk-or-v1-FAKE-KEY-FOR-THE-LEAK-TEST")
    first = compile_with_memory(postgres_checkpointer(PG)).invoke(
        {"resume_text": RESUME, "intake_answers": []}, cfg, context=ctx)

    # A new checkpointer and a new graph: what a backend restart looks like.
    restarted = compile_with_memory(postgres_checkpointer(PG))
    assert restarted.get_state(cfg).values["profile"] == first["profile"]

    with psycopg.connect(PG) as conn:
        rows = conn.execute(
            "select checkpoint::text, metadata::text from checkpoints where thread_id = %s", (thread,)).fetchall()
        blobs = conn.execute("select blob from checkpoint_blobs where thread_id = %s", (thread,)).fetchall()
        writes = conn.execute("select blob from checkpoint_writes where thread_id = %s", (thread,)).fetchall()
    raw = repr(rows) + repr(blobs) + repr(writes)
    assert rows and "sk-or-" not in raw


def test_reply_shows_only_this_runs_notes():
    """errors accumulates on the thread (operator.add); the reply must not repeat old notes."""
    from app.main import app

    client = TestClient(app)
    first = client.post("/api/coach", json={"resume_text": RESUME}).json()
    assert any("demo postings" in e for e in first["errors"])
    client.post("/api/jobs", json={"text": JD})
    again = client.post("/api/coach/roles", json={"thread_id": first["thread_id"]}).json()
    assert again["errors"] == []
