"""Multiple resumes: upload (PDF, Word, text), store, rename, delete, and the best resume for each role.
Offline: no key, no network. The Postgres test runs only with TEST_DATABASE_URL."""
import base64
import io
import os
import uuid

import pytest
from docx import Document
from fastapi.testclient import TestClient

from app.career import resumes
from app.career.llm import CoachContext

QA = """Name: Lambert Example
Current role: Release Engineer
Skills: Python, SQL, Docker, Kubernetes, testing, AWS
Led release planning and CI/CD for web and mobile apps; built Playwright test suites.
"""
DATA = """Name: Lambert Example
Current role: Data Engineer
Skills: Python, SQL, Airflow, dbt, Spark, Tableau
Built Python pipelines loading CSV data into Hive SQL; dashboards in Tableau and Grafana.
"""
CTX = CoachContext(model="offline")


def docx_bytes(text: str) -> bytes:
    doc = Document()
    for line in text.splitlines():
        doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def pdf_bytes(lines: list[str]) -> bytes:
    """A one-page PDF with real text, built by hand so the test needs no PDF writer."""
    content = "BT /F1 11 Tf 50 750 Td 14 TL " + " ".join(f"({ln}) '" for ln in lines) + " ET"
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, obj in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{obj}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def test_reads_word_pdf_and_text_files():
    assert "Release Engineer" in resumes.file_text("qa.docx", docx_bytes(QA))
    pdf = resumes.file_text("data.pdf", pdf_bytes(["Data Engineer resume", "Skills: Python, SQL, Airflow", "Built pipelines in Spark."]))
    assert "Airflow" in pdf and "Spark" in pdf
    assert resumes.file_text("notes.md", QA.encode()) == QA.strip()


@pytest.mark.parametrize("name,msg", [("old.doc", "docx"), ("photo.png", "PDF, Word"), ("broken.pdf", "PDF")])
def test_unreadable_files_say_what_to_do(name, msg):
    with pytest.raises(ValueError, match=msg):
        resumes.file_text(name, b"not really a file")


def test_saving_the_same_resume_twice_updates_it():
    first = resumes.save_resume(QA, CTX, filename="release.docx")
    again = resumes.save_resume(QA, CTX, name="Release engineer")
    assert first["resume_id"] == again["resume_id"] and len(resumes.list_resumes("me")) == 1
    assert again["name"] == "Release engineer"
    assert {"python", "kubernetes", "aws"} <= set(again["skills"])  # the Skills: line, offline
    assert "text" not in again and again["chars"] > 100


def test_best_resume_is_the_one_covering_most_of_the_job():
    qa = resumes.save_resume(QA, CTX, name="Release")
    data = resumes.save_resume(DATA, CTX, name="Data")
    roles = [
        {"job_id": "j1", "matched_skills": ["python"], "missing_skills": ["airflow", "dbt", "spark"]},
        {"job_id": "j2", "matched_skills": ["docker"], "missing_skills": ["kubernetes", "aws"]},
    ]
    best = resumes.best_resumes("me", roles)
    assert best["j1"]["resume_id"] == data["resume_id"] and best["j1"]["coverage"] == 100
    assert [x["resume_id"] for x in best["j1"]["all"]][0] == data["resume_id"] and len(best["j1"]["all"]) == 2
    assert best["j2"]["resume_id"] == qa["resume_id"] and best["j2"]["coverage"] == 100


