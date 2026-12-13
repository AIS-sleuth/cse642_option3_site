"""Sign-in (Google Identity Platform): every /api call needs a token when AUTH_PROJECT_ID is set,
each account sees only its own data and sessions, and Delete account removes it all.
Offline: verify_token is replaced, so no Google keys are fetched."""
import pytest
from fastapi.testclient import TestClient

from app import auth

RESUME = """Name: Avery Example
Current role: Release Engineer
Skills: Python, SQL, Docker, Kubernetes, testing, AWS
Led release planning and CI/CD for web and mobile apps; built Playwright test suites for checkout.
"""
JD = """Senior Release Engineer at Example Co. We need Python, Docker, Kubernetes and CI/CD pipelines,
plus testing with Playwright. You will own release planning across web and mobile apps."""
USERS = {
    "tok-a": {"uid": "alice", "email": "alice@example.com", "email_verified": True, "provider": "google.com", "name": "Alice"},
    "tok-b": {"uid": "bob", "email": "bob@example.com", "email_verified": True, "provider": "password", "name": "Bob"},
}


@pytest.fixture
def client(monkeypatch):
    import app.main as main

    monkeypatch.setenv("AUTH_PROJECT_ID", "demo-project")
    monkeypatch.setenv("AUTH_API_KEY", "web-key")
    monkeypatch.setenv("ADMIN_EMAILS", "alice@example.com")

    def fake_verify(token):
        if token not in USERS:
            raise auth.AuthError(401, "Sign-in is not valid. Sign in again.")
        return USERS[token]

    monkeypatch.setattr(auth, "verify_token", fake_verify)
    monkeypatch.setattr(main, "accounts", auth.Accounts(None))
    return TestClient(main.app)


def h(token):
    return {"Authorization": f"Bearer {token}"}


def test_off_by_default(monkeypatch):
    import app.main as main

    monkeypatch.delenv("AUTH_PROJECT_ID", raising=False)
    c = TestClient(main.app)
    assert c.get("/api/auth/config").json() == {"enabled": False}
    assert c.get("/api/jobs").status_code == 200  # no sign-in needed: the class setup keeps working
    assert c.get("/api/account").json()["signed_in"] is False


def test_public_paths_and_401(client):
    cfg = client.get("/api/auth/config").json()
    assert cfg == {"enabled": True, "projectId": "demo-project", "apiKey": "web-key", "authDomain": "demo-project.firebaseapp.com",
                   "providers": ["google"]}
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/jobs").status_code == 401
    assert client.get("/api/jobs", headers=h("forged")).status_code == 401
    assert client.get("/api/jobs", headers=h("tok-a")).status_code == 200


def test_unverified_password_account_is_refused(monkeypatch):
    monkeypatch.setenv("AUTH_PROJECT_ID", "demo-project")

    class FakeKey:
        key = "k"

    class FakeJwks:
        def get_signing_key_from_jwt(self, token):
            return FakeKey()

    import jwt

    monkeypatch.setattr(auth, "_jwks", FakeJwks())
    monkeypatch.setattr(jwt, "decode", lambda *a, **k: {"sub": "x", "email_verified": False, "firebase": {"sign_in_provider": "password"}})
    with pytest.raises(auth.AuthError) as e:
        auth.verify_token("t")
    assert e.value.status == 403


def test_owner_is_the_signed_in_user(client):
    saved = client.post("/api/jobs", json={"text": JD, "owner": "bob"}, headers=h("tok-a"))
    assert saved.status_code == 200, saved.text
    assert len(client.get("/api/jobs?owner=alice", headers=h("tok-a")).json()["jobs"]) == 1
    # Bob asks for Alice's jobs by name and still gets only his own (none).
    assert client.get("/api/jobs?owner=alice", headers=h("tok-b")).json()["jobs"] == []


def test_sessions_belong_to_one_account(client):
    r = client.post("/api/coach", json={"resume_text": RESUME}, headers=h("tok-a"))
    assert r.status_code == 200, r.text
    thread = r.json()["thread_id"]
    assert thread.startswith(auth.thread_prefix("alice") + "-")
    assert client.get(f"/api/coach/state?thread_id={thread}", headers=h("tok-a")).status_code == 200
    assert client.get(f"/api/coach/state?thread_id={thread}", headers=h("tok-b")).status_code == 403
    assert client.post("/api/coach", json={"thread_id": thread, "message": "hi"}, headers=h("tok-b")).status_code == 403
    # Profiles are kept per account in the Store.
    assert client.get("/api/memory", headers=h("tok-a")).json()["profile"]
    assert client.get("/api/memory", headers=h("tok-b")).json()["profile"] is None


def test_account_admin_and_delete(client):
    client.post("/api/coach", json={"resume_text": RESUME}, headers=h("tok-a"))
    client.post("/api/jobs", json={"text": JD}, headers=h("tok-a"))
    client.get("/api/jobs", headers=h("tok-b"))
    me = client.get("/api/account", headers=h("tok-a")).json()
    assert me["email"] == "alice@example.com" and me["role"] == "admin" and me["saved_jobs"] == 1
    assert client.get("/api/admin/accounts", headers=h("tok-b")).status_code == 403
    listed = client.get("/api/admin/accounts", headers=h("tok-a")).json()
    assert {a["user_id"] for a in listed["accounts"]} == {"alice", "bob"}

    gone = client.delete("/api/account", headers=h("tok-a")).json()
    assert gone["deleted"] and gone["jobs"] == 1 and gone["threads"] == 1
    assert client.get("/api/jobs", headers=h("tok-a")).json()["jobs"] == []
    assert client.get("/api/memory", headers=h("tok-a")).json()["profile"] is None


def test_state_reply_uses_the_signed_in_owner(client, monkeypatch):
    import app.main as main

    seen = []
    monkeypatch.setattr(main, "_best_resumes", lambda roles, owner: seen.append(owner) or {})
    thread = client.post("/api/coach", json={"resume_text": RESUME}, headers=h("tok-a")).json()["thread_id"]
    client.get(f"/api/coach/state?thread_id={thread}", headers=h("tok-a"))
    assert seen and set(seen) == {"alice"}


@pytest.mark.skipif(not __import__("os").getenv("TEST_DATABASE_URL"), reason="needs TEST_DATABASE_URL")
def test_accounts_table_in_postgres(monkeypatch):
    import os

    monkeypatch.setenv("ADMIN_EMAILS", "alice@example.com")
    acc = auth.Accounts(os.environ["TEST_DATABASE_URL"])
    acc.delete("pg-alice")
    acc.touch({**USERS["tok-a"], "uid": "pg-alice"})
    row = acc.get("pg-alice")
    assert row["email"] == "alice@example.com" and row["role"] == "admin" and row["created_at"]
    assert any(a["user_id"] == "pg-alice" for a in acc.list())
    acc.delete("pg-alice")
    assert acc.get("pg-alice") is None


def test_providers_setting(monkeypatch):
    monkeypatch.setenv("AUTH_PROVIDERS", "google, password")
    assert auth.providers() == ["google", "password"]
    monkeypatch.setenv("AUTH_PROVIDERS", "password")
    assert auth.providers() == ["password"]
    monkeypatch.setenv("AUTH_PROVIDERS", "nonsense")
    assert auth.providers() == ["google"]
