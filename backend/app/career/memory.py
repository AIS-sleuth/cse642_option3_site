"""Session 12: memory that lasts across threads, and the supervisor's next best step.

Two kinds of memory:
- The CHECKPOINTER (Session 10) remembers one thread: where a run stopped, its State.
- The STORE remembers you across threads: your profile, approved resumes and interview scorecards.
  Start over, import on a new computer, or open a new thread next week: recall() brings them back.

The Store is a key-value store with namespaces. This app is single-user on your own computer, so
every item lives under the namespace ("user", "local"). Going multi-user means one namespace per
signed-in person, for example ("user", <their id>), and sign-in in front of the API.
"""
from langgraph.runtime import Runtime

from . import jobs as job_store
from .llm import CoachContext
from .state import CareerState

NAMESPACE = ("user", "local")  # the one shared owner "me" (no sign-in): kept so existing data stays where it is


def namespace(owner: str | None) -> tuple[str, ...]:
    """Where one person's memories live in the Store: ("user", <uid>) when signed in, the old shared spot otherwise."""
    return NAMESPACE if not owner or owner == "me" else ("user", owner)


def _store(runtime: Runtime):
    return getattr(runtime, "store", None)


def recall(state: CareerState, runtime: Runtime[CoachContext]) -> dict:
    """At the start of every run: if this thread knows nothing yet, load what the Store remembers."""
    store = _store(runtime)
    if store is None or state.get("profile"):
        return {}
    ns = namespace(getattr(runtime.context, "owner", None))
    update: dict = {}
    profile = store.get(ns, "profile")
    if profile:
        update["profile"] = profile.value
    source = store.get(ns, "profile_source")
    if source:
        update["profile_resume_id"] = source.value.get("resume_id", "")
    resumes = {i.value["job_id"]: i.value for i in store.search(ns, limit=500) if i.key.startswith("resume:")}
    cards = {i.value["job_id"]: i.value for i in store.search(ns, limit=500) if i.key.startswith("interview:")}
    if resumes:
        update["approved_resumes"] = resumes
    if cards:
        update["scorecards"] = cards
    story_sets = {i.key.split(":", 1)[1]: i.value for i in store.search(ns, limit=500) if i.key.startswith("stories:")}
    if story_sets:
        update["story_sets"] = story_sets
    return update


def remember(state: CareerState, runtime: Runtime[CoachContext]) -> dict:
    """At the end of every run: write what should outlive this thread. Changes no State."""
    store = _store(runtime)
    if store is None:
        return {}
    ns = namespace(getattr(runtime.context, "owner", None))
    if state.get("profile"):
        store.put(ns, "profile", state["profile"])
        if "profile_resume_id" in state:
            store.put(ns, "profile_source", {"resume_id": state["profile_resume_id"]})
    for job_id, resume in (state.get("approved_resumes") or {}).items():
        store.put(ns, f"resume:{job_id}", resume)
    for job_id, card in (state.get("scorecards") or {}).items():
        store.put(ns, f"interview:{job_id}", card)
    for job_id, story_set in (state.get("story_sets") or {}).items():
        store.put(ns, f"stories:{job_id}", story_set)
    return {}


def supervisor(state: CareerState, runtime: Runtime[CoachContext]) -> dict:
    """Reads State and proposes the next best step as a banner. The left panel still routes:
    this node suggests, it never forces."""
    profile = state.get("profile") or {}
    roles = state.get("target_roles") or []
    resumes = state.get("approved_resumes") or {}
    cards = state.get("scorecards") or {}

    def step(text: str, section: str) -> dict:
        return {"next_step": {"text": text, "section": section}}

    if not profile.get("skills") and not profile.get("target_role"):
        return step("Start with your profile: paste your resume or answer six questions.", "profile")
    if not job_store.store().list(runtime.context.owner):
        return step("Paste a job description you found, so we can match you to real roles.", "jobs")
    if not roles:
        return step("Match your profile against the jobs you saved.", "jobs")
    top = roles[0]
    if top["job_id"] not in resumes:
        return step(f"Tailor your resume for {top['title']}, your best match.", "resume")
    if top["job_id"] not in cards:
        return step(f"Practise a five-question interview for {top['title']}.", "interview")
    practise = cards[top["job_id"]].get("practise") or []
    if practise:
        return step(f"Almost ready for {top['title']}. Before you apply, practise: {practise[0]}.", "interview")
    return step(f"You are ready: apply for {top['title']}, with your approved resume.", "resume")
