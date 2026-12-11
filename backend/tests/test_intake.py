"""Session 9 verification: both intake paths give the same validated UserProfile,
and the API key never lands in a checkpoint. Runs offline: no key, no network."""
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver

from app.career.graph import QUESTIONS, compile_with_memory
from app.career.llm import CoachContext
from app.career.state import UserProfile

RESUME = (Path(__file__).parent / "fixtures" / "resume.md").read_text()
ANSWERS = ["Sam Lee", "Data Analyst", "4", "Python, SQL, Tableau", "Healthcare, Machine Learning", "Machine Learning Engineer"]
FAKE_KEY = "sk-or-v1-THIS-IS-A-FAKE-KEY-FOR-THE-LEAK-TEST"


CTX = CoachContext(model="offline", openrouter_api_key=FAKE_KEY)


def cfg(thread: str) -> dict:
    return {"configurable": {"thread_id": thread}}


def run_conversation(graph, thread: str) -> dict:
    out = graph.invoke({"intake_answers": []}, cfg(thread), context=CTX)
    for answer in ANSWERS:
        assert out["pending_question"], "graph should be waiting for an answer"
        out = graph.invoke({"intake_answers": [answer]}, cfg(thread), context=CTX)
    return out


def test_resume_path_produces_valid_profile():
    out = compile_with_memory().invoke({"resume_text": RESUME, "intake_answers": []}, cfg("r1"), context=CTX)
    assert out["intake_path"] == "resume"
    profile = UserProfile.model_validate(out["profile"])
    assert profile.name == "Sam Lee" and profile.years_experience == 4


def test_conversation_path_asks_every_question_once():
    graph = compile_with_memory()
    asked = [graph.invoke({"intake_answers": []}, cfg("c1"), context=CTX)["pending_question"]]
    for answer in ANSWERS[:-1]:
        asked.append(graph.invoke({"intake_answers": [answer]}, cfg("c1"), context=CTX)["pending_question"])
    assert asked == [q for _, q in QUESTIONS]


def test_both_paths_give_identical_profile():
    graph = compile_with_memory()
    from_resume = graph.invoke({"resume_text": RESUME, "intake_answers": []}, cfg("r2"), context=CTX)["profile"]
    from_chat = run_conversation(graph, "c2")["profile"]
    assert from_resume == from_chat


def test_reducer_appends_answers_instead_of_overwriting():
    graph = compile_with_memory()
    run_conversation(graph, "c3")
    assert graph.get_state(cfg("c3")).values["intake_answers"] == ANSWERS


def test_api_key_never_reaches_a_checkpoint():
    saver = InMemorySaver()
    graph = compile_with_memory(saver)
    graph.invoke({"resume_text": RESUME, "intake_answers": []}, cfg("k1"), context=CTX)
    run_conversation(graph, "k2")
    for thread in ("k1", "k2"):
        for snapshot in graph.get_state_history(cfg(thread)):
            assert "sk-or-" not in repr(snapshot.values)
    # and not anywhere in the saver's raw storage (checkpoints, metadata, blobs, writes)
    raw = repr(saver.storage) + repr(saver.blobs) + repr(saver.writes)
    assert "sk-or-" not in raw


def test_key_in_configurable_would_leak():
    """Why the key travels in context: LangGraph copies configurable into checkpoint metadata."""
    saver = InMemorySaver()
    graph = compile_with_memory(saver)
    leaky = {"configurable": {"thread_id": "bad", "openrouter_api_key": FAKE_KEY}}
    graph.invoke({"resume_text": RESUME, "intake_answers": []}, leaky, context=CTX)
    assert "sk-or-" in repr(saver.storage)


def test_bad_profile_is_reported_not_crashed():
    out = compile_with_memory().invoke({"resume_text": "no labels here at all", "intake_answers": []}, cfg("b1"), context=CTX)
    assert out["profile"] == {} and out["errors"]
