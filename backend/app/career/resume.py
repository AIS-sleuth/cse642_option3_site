"""Session 11: tailor your resume to one saved job description, in a bounded loop, then wait for you.

    start_resume -> write_resume -> score_resume --coverage >= 85% or round 3--> review_resume (interrupt)
                        ^                |                                         | approve: save_resume -> END
                        +-- otherwise ---+                                         | edit:    check facts, ask again
                                                                                   | reject:  END

- The loop's exit is deterministic: the share of the JD's skills that appear in the draft
  (keyword coverage). Three rounds is the hard stop, whatever the score.
- A fact check flags skills the draft claims but your profile and original resume do not back.
  Flags BLOCK approval: edit them out (or add the skill to your profile honestly) first.
- interrupt() pauses the run inside review_resume. The Postgres checkpointer keeps the pause, so
  you can close the tab and approve tomorrow. Nothing is saved before you approve.
"""
import re
from datetime import datetime, timezone

from langgraph.graph import END
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

from .llm import OFFLINE, CoachContext, complete_json
from .state import CareerState

TARGET_COVERAGE = 85  # percent of the JD's skills that must appear in the draft
MAX_ROUNDS = 3        # the hard stop: the loop never runs a fourth time


def profile_text(profile: dict) -> str:
    """A plain resume built from the profile, for people who answered questions instead of pasting one."""
    skills = ", ".join(s["name"] for s in profile.get("skills", []))
    lines = [
        profile.get("name", ""),
        f"{profile.get('current_role', '')}, {profile.get('years_experience', 0)} years of experience".strip(", "),
        f"Skills: {skills}" if skills else "",
        f"Interests: {', '.join(profile.get('interests', []))}" if profile.get("interests") else "",
    ]
    return "\n".join(line for line in lines if line)


def mentions(text: str, skill: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(skill.lower())}(?![a-z0-9])", text.lower()) is not None


def coverage(draft: str, job_skills: list[str]) -> tuple[int, list[str]]:
    """(percent of the JD's skills the draft mentions, the ones it does not). Plain code: cheap and testable."""
    if not job_skills:
        return 100, []
    missing = [s for s in job_skills if not mentions(draft, s)]
    return round(100 * (len(job_skills) - len(missing)) / len(job_skills)), missing


def backed_skills(state: CareerState) -> set[str]:
    have = {s["name"].lower() for s in (state.get("profile") or {}).get("skills", [])}
    original = state.get("resume_original", "")
    return have | {s for s in state["resume_job"]["skills"] if mentions(original, s)}


def unbacked(draft: str, state: CareerState) -> list[str]:
    """Skills the JD asks for that the draft claims but nothing you gave us backs. Deterministic."""
    backed = backed_skills(state)
    return [s for s in state["resume_job"]["skills"] if mentions(draft, s) and s not in backed]


FACT_SYSTEM = (
    "You check a tailored resume against the facts a person gave. Reply with ONE JSON object: "
    '{"unsupported": [short phrases]} listing every job, title, employer, date, number or skill in the '
    "resume that the facts do not support. Empty list if everything is supported."
)

WRITER_SYSTEM = (
    "You tailor a resume to a job description. Use ONLY facts from the person's profile and original "
    "resume: never invent jobs, employers, dates, numbers or skills. Reorder and reword to put the "
    "job's skills first where the person truly has them. Reply with ONE JSON object: {\"resume\": text}."
)


def fact_check(draft: str, state: CareerState, ctx: CoachContext) -> list[str]:
    flags = [f"{s} (not in your profile or original resume)" for s in unbacked(draft, state)]
    if ctx.model != OFFLINE:  # a model also catches invented employers, dates and numbers
        facts = f"PROFILE:\n{profile_text(state.get('profile') or {})}\n\nORIGINAL RESUME:\n{state.get('resume_original', '')}"
        data = complete_json(FACT_SYSTEM, f"{facts}\n\nTAILORED RESUME:\n{draft}", ctx)
        flags += [str(p) for p in data.get("unsupported", []) if str(p).strip()]
    return list(dict.fromkeys(flags))  # keep order, drop repeats


# ---------- nodes ----------

def start_resume(state: CareerState) -> dict:
    """Reset the resume keys for this JD. resume_rounds has ONE writer at a time, so no reducer: we replace it."""
    chosen = (state.get("chosen_resume") or {}).get("text", "").strip()  # a saved resume picked for this job
    original = chosen or state.get("resume_text", "").strip() or profile_text(state.get("profile") or {})
    return {
        "resume_original": original,
        "resume_draft": original,
        "revision_count": 0,
        "resume_rounds": [],
        "fact_flags": [],
        "resume_notice": "",
        "resume_status": "drafting",
    }


