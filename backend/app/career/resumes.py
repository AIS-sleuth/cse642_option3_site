"""Your resumes: several versions, stored in Postgres (cse642.resumes), each matched against your jobs.

- Upload PDF, Word (.docx), .txt or .md files, or paste text. The text is read here; the file itself
  is not kept.
- Each resume gets a name you choose and the skills read from it (a model when you picked one;
  offline, a "Skills:" line or the known skill names).
- best_resumes() tells, for each role, which resume covers the most of that job's skills. Plain
  code: cheap, testable, the same answer every time.
Stored like the saved jobs: Postgres when DATABASE_URL is set (local Docker or Supabase), memory otherwise.
"""
from __future__ import annotations  # store classes have a method named list

import base64
import hashlib
import io
import os
import re
from pathlib import Path

from .jobs import SKILL_WORDS, labeled, split_list
from .llm import OFFLINE, CoachContext, complete_json
from .resume import mentions

SQL = Path(__file__).resolve().parent / "resumes.sql"
MAX_FILE_BYTES = 5_000_000
MAX_CHARS = 50_000
KINDS = (".pdf", ".docx", ".txt", ".md")

SKILLS_SYSTEM = (
    "You read a resume. Reply with ONE JSON object: {\"skills\": [short lowercase skill, tool or method "
    "names the person shows, at most 25], \"headline\": \"the role this resume presents, in a few words\"}. "
    "Use only facts in the text."
)


# ---------- reading files ----------

def file_text(filename: str, data: bytes) -> str:
    """The text of an uploaded resume. Raises ValueError with a message the person can act on."""
    name = (filename or "").lower()
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f"{filename} is larger than 5 MB. Save a smaller copy or paste the text.")
    if name.endswith(".pdf"):
        from pypdf import PdfReader

        try:
            reader = PdfReader(io.BytesIO(data))
            text = "\n".join((page.extract_text() or "") for page in reader.pages)
        except Exception:
            raise ValueError(f"{filename} could not be read as a PDF. Try saving it again, or paste the text.") from None
        if len(text.strip()) < 40:
            raise ValueError(f"{filename} has no readable text (it may be a scanned image). Paste the text instead.")
    elif name.endswith(".docx"):
        from docx import Document

        try:
            doc = Document(io.BytesIO(data))
        except Exception:
            raise ValueError(f"{filename} could not be read as a Word file. Save it as .docx again, or paste the text.") from None
        parts = [p.text for p in doc.paragraphs]
        for table in doc.tables:  # many resume templates put content in tables
            for row in table.rows:
                parts.append("  ".join(cell.text for cell in row.cells))
        text = "\n".join(parts)
    elif name.endswith((".txt", ".md")):
        text = data.decode("utf-8", errors="replace")
    elif name.endswith(".doc"):
        raise ValueError(f"{filename} is an old Word file (.doc). Save it as .docx or PDF, or paste the text.")
    else:
        raise ValueError(f"{filename}: upload a PDF, Word (.docx), .txt or .md file.")
    text = re.sub(r"[ \t]+\n", "\n", text).strip()
    return text[:MAX_CHARS]


def decode_upload(data_b64: str) -> bytes:
    try:
        return base64.b64decode(data_b64, validate=True)
    except Exception:
        raise ValueError("The uploaded file was damaged on the way. Try again.") from None


# ---------- skills ----------

def read_skills(text: str, ctx: CoachContext) -> tuple[list[str], str]:
    """(skills, headline). Labeled 'Skills:' lines win; then a model; offline, known skill names."""
    fields = labeled(text)
    if fields.get("skills"):
        return split_list(fields["skills"])[:25], fields.get("title", "")
    if ctx.model != OFFLINE:
        data = complete_json(SKILLS_SYSTEM, text[:20_000], ctx)
        data = data if isinstance(data, dict) else {}
        skills = [str(s).strip().lower() for s in data.get("skills", []) if str(s).strip()]
        return list(dict.fromkeys(skills))[:25], str(data.get("headline", "")).strip()[:80]
    low = f" {text.lower()} "
    return [s for s in SKILL_WORDS if re.search(rf"(?<![a-z]){re.escape(s)}(?![a-z])", low)], ""


