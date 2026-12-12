"""Career Companion LangGraph graph. Session 9: dual-path intake that ends in one validated UserProfile.
Session 10: the profile fans out to parallel gap scoring (Send), and a reducer collects the results.

    START -> route_intake --resume------> extract_from_resume -------\
                          --need answer-> ask_next_question -> END    > validate_profile -> END
                          --all answered> extract_from_conversation -/

Session 10 continues from validate_profile:

    validate_profile --profile ok--> retrieve_roles --Send x k--> score_gap (parallel) --> rank_roles
                     --no profile--> END                                                     |
                                                                       build_training_plan <-+ -> END

The conversation path is a loop across invocations: each call appends one answer
(intake_answers has an operator.add reducer), the router checks how many are in, and
either asks the next question and stops, or extracts. The checkpointer, keyed by
thread_id, carries the answers between calls.
"""
import os
from typing import Literal

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Send
from pydantic import ValidationError

from typing_extensions import TypedDict

from .jobs import job_url, search
from .resumes import resume_id_for
from .llm import CoachContext, complete_json
from .interview import ask_question, grade_answer, pick_question, route_after_grade, scorecard, start_interview
from .memory import recall, remember, supervisor
from .resume import review_resume, route_after_score, save_resume, score_resume, start_resume, write_resume
from .state import CareerState, TargetRole, TrainingStep, UserProfile
from .stories import collect_stories, fan_out_stories, pick_needs, write_story

QUESTIONS = [
    ("name", "What's your name?"),
    ("current role", "What is your current role (or most recent one)?"),
    ("years of experience", "How many years of work experience do you have?"),
    ("skills", "List your main skills, separated by commas."),
    ("interests", "What kinds of work interest you? Separate them with commas."),
    ("target role", "What role would be your dream job?"),
]

EXTRACT_SYSTEM = (
    "You extract a career profile. Reply with ONE JSON object with keys: name (string), "
    "current_role (string), years_experience (integer), skills (list of {name, level} where level "
    "is beginner|intermediate|advanced), interests (list of strings), target_role (string). "
    "Use only facts in the text. Use empty values for anything missing."
)


# ---------- router (a conditional edge: returns the NAME of the next node) ----------

def route_intake(state: CareerState) -> Literal["extract_from_resume", "ask_next_question", "extract_from_conversation"]:
    if state.get("resume_text", "").strip():
        return "extract_from_resume"
    if len(state.get("intake_answers", [])) < len(QUESTIONS):
        return "ask_next_question"
    return "extract_from_conversation"


# ---------- nodes (each returns ONLY the keys it changes) ----------

def ask_next_question(state: CareerState) -> dict:
    _, question = QUESTIONS[len(state.get("intake_answers", []))]
    return {"pending_question": question, "intake_path": "conversation"}


def extract_from_resume(state: CareerState, runtime: Runtime[CoachContext]) -> dict:
    data = complete_json(EXTRACT_SYSTEM, state["resume_text"], runtime.context)
    # The id is a hash of the text, so it matches the saved resume this text came from (Select Profile marker).
    return {"profile": data, "intake_path": "resume", "pending_question": "", "profile_resume_id": resume_id_for(state["resume_text"])}


def extract_from_conversation(state: CareerState, runtime: Runtime[CoachContext]) -> dict:
    # Turn the answers into the same labeled text a resume would give, so both paths
    # meet the same extractor. One extractor = one place to fix bugs.
    transcript = "\n".join(f"{label}: {answer}" for (label, _), answer in zip(QUESTIONS, state["intake_answers"]))
    data = complete_json(EXTRACT_SYSTEM, transcript, runtime.context)
    return {"profile": data, "pending_question": "", "profile_resume_id": ""}


def validate_profile(state: CareerState) -> dict:
    try:
        profile = UserProfile.model_validate(state.get("profile") or {}).normalized()
    except ValidationError as e:
        return {"profile": {}, "errors": [f"profile failed validation: {e.error_count()} error(s)"]}
    return {"profile": profile.model_dump()}


# ---------- Session 10: retrieve, fan out, reduce ----------

TOP_ROLES = 3


