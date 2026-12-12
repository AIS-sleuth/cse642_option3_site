"""STAR stories and resume lines for one saved job: brainstorming drafts aimed at what the job needs most.

    pick_needs --Send x3--> write_story (in parallel) -> collect_stories

- pick_needs: the job's 3 greatest needs. With a model it reads the whole job description and ranks
  them; Offline demo takes the first 3 skills the posting lists.
- write_story: for ONE need, one STAR story (Situation, Task, Action, Result) and one resume line.
  These are prompts to recall real experience, not finished claims: they may go beyond the profile
  (people forget things), and every specific the model cannot know stays a [fill-in].
- Each draft notes the skills it mentions that are not in the profile yet ("add it if true"); unlike
  the resume optimizer, nothing is blocked, because nothing is saved as a resume.
Works with an OpenRouter or an Anthropic key: every call goes through complete_json.
"""
from datetime import datetime, timezone

from langgraph.runtime import Runtime
from langgraph.types import Send
from typing_extensions import TypedDict

from .llm import OFFLINE, CoachContext, complete_json
from .resume import mentions, profile_text
from .state import CareerState

NEEDS = 3
MAX_JD = 8000       # characters of the job description sent to the model
MAX_RESUME = 6000   # characters of the person's resume sent to the model

NEEDS_SYSTEM = (
    "You read a job description and pick the needs that matter most to the hiring manager: the problems "
    "this hire must solve or the outcomes they must deliver, not a list of buzzwords. Reply with ONE JSON "
    'object: {"needs": [{"need": "a short phrase", "why": "one sentence from or about the posting that '
    'shows it matters", "skills": ["skills or tools this need calls for"]}]} with exactly 3 needs, the most '
    "important first."
)

STORY_SYSTEM = (
    "You help a job seeker brainstorm. For ONE need of a job, write one STAR interview story and one resume "
    "line that would answer that need strongly. The person may have relevant experience they forgot to "
    "mention, so you may go beyond their profile, but write it as a draft for them to adapt: use their "
    "background (roles, industries, skills) to make it plausible, and put every specific you cannot know "
    "in square brackets, such as [project name], [team size], [tool], [result: % or $], [date]. Never state "
    "an invented number, employer or date as fact. First person, plain words. The resume line: one sentence "
    "under 30 words, starts with a strong past-tense verb, ends with a measurable [result] unless the resume "
    "already gives the number. Reply with ONE JSON object: "
    '{"situation": "...", "task": "...", "action": "...", "result": "...", "resume_line": "...", '
    '"recall": "one question that helps them remember a real example", '
    '"where": "which of their past roles this might come from, or an empty string"}.'
)


class StoryTask(TypedDict):
    """What ONE parallel write_story branch sees. A Send carries its own input, not the whole State."""

    job: dict
    need: dict
    rank: int
    profile: dict
    resume: str


# ---------- nodes ----------

def pick_needs(state: CareerState, runtime: Runtime[CoachContext]) -> dict:
    job = state["stories_job"]
    ctx = runtime.context
    needs: list[dict] = []
    if ctx.model != OFFLINE:
        text = (job.get("text") or "")[:MAX_JD]
        data = complete_json(NEEDS_SYSTEM, f"JOB: {job.get('title', '')} at {job.get('company', '')}\n\n{text}", ctx)
        for n in data.get("needs", []) if isinstance(data, dict) else []:
            if isinstance(n, dict) and str(n.get("need", "")).strip():
                needs.append({
                    "need": str(n["need"]).strip(),
                    "why": str(n.get("why", "")).strip(),
                    "skills": [str(s) for s in n.get("skills", []) if str(s).strip()][:6],
                })
    if not needs:  # Offline demo, or the model gave nothing usable: the posting's own top skills
        needs = [{"need": s, "why": f"The posting lists {s} among its skills.", "skills": [s]} for s in job.get("skills", [])]
    return {"story_needs": needs[:NEEDS]}


