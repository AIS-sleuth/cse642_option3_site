"""Session 10: the job descriptions you paste, and the retrieval behind the retrieve_roles node.

Your job descriptions (JDs) are the main path. Paste one in /coach and save_job:
  1. reads its title, company and skills (a model when you picked one; offline, labeled lines
     or a skills list),
  2. embeds it with the pinned embedding model when you gave a key,
  3. stores it under your owner name: Postgres table job_postings (pgvector) in Docker,
     an in-memory store in tests and when no database is configured.

search() then looks only at YOUR saved JDs. With none saved, it falls back to the eight
fictional demo postings in data/jobs, so the app and the tests work offline.

Two retrievers, picked per request by the runtime context:
- "lexical": shared words, no network, no key.
- "pgvector": the profile is embedded with the same model and the closest saved JDs come
  back by cosine distance.
"""
from __future__ import annotations  # store classes have a method named list

import hashlib
import math
import os
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path

import httpx

from .llm import OFFLINE, CoachContext, complete_json, embedding_key, record_usage

# In Docker, docker-compose.yml mounts ./data at /data and sets JOBS_DIR.
JOBS_DIR = Path(os.getenv("JOBS_DIR") or Path(__file__).resolve().parents[3] / "data" / "jobs")
EMBEDDINGS_URL = "https://openrouter.ai/api/v1/embeddings"
# The same SQL as supabase/migrations (safe to run again): an older database gets the table on first use.
MIGRATION = Path(__file__).resolve().parent / "job_postings.sql"
EMBEDDING_MODEL = "openai/text-embedding-3-small"  # pinned: stored vectors and queries must match
EMBEDDING_DIM = 1536
MAX_JD_CHARS = 20_000

WORD = re.compile(r"[a-z][a-z+#.]*")
STOP = {"and", "the", "a", "an", "to", "of", "in", "for", "with", "on", "you", "will", "is", "are", "that", "what", "who", "do", "not", "our", "we"}

# Offline skill reading: a pasted JD is prose, so without a model we look for known skill names.
SKILL_WORDS = [
    "python", "sql", "r", "java", "javascript", "typescript", "go", "scala", "excel", "tableau", "power bi", "looker",
    "postgres", "mysql", "snowflake", "bigquery", "spark", "airflow", "dbt", "kafka", "docker", "kubernetes", "git",
    "aws", "gcp", "azure", "etl", "data modeling", "statistics", "machine learning", "deep learning", "pytorch",
    "tensorflow", "scikit-learn", "nlp", "llm", "langgraph", "langchain", "rag", "prompt engineering", "mlops",
    "apis", "fastapi", "react", "testing", "experimentation", "a/b testing", "communication", "leadership",
]


def split_list(value: str) -> list[str]:
    return [v.strip().lower() for v in value.split(",") if v.strip()]


def labeled(text: str) -> dict:
    return {k.lower(): v.strip() for k, v in re.findall(r"^(Title|Company|Skills|Interests):\s*(.+)$", text, re.M)}


# ---------- demo postings: offline fixtures ----------