def route_after_profile(state: CareerState) -> Literal["retrieve_roles", "__end__"]:
    profile = state.get("profile") or {}
    return "retrieve_roles" if profile.get("skills") or profile.get("target_role") else END


def retrieve_roles(state: CareerState, runtime: Runtime[CoachContext]) -> dict:
    """Retrieval is just a node: profile in, candidate postings out. The context picks the backend
    and whose saved job descriptions to search."""
    jobs, notes = search(state["profile"], runtime.context)
    # Only plain fields go into State: never the vectors, and never the full JD text twice.
    keep = ("job_id", "title", "company", "skills", "interests", "similarity", "source")
    update: dict = {"role_candidates": [{k: j.get(k) for k in keep} | {"url": j.get("url") or job_url(j.get("text", ""))} for j in jobs]}
    if notes:
        update["errors"] = notes
    return update


class GapTask(TypedDict):
    """What ONE parallel score_gap branch sees. A Send carries its own input, not the whole State."""

    profile: dict
    job: dict


def fan_out_gaps(state: CareerState) -> list[Send] | Literal["rank_roles"]:
    """The map step: one Send per candidate posting, all run in the same superstep."""
    jobs = state.get("role_candidates", [])
    if not jobs:
        return "rank_roles"
    return [Send("score_gap", {"profile": state["profile"], "job": job}) for job in jobs]


def score_gap(task: GapTask) -> dict:
    """One posting against one profile. Returns a ONE-item list: the reducer appends it."""
    have = {s["name"] for s in task["profile"].get("skills", [])}
    need = task["job"]["skills"]
    matched = [s for s in need if s in have]
    coverage = len(matched) / len(need) if need else 0.0
    interest = 1.0 if set(task["profile"].get("interests", [])) & set(task["job"]["interests"]) else 0.0
    target = task["profile"].get("target_role", "").lower().strip()
    is_target = 1.0 if target and target in task["job"]["title"].lower() else 0.0
    # Weights are a product decision, not a law: change them and watch the ranking move.
    score = round(0.5 * coverage + 0.2 * task["job"]["similarity"] + 0.1 * interest + 0.2 * is_target, 3)
    role = TargetRole(
        title=task["job"]["title"],
        company=task["job"]["company"],
        job_id=task["job"]["job_id"],
        match_score=min(score, 1.0),
        matched_skills=matched,
        missing_skills=[s for s in need if s not in have],
        similarity=min(task["job"]["similarity"], 1.0),
        url=task["job"].get("url") or "",
    )
    return {"gap_results": [role.model_dump()]}


def rank_roles(state: CareerState) -> dict:
    """The reduce step. gap_results keeps growing on a thread (operator.add never forgets), so rank
    only this run's candidates, and keep the latest score for each."""
    current = {j["job_id"] for j in state.get("role_candidates", [])}
    best: dict[str, dict] = {}
    for r in state.get("gap_results", []):
        if r["job_id"] in current:
            best[r["job_id"]] = r  # the latest run wins
    ranked = sorted(best.values(), key=lambda r: (-r["match_score"], r["job_id"]))
    return {"target_roles": ranked[:TOP_ROLES]}


FIRST_STEPS = {
    "machine learning": "Finish one end-to-end model on a public dataset and write up what failed.",
    "pytorch": "Rebuild a small classifier from a PyTorch tutorial, then change one layer and compare.",
    "mlops": "Wrap a model in an API, add a test, and run it in Docker.",
    "docker": "Put one of your projects in a container and run it with docker compose.",
    "statistics": "Redo one analysis with a confidence interval and explain it in plain words.",
    "experimentation": "Design an A/B test for a feature you use daily: metric, sample size, stop rule.",
    "dbt": "Model three raw tables into one clean table with dbt tests.",
    "langgraph": "Rebuild this Career Companion's intake graph from the State contract.",
}