def fan_out_stories(state: CareerState) -> list[Send] | str:
    """The map step: one Send per need, all written in the same superstep."""
    needs = state.get("story_needs") or []
    if not needs:
        return "collect_stories"
    chosen = (state.get("chosen_resume") or {}).get("text", "").strip()  # a saved resume picked for this job
    resume = chosen or (state.get("resume_text") or "").strip() or profile_text(state.get("profile") or {})
    return [
        Send("write_story", {"job": state["stories_job"], "need": need, "rank": i, "profile": state.get("profile") or {}, "resume": resume})
        for i, need in enumerate(needs, start=1)
    ]


def _offline_story(task: StoryTask) -> dict:
    """A fixed template, so the demo and the tests need no model."""
    need = task["need"]["need"]
    role = (task["profile"] or {}).get("current_role") or "[role]"
    return {
        "situation": f"As {role} at [company], [team or customer] needed [problem that called for {need}].",
        "task": f"I was responsible for [goal] using {need}, by [deadline].",
        "action": f"I [first step], then [second step] with {need}, and [how you worked with others].",
        "result": "[result: % or $ or time saved], and [what changed afterwards].",
        "resume_line": f"Delivered [project] using {need}, [result: % or $] for [team or customer].",
        "recall": f"When did you last use {need} to fix something that mattered to your team?",
        "where": role if role != "[role]" else "",
    }


def write_story(task: StoryTask, runtime: Runtime[CoachContext]) -> dict:
    ctx = runtime.context
    job, need = task["job"], task["need"]
    if ctx.model == OFFLINE:
        draft = _offline_story(task)
    else:
        prompt = (
            f"JOB: {job.get('title', '')} at {job.get('company', '')}\n"
            f"NEED #{task['rank']}: {need['need']}\nWHY IT MATTERS: {need.get('why', '')}\n"
            f"SKILLS IT CALLS FOR: {', '.join(need.get('skills', []))}\n\n"
            f"THE PERSON'S PROFILE:\n{profile_text(task['profile'])}\n\n"
            f"THEIR RESUME:\n{task['resume'][:MAX_RESUME]}"
        )
        data = complete_json(STORY_SYSTEM, prompt, ctx, temperature=0.8)  # "Write new drafts" gives new ideas
        data = data if isinstance(data, dict) else {}
        draft = {k: str(data.get(k, "")).strip() for k in ("situation", "task", "action", "result", "resume_line", "recall", "where")}
    draft.update(rank=task["rank"], need=need["need"], why=need.get("why", ""), new_skills=new_skills(draft, task))
    return {"story_drafts": {str(task["rank"]): draft}}


def new_skills(draft: dict, task: StoryTask) -> list[str]:
    """Skills the draft uses that the profile and resume do not show yet: 'add it if it is true'."""
    have = {s["name"].lower() for s in (task["profile"] or {}).get("skills", [])}
    text = " ".join(str(draft.get(k, "")) for k in ("situation", "task", "action", "result", "resume_line"))
    wanted = list(dict.fromkeys([*task["need"].get("skills", []), *task["job"].get("skills", [])]))
    return [s for s in wanted if mentions(text, s) and s.lower() not in have and not mentions(task["resume"], s)]


def collect_stories(state: CareerState) -> dict:
    """The reduce step: the 3 drafts in need order, kept per job so each job's set survives."""
    job = state["stories_job"]
    needs = state.get("story_needs") or []
    # story_drafts merges by rank across runs, so read only this run's ranks (a shorter run leaves old ones)
    drafts = [state["story_drafts"][str(i)] for i in range(1, len(needs) + 1) if str(i) in (state.get("story_drafts") or {})]
    story_set = {
        "job": {k: job.get(k) for k in ("job_id", "title", "company", "url")},
        "needs": needs,
        "stories": drafts,
        "resume": (state.get("chosen_resume") or {}).get("name", ""),  # which saved resume it started from
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    return {"story_sets": {job["job_id"]: story_set}}
