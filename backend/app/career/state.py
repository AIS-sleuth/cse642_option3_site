"""The master State contract for the Career Companion LangGraph graph (Sessions 9 to 12).

This file is the spec you hand your coding agent. Every session adds nodes that read and
write these keys; no session renames one. Two rules hold for every key:

1. Everything in State is saved by the checkpointer, so it must be JSON-serializable data.
   Never put a client, a function, or an API key in State. Secrets travel in the runtime
   context (graph.invoke(..., context=CoachContext(...))), which is never checkpointed.
   Not in config["configurable"] either: LangGraph copies that into checkpoint metadata.
2. A key that more than one node appends to needs a reducer (Annotated[..., operator.add]).
   Without one, the last writer silently wins.
"""
import operator
from typing import Annotated, Literal

from pydantic import BaseModel, Field
from typing_extensions import NotRequired, TypedDict


# ---------- Pydantic models: the validated data the LangGraph graph produces ----------

class Skill(BaseModel):
    name: str
    level: Literal["beginner", "intermediate", "advanced"] = "intermediate"


class UserProfile(BaseModel):
    """The output of Session 9. Both intake paths must produce an identical one."""

    name: str
    current_role: str = ""
    years_experience: int = Field(default=0, ge=0, le=60)
    skills: list[Skill] = Field(default_factory=list)
    interests: list[str] = Field(default_factory=list)
    target_role: str = ""

    def normalized(self) -> "UserProfile":
        """Sort and dedupe lists so two paths can be compared field by field."""
        seen: dict[str, Skill] = {}
        for s in self.skills:
            seen.setdefault(s.name.strip().lower(), Skill(name=s.name.strip().lower(), level=s.level))
        return self.model_copy(
            update={
                "skills": sorted(seen.values(), key=lambda s: s.name),
                "interests": sorted({i.strip().lower() for i in self.interests if i.strip()}),
            }
        )


class TargetRole(BaseModel):  # Session 10
    title: str
    match_score: float = Field(ge=0, le=1)
    missing_skills: list[str] = Field(default_factory=list)
    job_id: str = ""
    company: str = ""
    matched_skills: list[str] = Field(default_factory=list)
    similarity: float = Field(default=0, ge=0, le=1)  # how close the posting is to the profile (retrieval)
    url: str = ""  # the posting's web link, when one was pasted with it


class TrainingStep(BaseModel):  # Session 10 stretch
    skill: str
    why: str
    first_step: str


def merge_dicts(old: dict | None, new: dict | None) -> dict:
    """Reducer for dicts keyed by id: a new entry adds or replaces one key, never wipes the rest."""
    return {**(old or {}), **(new or {})}


# ---------- The LangGraph graph State ----------

class CareerState(TypedDict):
    # Session 9: intake
    resume_text: NotRequired[str]                              # set => resume path
    intake_answers: Annotated[list[str], operator.add]         # conversation path, appended one per turn
    pending_question: NotRequired[str]                         # what the UI shows next
    intake_path: NotRequired[Literal["resume", "conversation"]]
    profile: NotRequired[dict]                                 # UserProfile.model_dump(), validated
    errors: Annotated[list[str], operator.add]                 # any node may append

    # Session 10: job match and skill gap
    role_candidates: NotRequired[list[dict]]                   # retrieve_roles: postings closest to the profile
    gap_results: Annotated[list[dict], operator.add]           # score_gap runs in PARALLEL (Send): must append
    target_roles: NotRequired[list[dict]]                      # rank_roles: TargetRole.model_dump(), best first
    training_plan: NotRequired[list[dict]]                     # stretch: TrainingStep.model_dump()
    # Session 11: what this run is for. The API sets it on every call ("intake" or "resume").
    request: NotRequired[Literal["intake", "match", "resume", "interview", "stories"]]
    # Session 11: resume optimizer (one JD at a time on this thread)
    resume_job: NotRequired[dict]                              # the saved JD being tailored to
    resume_original: NotRequired[str]                          # the resume before tailoring
    resume_draft: NotRequired[str]
    ats_score: NotRequired[float]                              # keyword coverage, 0 to 100
    revision_count: NotRequired[int]                           # rounds so far; the loop stops at 3
    resume_missing: NotRequired[list[str]]                     # JD skills the draft does not mention
    fact_flags: NotRequired[list[str]]                         # claims nothing backs; they block approval
    resume_rounds: NotRequired[list[dict]]                     # one row per round; ONE writer, so no reducer
    resume_status: NotRequired[Literal["drafting", "approved", "rejected"]]
    resume_notice: NotRequired[str]                            # shown at the pause, e.g. why approval was blocked
    approved_resumes: Annotated[dict, merge_dicts]             # job_id -> approved resume; only save_resume writes
    # Session 12: interview (one job at a time on this thread) and the supervisor
    interview_job: NotRequired[dict]                           # the saved JD the interview is for
    interview_question: NotRequired[dict]                      # picked BEFORE the pause, so resume keeps it
    interview_turns: NotRequired[list[dict]]                   # question, answer, score; one writer, replaced
    interview_level: NotRequired[int]                          # 1 warm-up, 2 standard, 3 stretch
    interview_scorecard: NotRequired[dict]                     # the latest scorecard
    scorecards: Annotated[dict, merge_dicts]                   # job_id -> scorecard, kept for every job
    next_step: NotRequired[dict]                               # the supervisor's banner: text and section
    # Multiple resumes: the saved resume the person picked for this run (name and text), or {} for the profile's own
    chosen_resume: NotRequired[dict]
    # Select Profile: the saved resume the profile was built from (resumes.resume_id_for), "" if from the questions
    profile_resume_id: NotRequired[str]
    # STAR stories and resume lines: brainstorming drafts for one saved job's 3 greatest needs
    stories_job: NotRequired[dict]                             # the saved JD, with its text
    story_needs: NotRequired[list[dict]]                       # pick_needs: need, why, skills; most important first
    story_drafts: Annotated[dict, merge_dicts]                 # write_story runs in PARALLEL (Send): rank -> draft
    story_sets: Annotated[dict, merge_dicts]                   # job_id -> {job, needs, stories, created}
