"""Session 11 verification: a bounded evaluator-optimizer loop that stops for a human.
Offline model: the writer appends missing keywords and the critic is deterministic, so these
tests check the architecture (loop limit, approval gate, edits kept), not writing quality."""
import os
import uuid
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.career import resume
from app.career.graph import compile_with_memory
from app.career.llm import CoachContext

RESUME = (Path(__file__).parent / "fixtures" / "resume.md").read_text()  # Python, SQL, Tableau
JOB = {"job_id": "jd-ml", "title": "Machine Learning Engineer", "company": "Riverbend Health",
       "skills": ["python", "sql", "pytorch", "docker"]}
BACKED_JOB = {"job_id": "jd-analyst", "title": "Data Analyst", "company": "Brightpath",
              "skills": ["python", "sql", "tableau"]}
CTX = CoachContext(model="offline", openrouter_api_key="sk-or-v1-FAKE-KEY-FOR-THE-LEAK-TEST")


def setup(job=JOB, saver=None):
    graph = compile_with_memory(saver)
    cfg = {"configurable": {"thread_id": f"t-{uuid.uuid4()}"}}
    graph.invoke({"resume_text": RESUME, "intake_answers": [], "request": "intake"}, cfg, context=CTX)
    out = graph.invoke({"request": "resume", "resume_job": job}, cfg, context=CTX)
    return graph, cfg, out


def paused(out) -> dict:
    assert "__interrupt__" in out, "the run should be paused for a human"
    return out["__interrupt__"][0].value


def test_loop_pauses_for_review_with_draft_and_score():
    _, _, out = setup()
    review = paused(out)
    assert review["coverage"] == 100 and review["draft"] != review["original"]


def test_nothing_is_saved_before_approval():
    _, _, out = setup()
    paused(out)
    assert out.get("approved_resumes", {}) == {}


def test_critic_flags_invented_skills():
    _, _, out = setup()
    flags = paused(out)["fact_flags"]
    assert any("pytorch" in f for f in flags) and any("docker" in f for f in flags)
    assert not any(f.startswith("python") for f in flags)  # in the profile: backed


def test_approval_is_blocked_while_claims_are_unbacked():
    graph, cfg, _ = setup()
    out = graph.invoke(Command(resume={"action": "approve"}), cfg, context=CTX)
    assert out.get("approved_resumes", {}) == {}
    assert "blocked" in paused(out)["notice"]


def test_edits_at_the_pause_are_kept_then_approved():
    graph, cfg, out = setup()
    honest = paused(out)["original"] + "\nLearning now: PyTorch basics, Docker for my projects."
    honest = honest.replace("PyTorch", "deep learning frameworks").replace("Docker", "containers")
    out = graph.invoke(Command(resume={"action": "edit", "text": honest, "approve": True}), cfg, context=CTX)
    saved = out["approved_resumes"]["jd-ml"]
    assert saved["text"] == honest and out["resume_status"] == "approved"


def test_edit_without_approve_waits_again_with_the_edit():
    graph, cfg, out = setup()
    text = paused(out)["original"] + "\nA small edit."
    out = graph.invoke(Command(resume={"action": "edit", "text": text}), cfg, context=CTX)
    assert paused(out)["draft"] == text


def test_reject_saves_nothing():
    graph, cfg, _ = setup()
    out = graph.invoke(Command(resume={"action": "reject"}), cfg, context=CTX)
    assert out["resume_status"] == "rejected" and out.get("approved_resumes", {}) == {}


def test_backed_draft_can_be_approved_directly():
    graph, cfg, out = setup(BACKED_JOB)
    assert paused(out)["fact_flags"] == []
    out = graph.invoke(Command(resume={"action": "approve"}), cfg, context=CTX)
    assert "jd-analyst" in out["approved_resumes"]


def test_loop_stops_at_three_rounds(monkeypatch):
    """A writer that never improves: the router must still stop after MAX_ROUNDS."""
    monkeypatch.setattr(resume, "coverage", lambda draft, skills: (10, list(skills)))
    _, _, out = setup()
    review = paused(out)
    assert review["round"] == resume.MAX_ROUNDS
    assert [r["round"] for r in review["rounds"]] == [1, 2, 3]


def test_good_coverage_stops_after_one_round():
    _, _, out = setup()
    assert paused(out)["round"] == 1


def test_two_jds_keep_two_approved_resumes():
    graph, cfg, _ = setup(BACKED_JOB)
    graph.invoke(Command(resume={"action": "approve"}), cfg, context=CTX)
    other = {**BACKED_JOB, "job_id": "jd-other", "title": "BI Analyst"}
    graph.invoke({"request": "resume", "resume_job": other}, cfg, context=CTX)
    out = graph.invoke(Command(resume={"action": "approve"}), cfg, context=CTX)
    assert set(out["approved_resumes"]) == {"jd-analyst", "jd-other"}


def test_no_key_in_the_paused_checkpoint():
    saver = InMemorySaver()
    setup(saver=saver)
    assert "sk-or-" not in repr(saver.storage) + repr(saver.blobs) + repr(saver.writes)


PG = os.getenv("TEST_DATABASE_URL")


@pytest.mark.skipif(not PG, reason="set TEST_DATABASE_URL to the docker compose database to run")
def test_a_paused_review_survives_a_restart():
    from app.career.graph import postgres_checkpointer

    graph, cfg, _ = setup(BACKED_JOB, saver=postgres_checkpointer(PG))
    restarted = compile_with_memory(postgres_checkpointer(PG))  # a new process, the same database
    paused_state = restarted.get_state(cfg)
    assert paused_state.next == ("resume",)  # the parent waits inside its Resume section (Session 12)
    assert "draft" in paused_state.interrupts[0].value
    out = restarted.invoke(Command(resume={"action": "approve"}), cfg, context=CTX)
    assert "jd-analyst" in out["approved_resumes"]


def test_resume_api_start_pause_decide():
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    thread = client.post("/api/coach", json={"resume_text": RESUME}).json()["thread_id"]
    job_id = client.post("/api/jobs", json={"text": "Data Analyst at Brightpath\nSQL, Python and Tableau dashboards for school leaders."}).json()["job_id"]
    out = client.post("/api/resume/start", json={"thread_id": thread, "job_id": job_id}).json()
    assert out["status"] == "waiting" and out["review"]["coverage"] >= 85
    assert client.get("/api/resume", params={"thread_id": thread}).json()["status"] == "waiting"
    done = client.post("/api/resume/decide", json={"thread_id": thread, "action": "approve"}).json()
    assert done["status"] == "approved" and job_id in done["approved_resumes"]
    assert client.post("/api/resume/decide", json={"thread_id": thread, "action": "approve"}).status_code == 409
    # The intake still works on the same thread after a resume run.
    again = client.post("/api/coach", json={"thread_id": thread, "resume_text": RESUME}).json()
    assert again["profile"]["name"] == "Sam Lee" and job_id in again["approved_resumes"]