def test_api_upload_list_rename_delete_and_use_for_a_job():
    import app.main as main

    client = TestClient(main.app)
    up = client.post("/api/resumes", json={"filename": "data.docx", "data_b64": base64.b64encode(docx_bytes(DATA)).decode()}).json()
    assert up["name"] == "data" and "airflow" in up["skills"]  # named after the file
    assert client.post("/api/resumes", json={"filename": "x.doc", "data_b64": base64.b64encode(b"x").decode()}).status_code == 400
    assert client.patch(f"/api/resumes/{up['resume_id']}", json={"name": "Data engineer"}).json()["name"] == "Data engineer"
    assert [r["name"] for r in client.get("/api/resumes").json()["resumes"]] == ["Data engineer"]

    # Matching shows the best resume for each role.
    thread = client.post("/api/coach", json={"resume_text": QA}).json()["thread_id"]
    jd = "Data Engineer at Lakeview\nBuild pipelines with Python, Airflow, dbt and Spark. SQL every day.\n"
    job_id = client.post("/api/jobs", json={"text": jd}).json()["job_id"]
    matched = client.post("/api/coach/roles", json={"thread_id": thread}).json()
    assert matched["best_resumes"][job_id]["name"] == "Data engineer"

    # Tailoring and STAR stories can start from that saved resume instead of the profile's.
    review = client.post("/api/resume/start", json={"thread_id": thread, "job_id": job_id, "resume_id": up["resume_id"]}).json()
    assert review["resume_from"] == "Data engineer" and "Airflow" in review["review"]["draft"]
    stories = client.post("/api/stories", json={"thread_id": thread, "job_id": job_id, "resume_id": up["resume_id"]}).json()
    assert stories["story_set"]["resume"] == "Data engineer"
    assert client.post("/api/stories", json={"thread_id": thread, "job_id": job_id, "resume_id": "cv-nope"}).status_code == 404

    linked = client.get(f"/api/resumes/{up['resume_id']}/text")
    assert linked.status_code == 200 and linked.headers["content-type"].startswith("text/plain")
    assert linked.text.startswith("Data engineer\n") and "Airflow" in linked.text
    assert client.delete(f"/api/resumes/{up['resume_id']}").status_code == 200
    assert client.get("/api/resumes").json()["resumes"] == []


PG = os.getenv("TEST_DATABASE_URL")


@pytest.mark.skipif(not PG, reason="set TEST_DATABASE_URL to a Postgres database to run this")
def test_postgres_store_keeps_resumes():
    resumes.use_store(resumes.PostgresStore(PG))
    owner = f"test-{uuid.uuid4().hex[:8]}"
    ctx = CoachContext(model="offline", owner=owner)
    saved = resumes.save_resume(QA, ctx, name="Release")
    resumes.use_store(resumes.PostgresStore(PG))  # a restart: a new store, the same database
    [row] = resumes.list_resumes(owner)
    assert row["resume_id"] == saved["resume_id"] and "docker" in row["skills"]
    assert resumes.store().rename(owner, saved["resume_id"], "Release engineer")
    assert resumes.store().get(owner, saved["resume_id"])["name"] == "Release engineer"
    assert resumes.store().delete(owner, saved["resume_id"]) and resumes.list_resumes(owner) == []


def test_select_profile_marks_the_resume_the_profile_came_from():
    import app.main as main

    client = TestClient(main.app)
    saved = client.post("/api/resumes", json={"text": DATA, "name": "Data engineer"}).json()
    text = client.get(f"/api/resumes/{saved['resume_id']}").json()["text"]

    # "Use for my profile" builds the profile from that resume's text: the reply names the resume.
    built = client.post("/api/coach", json={"resume_text": text}).json()
    assert built["profile_resume_id"] == saved["resume_id"]
    # A new session recalls the marker from the Store, and the export carries it.
    assert client.post("/api/coach/recall", json={}).json()["profile_resume_id"] == saved["resume_id"]
    assert client.get("/api/export").json()["profile_resume_id"] == saved["resume_id"]

    # Pasted text that is not saved matches no resume.
    assert client.post("/api/coach", json={"resume_text": QA}).json()["profile_resume_id"] not in ("", saved["resume_id"])


def test_best_resume_scores_phrases_breaks_ties_and_rescores_on_request():
    import app.main as main

    client = TestClient(main.app)
    pad = "Shipped releases on time for web and mobile teams over several years of steady work.\n"
    a = client.post("/api/resumes", json={"text": "Name: A\nRelease engineer. Python.\n" + pad, "name": "Short"}).json()
    b = client.post("/api/resumes", json={"text": "Name: B\nPython services; Python tests; managed stakeholders weekly.\n" + pad, "name": "Deep"}).json()
    roles = [{"job_id": "j1", "matched_skills": ["python"], "missing_skills": ["stakeholder management", "kubernetes"]},
             {"job_id": "j2", "matched_skills": ["python"], "missing_skills": []}]
    best = client.post("/api/resumes/best", json={"roles": roles}).json()["best_resumes"]
    # "managed stakeholders" counts for "stakeholder management"; every role gets scored.
    assert best["j1"]["resume_id"] == b["resume_id"] and best["j1"]["coverage"] == 67 and best["j1"]["tied"] == 0
    # Both show python (100% each): a tie, broken by the one that names it more often.
    assert best["j2"]["resume_id"] == b["resume_id"] and best["j2"]["tied"] == 1
    assert {x["resume_id"] for x in best["j2"]["all"]} == {a["resume_id"], b["resume_id"]}
