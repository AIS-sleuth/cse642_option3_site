"""STAR stories and resume lines: the job's 3 greatest needs, one story and one line per need, drafted in
parallel. Offline by default; a fake complete_json stands in for a model (OpenRouter or Anthropic alike)."""
from pathlib import Path

from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from app.career import stories
from app.career.graph import compile_with_memory
from app.career.llm import CoachContext

RESUME = (Path(__file__).parent / "fixtures" / "resume.md").read_text()
JOB = {
    "job_id": "jd-1", "title": "Data Engineer", "company": "Lakeview", "url": "",
    "skills": ["python", "airflow", "dbt", "sql"],
    "text": "Data Engineer at Lakeview. Build reliable pipelines with Airflow and dbt. Own data quality. Python and SQL.",
}
STAR = ("situation", "task", "action", "result", "resume_line")


def fresh():
    return compile_with_memory(InMemorySaver(), InMemoryStore())


def cfg(thread="t"):
    return {"configurable": {"thread_id": thread}}


def with_profile(graph, ctx):
    graph.invoke({"resume_text": RESUME, "intake_answers": [], "request": "intake"}, cfg(), context=ctx)


def run_stories(graph, ctx, job=JOB):
    return graph.invoke({"request": "stories", "stories_job": job}, cfg(), context=ctx)


def test_offline_gives_three_star_stories_and_resume_lines():
    graph, ctx = fresh(), CoachContext(model="offline")
    with_profile(graph, ctx)
    story_set = run_stories(graph, ctx)["story_sets"]["jd-1"]
    assert [n["need"] for n in story_set["needs"]] == ["python", "airflow", "dbt"]  # the posting's top skills
    assert [s["rank"] for s in story_set["stories"]] == [1, 2, 3]
    for s in story_set["stories"]:
        assert all(s[k] for k in STAR)
        assert "[" in s["result"] and "[" in s["resume_line"]  # specifics stay fill-ins, never invented


def fake_model(calls):
    """Needs first, then one story per need. Records each call, as a real model's usage would."""
    def complete_json(system, user, ctx, temperature=0):
        calls.append(system)
        if system == stories.NEEDS_SYSTEM:
            return {"needs": [
                {"need": "Reliable pipelines", "why": "Own data quality.", "skills": ["airflow", "dbt"]},
                {"need": "Data modelling", "why": "Models the business trusts.", "skills": ["sql"]},
                {"need": "Stakeholder trust", "why": "Leaders read the numbers.", "skills": []},
                {"need": "A fourth one", "why": "Ignored: only 3 are kept.", "skills": []},
            ]}
        need = user.split("NEED #", 1)[1].split("\n", 1)[0]
        return {"situation": f"At [company], {need}", "task": "I owned [goal].", "action": "I used Airflow and dbt.",
                "result": "Cut failures by [result: %].", "resume_line": "Rebuilt [pipeline] in Airflow, cutting [result: %].",
                "recall": "When did a pipeline break?", "where": "Target"}
    return complete_json


def test_model_picks_needs_and_drafts_one_story_per_need(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(stories, "complete_json", fake_model(calls))
    graph, ctx = fresh(), CoachContext(model="some/model", openrouter_api_key="sk-or-v1-FAKE")
    with_profile(graph, CoachContext(model="offline"))
    story_set = run_stories(graph, ctx)["story_sets"]["jd-1"]
    assert calls.count(stories.NEEDS_SYSTEM) == 1 and calls.count(stories.STORY_SYSTEM) == 3  # 3 needs, 3 stories
    assert [s["need"] for s in story_set["stories"]] == ["Reliable pipelines", "Data modelling", "Stakeholder trust"]
    first = story_set["stories"][0]
    assert first["situation"] == "At [company], 1: Reliable pipelines"
    # The draft uses Airflow and dbt, which the profile and resume do not show: flagged, not blocked.
    assert first["new_skills"] == ["airflow", "dbt"]


def test_a_shorter_rerun_does_not_show_old_stories(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(stories, "complete_json", fake_model(calls))
    graph = fresh()
    with_profile(graph, CoachContext(model="offline"))
    run_stories(graph, CoachContext(model="some/model", openrouter_api_key="sk-or-v1-FAKE"))
    short = {**JOB, "skills": ["sql"]}
    again = run_stories(graph, CoachContext(model="offline"), short)["story_sets"]["jd-1"]
    assert len(again["stories"]) == 1 and again["stories"][0]["need"] == "sql"


def test_api_needs_a_profile_then_returns_the_set():
    import app.main as main

    client = TestClient(main.app)
    jd = "Analytics Engineer at Harbor\nModel data in dbt and SQL; build Looker dashboards; mentor analysts.\n"
    job_id = client.post("/api/jobs", json={"text": jd}).json()["job_id"]
    empty = client.post("/api/coach", json={"resume_text": ""}).json()["thread_id"]
    assert client.post("/api/stories", json={"thread_id": empty, "job_id": job_id}).status_code == 400
    thread = client.post("/api/coach", json={"resume_text": RESUME}).json()["thread_id"]
    body = client.post("/api/stories", json={"thread_id": thread, "job_id": job_id}).json()
    assert len(body["story_set"]["stories"]) == 3 and body["usage"]["calls"] == 0  # offline: no model calls
    assert job_id in client.get("/api/stories", params={"thread_id": thread}).json()["story_sets"]
    assert client.post("/api/stories", json={"thread_id": thread, "job_id": "nope"}).status_code == 404