@lru_cache
def load_jobs(jobs_dir: Path = JOBS_DIR) -> tuple[dict, ...]:
    """The eight fictional demo postings in data/jobs, as plain dicts."""
    jobs = []
    for path in sorted(jobs_dir.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        fields = labeled(text)
        heading = text.splitlines()[0].lstrip("# ")
        company = heading.split(",", 1)[1].replace("(fictional)", "").strip() if "," in heading else ""
        jobs.append(
            {
                "job_id": path.stem,
                "title": fields.get("title", path.stem),
                "company": company,
                "skills": split_list(fields.get("skills", "")),
                "interests": split_list(fields.get("interests", "")),
                "text": text,
                "source": "demo",
            }
        )
    return tuple(jobs)


# ---------- reading a pasted JD ----------

JD_SYSTEM = (
    "You read a job description. Reply with ONE JSON object with keys: title (string), company (string), "
    "skills (list of short lowercase skill names the job asks for, at most 12), interests (list of short "
    "lowercase domains such as healthcare or education, at most 4). Use only facts in the text."
)


def read_jd(text: str, ctx: CoachContext) -> dict:
    """Title, company, skills and interests from a pasted JD."""
    fields = labeled(text)
    if fields.get("skills"):  # labeled lines win: the demo shape, and easy to test
        out = {k: fields.get(k, "") for k in ("title", "company")}
        out |= {"skills": split_list(fields["skills"]), "interests": split_list(fields.get("interests", ""))}
    elif ctx.model != OFFLINE:
        data = complete_json(JD_SYSTEM, text[:MAX_JD_CHARS], ctx)
        out = {
            "title": str(data.get("title", "")),
            "company": str(data.get("company", "")),
            "skills": [str(s).lower() for s in data.get("skills", [])][:12],
            "interests": [str(s).lower() for s in data.get("interests", [])][:4],
        }
    else:
        low = f" {text.lower()} "
        out = {
            "title": "",
            "company": "",
            "skills": [s for s in SKILL_WORDS if re.search(rf"(?<![a-z]){re.escape(s)}(?![a-z])", low)],
            "interests": [],
        }
    if not out["title"]:
        first = next((line.strip("# ").strip() for line in text.splitlines() if line.strip()), "Saved job")
        parts = re.split(r"\s+(?:at|@|-|–)\s+|,\s*", first, maxsplit=1)
        title, company = parts[0], (parts[1] if len(parts) > 1 else "")
        out["title"] = title.strip()[:80]
        out["company"] = out["company"] or re.sub(r"\(.*?\)", "", company).strip()[:80]
    return out


URL = re.compile(r"https?://[^\s<>()\"']+")


def job_url(text: str) -> str:
    """The first web link in a posting's text ("Link: https://..." when pasted with one), or ""."""
    m = URL.search(text or "")
    return m.group(0).rstrip(".,;") if m else ""


def job_id_for(text: str) -> str:
    """The same JD pasted twice gets the same id, so saving again updates instead of duplicating."""
    return "jd-" + hashlib.sha256(" ".join(text.split()).encode()).hexdigest()[:12]


# ---------- embeddings ----------

def embed(texts: list[str], api_key: str, ctx: CoachContext | None = None) -> list[list[float]]:
    r = httpx.post(
        EMBEDDINGS_URL,
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": EMBEDDING_MODEL, "input": texts},
        timeout=60,
    )
    r.raise_for_status()
    body = r.json()
    record_usage(ctx, EMBEDDING_MODEL, body.get("usage") or {})
    return [d["embedding"] for d in sorted(body["data"], key=lambda d: d["index"])]


def _cos(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


# ---------- the store: Postgres in Docker, memory otherwise ----------

def _public(row: dict) -> dict:
    """A stored row without its vector: vectors stay in the store, never in State."""
    return {k: v for k, v in row.items() if k != "embedding"} | {"embedded": bool(row.get("embedding")), "url": job_url(row.get("text", ""))}


class MemoryStore:
    """Used by the tests and whenever DATABASE_URL is not set. Forgets everything on restart."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict] = {}

    def upsert(self, owner: str, job: dict, embedding: list[float] | None) -> None:
        self.rows[(owner, job["job_id"])] = {**job, "embedding": embedding}

    def list(self, owner: str) -> list[dict]:
        return [_public(r) for (o, _), r in sorted(self.rows.items()) if o == owner]

    def delete(self, owner: str, job_id: str) -> bool:
        return self.rows.pop((owner, job_id), None) is not None

    def nearest(self, owner: str, vector: list[float], k: int) -> list[dict]:
        scored = [
            (_public(r), _cos(vector, r["embedding"]))
            for (o, _), r in self.rows.items()
            if o == owner and r["embedding"]
        ]
        scored.sort(key=lambda p: (-p[1], p[0]["job_id"]))
        return [{**job, "similarity": round(max(sim, 0.0), 4)} for job, sim in scored[:k]]


class PostgresStore:
    """Table cse642.job_postings (supabase/migrations). One row per owner and JD."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.ready = False

    def _conn(self):
        import psycopg

        conn = psycopg.connect(self.url, connect_timeout=3)
        if not self.ready:  # a database created before Session 10 has no job_postings yet: add it
            conn.execute(MIGRATION.read_text(encoding="utf-8"))
            conn.commit()
            self.ready = True
        return conn

    def upsert(self, owner: str, job: dict, embedding: list[float] | None) -> None:
        vec = "[" + ",".join(f"{x:.6f}" for x in embedding) + "]" if embedding else None
        with self._conn() as conn:
            conn.execute(
                "insert into cse642.job_postings (owner, job_id, title, company, skills, interests, content, embedding) "
                "values (%s, %s, %s, %s, %s, %s, %s, %s::vector) "
                "on conflict (owner, job_id) do update set title = excluded.title, company = excluded.company, "
                "skills = excluded.skills, interests = excluded.interests, content = excluded.content, "
                "embedding = coalesce(excluded.embedding, cse642.job_postings.embedding)",
                (owner, job["job_id"], job["title"], job["company"], job["skills"], job["interests"], job["text"], vec),
            )

    def list(self, owner: str) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "select job_id, title, company, skills, interests, content, embedding is not null "
                "from cse642.job_postings where owner = %s order by created_at, job_id",
                (owner,),
            ).fetchall()
        return [_row(r) for r in rows]

    def delete(self, owner: str, job_id: str) -> bool:
        with self._conn() as conn:
            return conn.execute("delete from cse642.job_postings where owner = %s and job_id = %s", (owner, job_id)).rowcount > 0

    def nearest(self, owner: str, vector: list[float], k: int) -> list[dict]:
        vec = "[" + ",".join(f"{x:.6f}" for x in vector) + "]"
        with self._conn() as conn:
            rows = conn.execute(
                "select job_id, title, company, skills, interests, content, true, "
                "1 - (embedding <=> %s::vector) as similarity "
                "from cse642.job_postings where owner = %s and embedding is not null "
                "order by embedding <=> %s::vector limit %s",
                (vec, owner, vec, k),
            ).fetchall()
        return [{**_row(r[:7]), "similarity": round(max(float(r[7]), 0.0), 4)} for r in rows]


def _row(r) -> dict:
    job_id, title, company, skills, interests, content, embedded = r
    return {
        "job_id": job_id, "title": title, "company": company, "skills": list(skills or []),
        "interests": list(interests or []), "text": content, "source": "saved", "embedded": bool(embedded),
        "url": job_url(content),
    }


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


# ---------- save, then search ----------

def save_job(text: str, ctx: CoachContext) -> dict:
    """Read, embed (when there is a key) and store one pasted JD. Returns what was saved, without the vector."""
    text = text.strip()
    if len(text) < 40:
        raise ValueError("Paste the whole job description: it looks too short.")
    if len(text) > MAX_JD_CHARS:
        raise ValueError(f"That job description is longer than {MAX_JD_CHARS} characters. Paste the main part.")
    job = {"job_id": job_id_for(text), "text": text, "source": "saved", **read_jd(text, ctx)}
    vector = None
    # Embeddings come from OpenRouter; with an Anthropic key the JD is saved for word match only.
    if embedding_key(ctx):
        [vector] = embed([text], embedding_key(ctx), ctx)
        if len(vector) != EMBEDDING_DIM:
            raise ValueError("The embedding model returned the wrong size; check EMBEDDING_MODEL.")
    store().upsert(ctx.owner, job, vector)
    return {k: v for k, v in job.items() if k != "text"} | {"embedded": vector is not None, "url": job_url(text)}


def profile_query(profile: dict) -> str:
    """The text we search with: what the person wants, then what they have."""
    skills = ", ".join(s["name"] for s in profile.get("skills", []))
    interests = ", ".join(profile.get("interests", []))
    return f"{profile.get('target_role', '')}. Interests: {interests}. Skills: {skills}."


def _vector(text: str) -> Counter:
    return Counter(w for w in WORD.findall(text.lower()) if w not in STOP)


def _cosine(a: Counter, b: Counter) -> float:
    dot = sum(a[w] * b[w] for w in a.keys() & b.keys())
    norm = math.sqrt(sum(v * v for v in a.values())) * math.sqrt(sum(v * v for v in b.values()))
    return dot / norm if norm else 0.0


def lexical_search(query: str, k: int, pool: list[dict] | tuple[dict, ...] | None = None) -> list[dict]:
    q = _vector(query)
    pool = load_jobs() if pool is None else pool
    scored = [{**job, "similarity": round(_cosine(q, _vector(job["text"])), 4)} for job in pool]
    scored.sort(key=lambda j: (-j["similarity"], j["job_id"]))  # ties break by id: same input, same order
    return scored[:k]


def search(profile: dict, ctx: CoachContext | None) -> tuple[list[dict], list[str]]:
    """(postings, notes). Your saved JDs first; the demo postings only when you have saved none."""
    ctx = ctx or CoachContext()
    owner = ctx.owner
    query = profile_query(profile)
    saved = store().list(owner)
    if ctx.retriever == "pgvector":
        if not embedding_key(ctx):
            raise ValueError("Meaning match needs an OpenRouter key to embed your profile (Anthropic has no embeddings). "
                             "Add one in Settings under 'OpenRouter key for Meaning match', or use Word match.")
        if any(j["embedded"] for j in saved):
            [vec] = embed([query], embedding_key(ctx), ctx)
            return store().nearest(owner, vec, ctx.top_k), []
        note = "No saved job description has an embedding yet, so word match was used. Save one with your key."
        return lexical_search(query, ctx.top_k, saved or None), [note]
    if saved:
        return lexical_search(query, ctx.top_k, saved), []
    return lexical_search(query, ctx.top_k), ["No saved job descriptions yet: showing the demo postings. Paste one you found."]