def build_training_plan(state: CareerState) -> dict:
    """Stretch: the missing skills of the top role become a short, ordered plan."""
    roles = state.get("target_roles", [])
    if not roles:
        return {"training_plan": []}
    top = roles[0]
    steps = [
        TrainingStep(
            skill=skill,
            why=f"{top['title']}{' at ' + top['company'] if top['company'] else ''} asks for it, "
            "and your profile does not show it yet.",
            first_step=FIRST_STEPS.get(skill, f"Find one free course on {skill} and build something small with it."),
        ).model_dump()
        for skill in top["missing_skills"][:3]
    ]
    return {"training_plan": steps}


# ---------- LangGraph wiring: one LangGraph subgraph per left-panel section (Session 12) ----------

def _section(name: str) -> StateGraph:
    return StateGraph(CareerState, context_schema=CoachContext)


def profile_graph():
    """Session 9: a resume or six questions end in one validated profile."""
    g = _section("profile")
    g.add_node("ask_next_question", ask_next_question)
    g.add_node("extract_from_resume", extract_from_resume)
    g.add_node("extract_from_conversation", extract_from_conversation)
    g.add_node("validate_profile", validate_profile)
    g.add_conditional_edges(START, route_intake)
    g.add_edge("ask_next_question", END)
    g.add_edge("extract_from_resume", "validate_profile")
    g.add_edge("extract_from_conversation", "validate_profile")
    g.add_edge("validate_profile", END)
    return g.compile()


def jobs_graph():
    """Session 10: retrieve your saved JDs, score them in parallel, rank, plan."""
    g = _section("jobs")
    g.add_node("retrieve_roles", retrieve_roles)
    g.add_node("score_gap", score_gap)
    g.add_node("rank_roles", rank_roles)
    g.add_node("build_training_plan", build_training_plan)
    g.add_edge(START, "retrieve_roles")
    g.add_conditional_edges("retrieve_roles", fan_out_gaps, ["score_gap", "rank_roles"])
    g.add_edge("score_gap", "rank_roles")  # rank_roles waits for EVERY score_gap branch
    g.add_edge("rank_roles", "build_training_plan")
    g.add_edge("build_training_plan", END)
    return g.compile()


def resume_graph():
    """Session 11: a bounded rewrite loop, then a pause for your approval."""
    g = _section("resume")
    g.add_node("start_resume", start_resume)
    g.add_node("write_resume", write_resume)
    g.add_node("score_resume", score_resume)
    g.add_node("review_resume", review_resume, destinations=("review_resume", "save_resume", END))
    g.add_node("save_resume", save_resume)
    g.add_edge(START, "start_resume")
    g.add_edge("start_resume", "write_resume")
    g.add_edge("write_resume", "score_resume")
    g.add_conditional_edges("score_resume", route_after_score, ["write_resume", "review_resume"])
    g.add_edge("save_resume", END)
    return g.compile()


def interview_graph():
    """Session 12: five questions, one pause per answer, adaptive difficulty, a scorecard."""
    g = _section("interview")
    g.add_node("start_interview", start_interview)
    g.add_node("pick_question", pick_question)
    g.add_node("ask_question", ask_question)
    g.add_node("grade_answer", grade_answer)
    g.add_node("scorecard", scorecard)
    g.add_edge(START, "start_interview")
    g.add_edge("start_interview", "pick_question")
    g.add_edge("pick_question", "ask_question")
    g.add_edge("ask_question", "grade_answer")
    g.add_conditional_edges("grade_answer", route_after_grade, ["pick_question", "scorecard"])
    g.add_edge("scorecard", END)
    return g.compile()


def stories_graph():
    """STAR stories and resume lines: pick the job's 3 greatest needs, draft one story and line per need in parallel."""
    g = _section("stories")
    g.add_node("pick_needs", pick_needs)
    g.add_node("write_story", write_story)
    g.add_node("collect_stories", collect_stories)
    g.add_edge(START, "pick_needs")
    g.add_conditional_edges("pick_needs", fan_out_stories, ["write_story", "collect_stories"])
    g.add_edge("write_story", "collect_stories")  # collect_stories waits for EVERY write_story branch
    g.add_edge("collect_stories", END)
    return g.compile()


APPENDED = ("intake_answers", "errors", "gap_results")  # the operator.add keys in CareerState