def resume_id_for(text: str) -> str:
    return "cv-" + hashlib.sha256(" ".join(text.split()).encode()).hexdigest()[:12]


# ---------- the store: Postgres when there is a database, memory otherwise ----------

def _summary(row: dict) -> dict:
    """A resume without its text, for lists."""
    return {k: v for k, v in row.items() if k != "text"} | {"chars": len(row.get("text") or "")}


class MemoryStore:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict] = {}
        self.clock = 0

    def upsert(self, owner: str, resume: dict) -> dict:
        self.clock += 1
        old = self.rows.get((owner, resume["resume_id"]))
        row = {**resume, "created": old["created"] if old else self.clock, "updated": self.clock}
        self.rows[(owner, resume["resume_id"])] = row
        return row

    def list(self, owner: str) -> list[dict]:
        return sorted((r for (o, _), r in self.rows.items() if o == owner), key=lambda r: (r["created"], r["resume_id"]))

    def get(self, owner: str, resume_id: str) -> dict | None:
        return self.rows.get((owner, resume_id))

    def rename(self, owner: str, resume_id: str, name: str) -> bool:
        row = self.rows.get((owner, resume_id))
        if row:
            row["name"] = name
        return row is not None

    def delete(self, owner: str, resume_id: str) -> bool:
        return self.rows.pop((owner, resume_id), None) is not None


class PostgresStore:
    """Table cse642.resumes, created on first use (resumes.sql), so an existing database needs no reset."""

    COLS = "resume_id, name, filename, skills, content, created_at, updated_at"

    def __init__(self, url: str) -> None:
        self.url = url
        self.ready = False

    def _conn(self):
        import psycopg

        conn = psycopg.connect(self.url, connect_timeout=5)
        if not self.ready:
            conn.execute(SQL.read_text(encoding="utf-8"))
            conn.commit()
            self.ready = True
        return conn

    @staticmethod
    def _row(r) -> dict:
        resume_id, name, filename, skills, content, created, updated = r
        return {"resume_id": resume_id, "name": name, "filename": filename, "skills": list(skills or []),
                "text": content, "created": created.isoformat(timespec="seconds"), "updated": updated.isoformat(timespec="seconds")}

    def upsert(self, owner: str, resume: dict) -> dict:
        with self._conn() as conn:
            r = conn.execute(
                "insert into cse642.resumes (owner, resume_id, name, filename, skills, content) values (%s, %s, %s, %s, %s, %s) "
                "on conflict (owner, resume_id) do update set name = excluded.name, filename = excluded.filename, "
                f"skills = excluded.skills, content = excluded.content, updated_at = now() returning {self.COLS}",
                (owner, resume["resume_id"], resume["name"], resume["filename"], resume["skills"], resume["text"]),
            ).fetchone()
        return self._row(r)

    def list(self, owner: str) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(f"select {self.COLS} from cse642.resumes where owner = %s order by created_at, resume_id", (owner,)).fetchall()
        return [self._row(r) for r in rows]

    def get(self, owner: str, resume_id: str) -> dict | None:
        with self._conn() as conn:
            r = conn.execute(f"select {self.COLS} from cse642.resumes where owner = %s and resume_id = %s", (owner, resume_id)).fetchone()
        return self._row(r) if r else None

    def rename(self, owner: str, resume_id: str, name: str) -> bool:
        with self._conn() as conn:
            return conn.execute("update cse642.resumes set name = %s, updated_at = now() where owner = %s and resume_id = %s",
                                (name, owner, resume_id)).rowcount > 0

    def delete(self, owner: str, resume_id: str) -> bool:
        with self._conn() as conn:
            return conn.execute("delete from cse642.resumes where owner = %s and resume_id = %s", (owner, resume_id)).rowcount > 0


_STORE: MemoryStore | PostgresStore | None = None


