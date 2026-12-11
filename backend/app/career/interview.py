"""Session 12: a five-question mock interview for one saved job, with a scorecard.

    start_interview -> pick_question -> ask_question (interrupt: your answer) -> grade_answer --5 done--> scorecard
                            ^                                                      |
                            +---------------------- not yet ---------------------+

- pick_question and ask_question are separate on purpose. ask_question pauses with interrupt(), and a
  node runs again from its first line when it resumes. If the question were generated in the same
  node, a model would write a DIFFERENT question on resume. Generate in one node, pause in the next.
- Difficulty adapts: a strong answer (4 or 5) raises the level, a weak one (1 or 2) lowers it.
- Offline: five fixed questions built from the JD and your gaps, and a grader made of plain rules
  (length, a skill named, a number given). Tests check the loop, not the advice.
"""
import re

from langgraph.runtime import Runtime
from langgraph.types import interrupt

from .llm import OFFLINE, CoachContext, complete_json
from .state import CareerState

QUESTION_COUNT = 5
LEVELS = {1: "warm-up", 2: "standard", 3: "stretch"}

OFFLINE_QUESTIONS = [
    "Tell me about yourself, and why you want to be a {title}.",
    "Describe a project where you used {skill}. What was your part, and what was the result?",
    "This role asks for {gap}. How would you get up to speed in your first month?",
    "Tell me about a time something went wrong at work. What did you do next?",
    "Why {company}, and what would you aim to deliver in your first 90 days?",
]

QUESTION_SYSTEM = (
    "You are a fair interviewer. Write ONE interview question for the job below at the given level "
    "(warm-up, standard or stretch). Prefer the skills the candidate is missing at higher levels. "
    'Reply with ONE JSON object: {"question": text, "skill": the skill it tests}.'
)

GRADE_SYSTEM = (
    "You grade one interview answer from 1 (weak) to 5 (strong) for clarity, evidence and relevance. "
    'Reply with ONE JSON object: {"score": integer 1-5, "strength": short phrase, "practise": short phrase}.'
)


def start_interview(state: CareerState) -> dict:
    """Reset the interview keys for this job. interview_turns has one writer at a time: replace, no reducer."""
    return {"interview_turns": [], "interview_level": 2, "interview_question": {}}


def pick_question(state: CareerState, runtime: Runtime[CoachContext]) -> dict:
    """Choose the next question BEFORE the pause, so resuming never changes it."""
    job = state["interview_job"]
    number = len(state.get("interview_turns", [])) + 1
    level = state.get("interview_level", 2)
    have = {s["name"] for s in (state.get("profile") or {}).get("skills", [])}
    matched = [s for s in job["skills"] if s in have]
    gaps = [s for s in job["skills"] if s not in have]
    if runtime.context.model == OFFLINE:
        text = OFFLINE_QUESTIONS[number - 1].format(
            title=job["title"], company=job.get("company") or "this company",
            skill=(matched or job["skills"] or ["your strongest skill"])[0],
            gap=(gaps or job["skills"] or ["a new tool"])[0],
        )
        skill = (matched or gaps or [""])[0]
    else:
        brief = (f"JOB: {job['title']} at {job.get('company', '')}. Skills: {', '.join(job['skills'])}.\n"
                 f"Candidate has: {', '.join(matched) or 'none listed'}. Missing: {', '.join(gaps) or 'none'}.\n"
                 f"Level: {LEVELS[level]}. Question {number} of {QUESTION_COUNT}. Earlier questions: "
                 f"{[t['question'] for t in state.get('interview_turns', [])]}")
        data = complete_json(QUESTION_SYSTEM, brief, runtime.context)
        text, skill = str(data.get("question", "")), str(data.get("skill", ""))
    return {"interview_question": {"number": number, "level": level, "text": text, "skill": skill}}


def ask_question(state: CareerState) -> dict:
    """The pause. Nothing above interrupt() may change anything: this line runs again on resume."""
    answer = interrupt({"question": state["interview_question"], "of": QUESTION_COUNT, "job": state["interview_job"]})
    turn = {**state["interview_question"], "question": state["interview_question"]["text"], "answer": str(answer or "")}
    return {"interview_turns": state.get("interview_turns", []) + [turn]}


def offline_grade(answer: str, job_skills: list[str]) -> dict:
    """Plain rules a student can read: long enough, names a skill from the job, gives a number."""
    words = len(answer.split())
    named = [s for s in job_skills if re.search(rf"(?<![a-z]){re.escape(s)}(?![a-z])", answer.lower())]
    has_number = bool(re.search(r"\d", answer))
    score = 1 + (words >= 25) + (words >= 60) + bool(named) + has_number
    strength = "a concrete result with a number" if has_number else ("named the job's skills" if named else "a clear start")
    practise = ("add a result you can measure" if not has_number
                else "name the skill the job asks for" if not named else "keep it under two minutes")
    return {"score": min(score, 5), "strength": strength, "practise": practise}


def grade_answer(state: CareerState, runtime: Runtime[CoachContext]) -> dict:
    """Score the last answer and move the difficulty: up after 4 or 5, down after 1 or 2."""
    turns = list(state["interview_turns"])
    last = turns[-1]
    if runtime.context.model == OFFLINE:
        grade = offline_grade(last["answer"], state["interview_job"]["skills"])
    else:
        data = complete_json(GRADE_SYSTEM, f"QUESTION: {last['question']}\nANSWER: {last['answer']}", runtime.context)
        grade = {"score": max(1, min(5, int(data.get("score") or 1))),
                 "strength": str(data.get("strength", "")), "practise": str(data.get("practise", ""))}
    turns[-1] = {**last, **grade}
    level = state.get("interview_level", 2)
    level = min(3, level + 1) if grade["score"] >= 4 else max(1, level - 1) if grade["score"] <= 2 else level
    return {"interview_turns": turns, "interview_level": level}


def route_after_grade(state: CareerState) -> str:
    return "scorecard" if len(state["interview_turns"]) >= QUESTION_COUNT else "pick_question"


def scorecard(state: CareerState) -> dict:
    """The result: a score per question, what went well, what to practise. Kept per job."""
    job = state["interview_job"]
    turns = state["interview_turns"]
    card = {
        "job_id": job["job_id"],
        "title": job["title"],
        "company": job.get("company", ""),
        "average": round(sum(t["score"] for t in turns) / len(turns), 1),
        "questions": [{"number": t["number"], "question": t["question"], "level": t["level"], "score": t["score"]} for t in turns],
        "strengths": list(dict.fromkeys(t["strength"] for t in turns if t["score"] >= 4 and t["strength"])),
        "practise": list(dict.fromkeys(t["practise"] for t in turns if t["score"] <= 3 and t["practise"])),
    }
    return {"interview_scorecard": card, "scorecards": {job["job_id"]: card}}