def as_node(subgraph):
    """Run a section LangGraph subgraph inside a parent node and return ONLY what it changed.

    A compiled subgraph added directly as a node hands back its whole final State, and the parent
    applies its reducers to that: every operator.add list would be appended twice. So the parent
    node runs the subgraph and returns the difference: the new tail of each appended list, and any
    other key whose value changed. Interrupts inside the subgraph still pause the whole run, and the
    checkpointer resumes the subgraph where it stopped."""

    def node(state: CareerState, runtime: Runtime[CoachContext]) -> dict:
        out = subgraph.invoke(state, context=runtime.context)
        update = {}
        for key, value in out.items():
            if key in APPENDED:
                new = value[len(state.get(key, [])):]
                if new:
                    update[key] = new
            elif state.get(key) != value:
                update[key] = value
        return update

    return node


SECTIONS = {"intake": "profile", "match": "jobs", "resume": "resume", "interview": "interview", "stories": "stories"}


def route_section(state: CareerState) -> str:
    """The parent's router: the section the left panel asked for."""
    return SECTIONS.get(state.get("request") or "intake", "profile")


def after_profile(state: CareerState) -> str:
    """After the intake: a finished, usable profile goes straight on to matching (as in Session 10)."""
    if state.get("pending_question"):
        return "remember"
    return "jobs" if route_after_profile(state) == "retrieve_roles" else "remember"


def build_graph() -> StateGraph:
    """The parent LangGraph graph. Each section is a compiled LangGraph subgraph used as ONE node; they share CareerState,
    so they read and write the same keys. recall and remember connect a thread to the Store."""
    g = StateGraph(CareerState, context_schema=CoachContext)
    g.add_node("recall", recall)
    g.add_node("profile", as_node(profile_graph()))
    g.add_node("jobs", as_node(jobs_graph()))
    g.add_node("resume", as_node(resume_graph()))
    g.add_node("interview", as_node(interview_graph()))
    g.add_node("stories", as_node(stories_graph()))
    g.add_node("remember", remember)
    g.add_node("supervisor", supervisor)
    g.add_edge(START, "recall")
    g.add_conditional_edges("recall", route_section, ["profile", "jobs", "resume", "interview", "stories"])
    g.add_conditional_edges("profile", after_profile, ["jobs", "remember"])
    for name in ("jobs", "resume", "interview", "stories"):
        g.add_edge(name, "remember")
    g.add_edge("remember", "supervisor")
    g.add_edge("supervisor", END)
    return g


# LangGraph Studio (langgraph.json) loads this one; Studio brings its own checkpointer.
graph = build_graph().compile()


_POOLS: dict = {}


def _shared_pool(url: str):
    """One small connection pool per database, shared by the checkpointer and the Store.
    Supabase's Session pooler allows only about 15 connections in total (free plan). Two default pools
    held 8 per server, so two Cloud Run servers (or an old and a new one during a deploy) ran out
    (EMAXCONNSESSION). DB_POOL_MAX sets the size; min_size=1 lets an idle server hold just one."""
    if url not in _POOLS:
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        _POOLS[url] = ConnectionPool(
            url, open=True, min_size=1, max_size=int(os.getenv("DB_POOL_MAX", "3")), max_idle=60,
            kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        )
    return _POOLS[url]


def postgres_checkpointer(url: str):
    """A checkpointer that keeps every thread in Postgres, so a profile survives restarts.
    setup() creates LangGraph's checkpoint tables the first time; it is safe to call again."""
    from langgraph.checkpoint.postgres import PostgresSaver

    saver = PostgresSaver(_shared_pool(url))
    saver.setup()
    return saver


def postgres_store(url: str):
    """Session 12: the Store in the same Postgres. setup() creates its tables once; safe to call again."""
    from langgraph.store.postgres import PostgresStore

    store = PostgresStore(_shared_pool(url))
    store.setup()
    return store


def compile_with_memory(checkpointer=None, store=None):
    """The app's LangGraph graph: a checkpointer for each thread, and a Store for what outlives threads."""
    return build_graph().compile(checkpointer=checkpointer or InMemorySaver(), store=store if store is not None else InMemoryStore())
