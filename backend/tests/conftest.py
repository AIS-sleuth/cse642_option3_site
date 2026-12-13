import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from app.career import jobs, resumes


@pytest.fixture(autouse=True)
def fresh_job_store(monkeypatch):
    """Every test gets an empty in-memory job store, and the API an empty graph and Store:
    no database, nothing left over from another test."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("AUTH_PROJECT_ID", raising=False)  # sign-in off, even if backend/.env turns it on
    store = jobs.MemoryStore()
    jobs.use_store(store)
    resumes.use_store(resumes.MemoryStore())
    import app.main as main
    from app.career.graph import compile_with_memory

    main.coach_store = InMemoryStore()
    main.coach_graph = compile_with_memory(InMemorySaver(), main.coach_store)
    yield store
    jobs.use_store(None)
    resumes.use_store(None)
