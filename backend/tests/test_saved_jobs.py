"""Session 10: the job descriptions a student pastes are saved, then searched before the demo postings.
Offline: a fake embedding function stands in for OpenRouter, so no key and no network are used."""
import hashlib

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.career import jobs
from app.career.graph import compile_with_memory
from app.career.llm import CoachContext

PROFILE_RESUME = """Name: Sam Lee
Current role: Data Analyst
Years of experience: 4
Skills: SQL, Python, Tableau
Interests: machine learning, healthcare
Target role: Machine Learning Engineer
"""

JD_ML = """Machine Learning Engineer at Riverbend Health (a JD I found)
We are hiring an engineer to build models that predict missed appointments.
You will use Python, SQL and PyTorch, ship models with Docker, and work with clinicians.
"""
JD_SALES = """Account Executive at Northstar Software
Own a territory, run discovery calls and close deals. Strong communication and leadership.
Experience with a CRM and quota attainment.
"""
FAKE_KEY = "sk-or-v1-FAKE-KEY-FOR-TESTS"


def fake_embed(texts, api_key, ctx=None):
    """Deterministic stand-in vectors: texts that share words get similar vectors."""
    assert api_key == FAKE_KEY
    out = []
    for t in texts:
        v = [0.0] * jobs.EMBEDDING_DIM
        for w in jobs.WORD.findall(t.lower()):
            v[int(hashlib.md5(w.encode()).hexdigest(), 16) % jobs.EMBEDDING_DIM] += 1.0
        out.append(v)
    return out


def ctx(**kw) -> CoachContext:
    return CoachContext(model="offline", **kw)


def run_graph(context: CoachContext, thread: str = "t"):
    graph = compile_with_memory()
    return graph.invoke({"resume_text": PROFILE_RESUME, "intake_answers": []},
                        {"configurable": {"thread_id": thread}}, context=context)


def test_offline_save_reads_skills_from_prose():
    saved = jobs.save_job(JD_ML, ctx())
    assert saved["title"].startswith("Machine Learning Engineer")
    assert {"python", "sql", "pytorch", "docker"} <= set(saved["skills"])
    assert saved["embedded"] is False  # no key: saved, but not embedded


def test_saving_the_same_jd_twice_updates_it():
    jobs.save_job(JD_ML, ctx())
    jobs.save_job(JD_ML, ctx())
    assert len(jobs.store().list("me")) == 1


def test_too_short_is_refused_with_a_clear_message():
    with pytest.raises(ValueError, match="too short"):
        jobs.save_job("Data job", ctx())


def test_saved_jds_are_searched_instead_of_the_demo_postings():
    jobs.save_job(JD_ML, ctx())
    jobs.save_job(JD_SALES, ctx())
    out = run_graph(ctx())
    assert {r["source"] for r in out["role_candidates"]} == {"saved"}
    assert out["target_roles"][0]["title"].startswith("Machine Learning Engineer")


def test_no_saved_jds_falls_back_to_demo_with_a_note():
    out = run_graph(ctx())
    assert {r["source"] for r in out["role_candidates"]} == {"demo"}
    assert any("demo postings" in e for e in out["errors"])


def test_owners_do_not_see_each_others_jds():
    jobs.save_job(JD_SALES, ctx(owner="alex"))
    out = run_graph(ctx(owner="sam"))
    assert {r["source"] for r in out["role_candidates"]} == {"demo"}


def test_meaning_match_retrieves_saved_jds_by_vector(monkeypatch):
    monkeypatch.setattr(jobs, "embed", fake_embed)
    jobs.save_job(JD_SALES, ctx(openrouter_api_key=FAKE_KEY))
    saved = jobs.save_job(JD_ML, ctx(openrouter_api_key=FAKE_KEY))
    assert saved["embedded"] is True
    out = run_graph(ctx(openrouter_api_key=FAKE_KEY, retriever="pgvector"))
    assert out["role_candidates"][0]["job_id"] == saved["job_id"]


def test_meaning_match_without_embeddings_falls_back_to_word_match(monkeypatch):
    monkeypatch.setattr(jobs, "embed", fake_embed)
    jobs.save_job(JD_ML, ctx())  # saved without a key: no vector
    out = run_graph(ctx(openrouter_api_key=FAKE_KEY, retriever="pgvector"))
    assert out["role_candidates"] and any("word match" in e for e in out["errors"])


def test_vectors_and_keys_never_reach_state_or_checkpoints(monkeypatch):
    monkeypatch.setattr(jobs, "embed", fake_embed)
    jobs.save_job(JD_ML, ctx(openrouter_api_key=FAKE_KEY))
    saver = InMemorySaver()
    graph = compile_with_memory(saver)
    out = graph.invoke({"resume_text": PROFILE_RESUME, "intake_answers": []},
                       {"configurable": {"thread_id": "v"}}, context=ctx(openrouter_api_key=FAKE_KEY, retriever="pgvector"))
    assert all("embedding" not in r and "text" not in r for r in out["role_candidates"])
    raw = repr(saver.storage) + repr(saver.blobs) + repr(saver.writes)
    assert "sk-or-" not in raw


def test_api_saves_lists_and_deletes():
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    saved = client.post("/api/jobs", json={"text": JD_ML}).json()
    assert client.get("/api/jobs").json()["jobs"][0]["job_id"] == saved["job_id"]
    assert client.delete(f"/api/jobs/{saved['job_id']}").status_code == 200
    assert client.get("/api/jobs").json()["jobs"] == []
    assert client.post("/api/jobs", json={"text": "short"}).status_code == 400


def test_a_pasted_link_shows_on_saved_jobs_and_matches():
    saved = jobs.save_job("Link: https://jobs.example.com/ml-123\n\n" + JD_ML, ctx())
    assert saved["url"] == "https://jobs.example.com/ml-123"
    assert jobs.store().list("me")[0]["url"] == "https://jobs.example.com/ml-123"
    roles = run_graph(ctx())["target_roles"]
    assert roles[0]["url"] == "https://jobs.example.com/ml-123"


def test_anthropic_key_for_coaching_plus_openrouter_key_for_embeddings(monkeypatch):
    monkeypatch.setattr(jobs, "embed", fake_embed)
    both = ctx(openrouter_api_key="sk-ant-api03-FAKE", embedding_api_key=FAKE_KEY)
    assert jobs.save_job(JD_ML, both)["embedded"] is True
    found, notes = jobs.search({"target_role": "machine learning engineer", "skills": [], "interests": []},
                               CoachContext(model="offline", openrouter_api_key="sk-ant-api03-FAKE",
                                            embedding_api_key=FAKE_KEY, retriever="pgvector"))
    assert found and not notes


def test_anthropic_key_alone_cannot_embed():
    from app.career.llm import embedding_key

    assert embedding_key(ctx(openrouter_api_key="sk-ant-api03-FAKE")) == ""
    assert embedding_key(ctx(openrouter_api_key=FAKE_KEY)) == FAKE_KEY
    assert "sk-ant" not in repr(ctx(openrouter_api_key="sk-ant-api03-FAKE", embedding_api_key=FAKE_KEY))