def store() -> MemoryStore | PostgresStore:
    global _STORE
    if _STORE is None:
        url = os.getenv("DATABASE_URL")
        _STORE = PostgresStore(url) if url else MemoryStore()
    return _STORE


def use_store(new: MemoryStore | PostgresStore) -> None:
    """Tests swap in a fresh MemoryStore."""
    global _STORE
    _STORE = new


# ---------- save, list, match ----------

def save_resume(text: str, ctx: CoachContext, name: str = "", filename: str = "") -> dict:
    text = (text or "").strip()
    if len(text) < 100:
        raise ValueError(f"{filename or 'That resume'} looks too short. Paste or upload the whole resume.")
    skills, headline = read_skills(text, ctx)
    first = next((line.strip("# ").strip() for line in text.splitlines() if line.strip()), "")
    default = headline or Path(filename).stem or first[:60] or "My resume"
    resume = {"resume_id": resume_id_for(text), "name": (name or "").strip()[:80] or default,
              "filename": (filename or "")[:200], "skills": skills, "text": text[:MAX_CHARS]}
    return _summary(store().upsert(ctx.owner, resume))


def list_resumes(owner: str) -> list[dict]:
    return [_summary(r) for r in store().list(owner)]


_FILLER = {"and", "or", "of", "the", "with", "for", "in", "on", "to", "a", "an", "skills", "experience", "knowledge"}


def _shows(text: str, have: set[str], skill: str) -> bool:
    """A resume shows a skill when its skills list has it, its text says it, or (for a phrase such as
    "stakeholder management") its text has every main word of it, in any form ("managed stakeholders")."""
    low = skill.lower().strip()
    if low in have or mentions(text, low):
        return True
    words = [w for w in re.findall(r"[a-z0-9+#/.]+", low) if w not in _FILLER and len(w) > 2]
    if len(words) < 2:
        return False
    found = re.findall(r"[a-z0-9+#/.]+", text.lower())
    return all(any(t.startswith(w[:5]) for t in found) for w in words)


def coverage(resume: dict, job_skills: list[str]) -> tuple[int, list[str]]:
    """(percent of the job's skills the resume shows, the ones it shows). Its skills list or its text count."""
    if not job_skills:
        return 0, []
    have = {s.lower() for s in resume.get("skills", [])}
    shown = [s for s in job_skills if _shows(resume.get("text", ""), have, s)]
    return round(100 * len(shown) / len(job_skills)), shown


def _depth(resume: dict, job_skills: list[str]) -> int:
    """Tie-break: how many times the text names the job's skills (a resume that works a skill in
    several places beats one that lists it once)."""
    low = (resume.get("text") or "").lower()
    return sum(len(re.findall(rf"(?<![a-z0-9]){re.escape(s.lower())}(?![a-z0-9])", low)) for s in job_skills)


def best_resumes(owner: str, roles: list[dict]) -> dict:
    """job_id -> the resume that covers the most of that job's skills. Ties: the one that names those
    skills more often, then the newer one. Every resume's score comes too ("all"), and "tied" says
    how many others share the top score. Plain word match: no model call, no tokens."""
    resumes = store().list(owner)
    if not resumes:
        return {}
    out = {}
    for role in roles:
        need = role.get("skills") or role.get("matched_skills", []) + role.get("missing_skills", [])
        scored = []
        for i, r in enumerate(resumes):
            pct, shown = coverage(r, need)
            scored.append((pct, _depth(r, need), i, r, shown))
        ranked = sorted(scored, key=lambda t: (t[0], t[1], t[2]), reverse=True)
        pct, _, _, r, shown = ranked[0]
        out[role["job_id"]] = {
            "resume_id": r["resume_id"], "name": r["name"], "coverage": pct, "shown": shown, "skills": need,
            "tied": sum(1 for t in ranked[1:] if t[0] == pct),
            "all": [{"resume_id": x["resume_id"], "name": x["name"], "coverage": c, "shown": sh} for c, _, _, x, sh in ranked],
        }
    return out