def write_resume(state: CareerState, runtime: Runtime[CoachContext]) -> dict:
    """The optimizer. Offline: append the JD keywords that are still missing (fixed, testable).
    With a model: rewrite using only your facts. Either way, the critic decides what happens next."""
    ctx = runtime.context
    draft = state["resume_draft"]
    _, missing = coverage(draft, state["resume_job"]["skills"])
    if ctx.model == OFFLINE:
        if missing:
            draft = f"{draft.rstrip()}\nKey skills for this role: {', '.join(missing)}"
    else:
        job = state["resume_job"]
        brief = (
            f"JOB: {job['title']} at {job.get('company', '')}. Skills asked for: {', '.join(job['skills'])}.\n"
            f"Still missing from the draft: {', '.join(missing) or 'none'}.\n\n"
            f"PROFILE:\n{profile_text(state.get('profile') or {})}\n\nCURRENT DRAFT:\n{draft}"
        )
        draft = str(complete_json(WRITER_SYSTEM, brief, ctx).get("resume") or draft)
    return {"resume_draft": draft, "revision_count": state.get("revision_count", 0) + 1}


def score_resume(state: CareerState, runtime: Runtime[CoachContext]) -> dict:
    """The evaluator: keyword coverage (deterministic) and the fact check."""
    score, missing = coverage(state["resume_draft"], state["resume_job"]["skills"])
    flags = fact_check(state["resume_draft"], state, runtime.context)
    row = {"round": state["revision_count"], "coverage": score, "missing": missing, "flags": len(flags)}
    return {
        "ats_score": score,
        "resume_missing": missing,
        "fact_flags": flags,
        "resume_rounds": state.get("resume_rounds", []) + [row],
    }


def route_after_score(state: CareerState) -> str:
    """The loop's exit. Coverage good enough, or out of rounds: stop and ask the person."""
    if state["ats_score"] >= TARGET_COVERAGE or state["revision_count"] >= MAX_ROUNDS:
        return "review_resume"
    return "write_resume"


def review_resume(state: CareerState, runtime: Runtime[CoachContext]) -> Command:
    """Human in the loop. interrupt() pauses here; Command(resume=...) brings the person's decision back.
    Everything above the interrupt runs again on resume, so keep it free of side effects."""
    decision = interrupt(
        {
            "draft": state["resume_draft"],
            "original": state["resume_original"],
            "coverage": state["ats_score"],
            "missing": state.get("resume_missing", []),
            "fact_flags": state.get("fact_flags", []),
            "rounds": state.get("resume_rounds", []),
            "round": state.get("revision_count", 0),
            "notice": state.get("resume_notice", ""),
            "job": state["resume_job"],
        }
    )
    action = (decision or {}).get("action")
    if action == "reject":
        return Command(goto=END, update={"resume_status": "rejected"})
    draft = state["resume_draft"]
    flags = state.get("fact_flags", [])
    if action == "edit":
        draft = str(decision.get("text") or draft)
        score, missing = coverage(draft, state["resume_job"]["skills"])
        flags = fact_check(draft, state, runtime.context)
        update = {"resume_draft": draft, "ats_score": score, "resume_missing": missing, "fact_flags": flags,
                  "resume_notice": "Edit checked." if not flags else "Edit checked: some claims are still not backed."}
        if flags or not decision.get("approve"):
            return Command(goto="review_resume", update=update)  # ask again, with the edit kept
        return Command(goto="save_resume", update=update)
    if action == "approve":
        if flags:
            return Command(goto="review_resume", update={"resume_notice": "Approval blocked: edit out the flagged claims first."})
        return Command(goto="save_resume")
    return Command(goto="review_resume")  # anything else: keep waiting


def save_resume(state: CareerState) -> dict:
    """Runs only after approval. approved_resumes merges by JD, so tailoring for another JD keeps this one."""
    job = state["resume_job"]
    approved = {
        "job_id": job["job_id"],
        "title": job["title"],
        "company": job.get("company", ""),
        "text": state["resume_draft"],
        "coverage": state["ats_score"],
        "rounds": state["revision_count"],
        "approved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    return {"approved_resumes": {job["job_id"]: approved}, "resume_status": "approved"}
