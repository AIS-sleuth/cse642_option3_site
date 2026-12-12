"""Session 12: the interview subgraph, the Store across threads, the supervisor's next step,
Export/Import, and the end-to-end run that is the MVP's eval. Offline: no key, no network."""
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from app.career import interview, memory
from app.career.graph import compile_with_memory
from app.career.llm import CoachContext

RESUME = (Path(__file__).parent / "fixtures" / "resume.md").read_text()
JD = """Data Analyst at Brightpath Learning
Own the dashboards school leaders read every Monday. SQL, Python and Tableau daily.
"""
CTX = CoachContext(model="offline")
STRONG = ("I built a Python and SQL pipeline that cut the weekly report from 6 hours to 40 minutes for "
          "12 clinics, then trained two analysts to run it, documented every step, and added checks so a bad "
          "load never reached the dashboard leaders read on Monday morning before their staff meeting.")
WEAK = "I am not sure."


def fresh():
    saver, store = InMemorySaver(), InMemoryStore()
    return compile_with_memory(saver, store), store


def cfg(thread):
    return {"configurable": {"thread_id": thread}}


def build_profile(graph, thread="t"):
    return graph.invoke({"resume_text": RESUME, "intake_answers": [], "request": "intake"}, cfg(thread), context=CTX)


def asking(out):
    return next(i.value for i in out["__interrupt__"] if "question" in i.value)


JOB = {"job_id": "jd-a", "title": "Data Analyst", "company": "Brightpath", "skills": ["sql", "python", "tableau"]}


def test_interview_asks_five_questions_then_scores():
    graph, _ = fresh()
    build_profile(graph)
    out = graph.invoke({"request": "interview", "interview_job": JOB}, cfg("t"), context=CTX)
    numbers = []
    for _ in range(interview.QUESTION_COUNT):
        numbers.append(asking(out)["question"]["number"])
        out = graph.invoke(Command(resume=STRONG), cfg("t"), context=CTX)
    assert numbers == [1, 2, 3, 4, 5] and "__interrupt__" not in out
    card = out["scorecards"]["jd-a"]
    assert len(card["questions"]) == 5 and card["average"] >= 4


def test_difficulty_goes_up_after_strong_and_down_after_weak():
    graph, _ = fresh()
    build_profile(graph)
    out = graph.invoke({"request": "interview", "interview_job": JOB}, cfg("t"), context=CTX)
    assert asking(out)["question"]["level"] == 2
    out = graph.invoke(Command(resume=STRONG), cfg("t"), context=CTX)
    assert asking(out)["question"]["level"] == 3
    out = graph.invoke(Command(resume=WEAK), cfg("t"), context=CTX)
    assert asking(out)["question"]["level"] == 2


def test_question_does_not_change_on_resume():
    """pick_question runs before the pause; resuming must not pick a new one."""
    graph, _ = fresh()
    build_profile(graph)
    first = asking(graph.invoke({"request": "interview", "interview_job": JOB}, cfg("t"), context=CTX))
    again = next(i.value for i in graph.get_state(cfg("t")).interrupts)
    assert first == again


def test_store_remembers_across_threads():
    graph, store = fresh()
    build_profile(graph, "week-1")
    assert store.get(memory.NAMESPACE, "profile").value["name"] == "Sam Lee"
    out = graph.invoke({"request": "match"}, cfg("week-3"), context=CTX)  # a brand-new thread
    assert out["profile"]["name"] == "Sam Lee" and out["target_roles"]


def test_supervisor_proposes_the_next_step():
    graph, _ = fresh()
    out = build_profile(graph)
    assert out["next_step"]["section"] == "jobs"  # profile done, no JD saved yet


def test_end_to_end_then_restart_keeps_everything():
    """The MVP eval: profile -> JD -> match -> resume approved -> interview, then a restart."""
    from app.main import app

    client = TestClient(app)
    thread = client.post("/api/coach", json={"resume_text": RESUME}).json()["thread_id"]
    job_id = client.post("/api/jobs", json={"text": JD}).json()["job_id"]
    roles = client.post("/api/coach/roles", json={"thread_id": thread}).json()
    assert roles["target_roles"][0]["job_id"] == job_id
    assert roles["next_step"]["section"] == "resume"
    review = client.post("/api/resume/start", json={"thread_id": thread, "job_id": job_id}).json()["review"]
    assert review["fact_flags"] == []
    done = client.post("/api/resume/decide", json={"thread_id": thread, "action": "approve"}).json()
    assert job_id in done["approved_resumes"]
    out = client.post("/api/interview/start", json={"thread_id": thread, "job_id": job_id}).json()
    for _ in range(5):
        assert out["asking"]
        out = client.post("/api/interview/answer", json={"thread_id": thread, "answer": STRONG}).json()
    assert out["scorecard"]["job_id"] == job_id
    # "Restart": a new session recalls everything from the Store.
    again = client.post("/api/coach/recall", json={}).json()
    assert again["thread_id"] != thread
    assert again["profile"]["name"] == "Sam Lee"
    assert job_id in again["approved_resumes"] and job_id in again["scorecards"]
    assert "ready" in again["next_step"]["text"].lower()  # strong answers: nothing left but to apply


def test_export_then_import_into_a_fresh_store():
    import app.main as main
    from app.career import jobs

    client = TestClient(main.app)
    thread = client.post("/api/coach", json={"resume_text": RESUME}).json()["thread_id"]
    job_id = client.post("/api/jobs", json={"text": JD}).json()["job_id"]
    client.post("/api/resume/start", json={"thread_id": thread, "job_id": job_id})
    client.post("/api/resume/decide", json={"thread_id": thread, "action": "approve"})
    exported = client.get("/api/export").json()
    assert exported["profile"]["name"] == "Sam Lee" and exported["approved_resumes"] and exported["jobs"]

    # A fresh clone: empty job store, empty Store.
    jobs.use_store(jobs.MemoryStore())
    main.coach_store = InMemoryStore()
    main.coach_graph = compile_with_memory(InMemorySaver(), main.coach_store)
    assert client.post("/api/coach/recall", json={}).status_code == 404
    counts = client.post("/api/import", json=exported).json()
    assert counts == {"jobs": 1, "approved_resumes": 1, "scorecards": 0, "story_sets": 0, "resumes": 0, "profile": True}
    again = client.post("/api/coach/recall", json={}).json()
    assert again["profile"]["name"] == "Sam Lee" and job_id in again["approved_resumes"]
    assert client.post("/api/import", json={**exported, "app": "other"}).status_code == 400


PG = os.getenv("TEST_DATABASE_URL")


@pytest.mark.skipif(not PG, reason="set TEST_DATABASE_URL to the docker compose database to run")
def test_postgres_store_survives_a_restart():
    from app.career.graph import postgres_checkpointer, postgres_store

    graph = compile_with_memory(postgres_checkpointer(PG), postgres_store(PG))
    build_profile(graph, "pg-week-1")
    restarted = compile_with_memory(postgres_checkpointer(PG), postgres_store(PG))
    out = restarted.invoke({"request": "match"}, cfg(f"pg-week-3-{os.getpid()}"), context=CTX)
    assert out["profile"]["name"] == "Sam Lee"
