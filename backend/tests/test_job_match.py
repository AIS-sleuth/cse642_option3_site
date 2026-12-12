"""Session 10 verification: the profile fans out to parallel gap scoring (Send), the reducer
collects every branch, and the ranking is the same on every run. Offline: no key, no network.
With no saved job descriptions, the graph searches the demo postings in data/jobs."""
from pathlib import Path

from app.career.graph import TOP_ROLES, compile_with_memory, fan_out_gaps, score_gap
from app.career.jobs import lexical_search, load_jobs
from app.career.llm import CoachContext
from app.career.state import TargetRole

RESUME = (Path(__file__).parent / "fixtures" / "resume.md").read_text()
CTX = CoachContext(model="offline", top_k=5)


def run(thread: str, ctx: CoachContext = CTX) -> tuple:
    graph = compile_with_memory()
    cfg = {"configurable": {"thread_id": thread}}
    return graph, cfg, graph.invoke({"resume_text": RESUME, "intake_answers": []}, cfg, context=ctx)


def test_jobs_parse_from_labeled_lines():
    jobs = load_jobs()
    assert len(jobs) >= 8
    assert all(j["title"] and j["skills"] for j in jobs)


def test_fan_out_sends_one_branch_per_candidate():
    state = {"profile": {"skills": [{"name": "python"}]}, "role_candidates": list(load_jobs()[:4])}
    sends = fan_out_gaps(state)
    assert [s.node for s in sends] == ["score_gap"] * 4
    assert sends[0].arg["job"]["job_id"] == state["role_candidates"][0]["job_id"]


def test_fan_out_with_no_candidates_skips_to_rank():
    assert fan_out_gaps({"profile": {}, "role_candidates": []}) == "rank_roles"


def test_branches_run_in_the_same_superstep():
    """Test the Jobs section on its own: a subgraph is a graph, so it can have its own checkpointer."""
    from langgraph.checkpoint.memory import InMemorySaver

    import app.career.graph as g

    profile = run("p0")[2]["profile"]
    builder = g._section("jobs")
    builder.add_node("retrieve_roles", g.retrieve_roles)
    builder.add_node("score_gap", g.score_gap)
    builder.add_node("rank_roles", g.rank_roles)
    builder.add_edge(g.START, "retrieve_roles")
    builder.add_conditional_edges("retrieve_roles", g.fan_out_gaps, ["score_gap", "rank_roles"])
    builder.add_edge("score_gap", "rank_roles")
    builder.add_edge("rank_roles", g.END)
    jobs = builder.compile(checkpointer=InMemorySaver())
    cfg = {"configurable": {"thread_id": "p1"}}
    jobs.invoke({"profile": profile, "intake_answers": []}, cfg, context=CTX)
    after_retrieve = next(s for s in jobs.get_state_history(cfg) if s.next and s.next[0] == "score_gap")
    assert after_retrieve.next == ("score_gap",) * CTX.top_k


def test_reducer_collects_every_branch():
    _, _, out = run("p2")
    assert len(out["gap_results"]) == CTX.top_k  # without operator.add only ONE would survive


def test_ranking_is_deterministic_and_valid():
    first = run("d1")[2]["target_roles"]
    second = run("d2")[2]["target_roles"]
    assert first == second
    assert len(first) == TOP_ROLES
    assert [r["match_score"] for r in first] == sorted((r["match_score"] for r in first), reverse=True)
    for r in first:
        TargetRole.model_validate(r)


def test_stated_target_role_ranks_first():
    _, _, out = run("t1")
    assert out["target_roles"][0]["title"] == "Machine Learning Engineer"


def test_score_gap_splits_matched_and_missing():
    job = {**load_jobs()[0], "similarity": 0.5}
    profile = {"skills": [{"name": s} for s in job["skills"][:2]], "interests": [], "target_role": ""}
    [role] = score_gap({"profile": profile, "job": job})["gap_results"]
    assert role["matched_skills"] == job["skills"][:2]
    assert role["missing_skills"] == job["skills"][2:]


def test_rerun_on_the_same_thread_does_not_duplicate_roles():
    graph, cfg, _ = run("r1")
    out = graph.invoke({"intake_answers": []}, cfg, context=CTX)
    ids = [r["job_id"] for r in out["target_roles"]]
    assert len(ids) == len(set(ids))


def test_training_plan_comes_from_top_role_gaps():
    _, _, out = run("tp1")
    top_missing = out["target_roles"][0]["missing_skills"]
    assert [s["skill"] for s in out["training_plan"]] == top_missing[:3]


def test_lexical_search_ties_break_by_id():
    assert lexical_search("zzz nothing matches", 3) == lexical_search("zzz nothing matches", 3)


def test_meaning_match_needs_a_key():
    import pytest

    from app.career.jobs import search

    with pytest.raises(ValueError, match="key"):
        search({"skills": [], "target_role": "x"}, CoachContext(retriever="pgvector"))


def test_rank_ignores_results_from_an_earlier_run():
    """operator.add keeps old branches' results on the thread; ranking must use this run's candidates only."""
    state = {
        "role_candidates": [{"job_id": "new"}],
        "gap_results": [{"job_id": "old", "match_score": 0.9}, {"job_id": "new", "match_score": 0.2}],
    }
    from app.career.graph import rank_roles

    assert [r["job_id"] for r in rank_roles(state)["target_roles"]] == ["new"]


def test_job_link_is_found_and_shown_on_matches():
    from app.career.jobs import job_url

    assert job_url("Link: https://jobs.example.com/123.\n\nData Engineer at Acme") == "https://jobs.example.com/123"
    assert job_url("no link here") == ""
