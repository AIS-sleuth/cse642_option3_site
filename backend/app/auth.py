"""Sign-in with Google Identity Platform (Firebase Authentication).

How it works:
- The page signs people in with Google or email + password (Firebase JS SDK) and sends the short-lived
  ID token on every /api call: `Authorization: Bearer <token>`.
- `AuthMiddleware` checks that token's signature against Google's public keys, then makes the signed-in
  user's id (`uid`) the owner of the request: it overwrites any `owner` the page sent, in the query string
  and in a JSON body, so one person can never read or change another person's data.
- New LangGraph thread ids start with a prefix made from the uid, and a thread id that does not carry the
  caller's prefix is refused (403), so sessions cannot be shared either.

Turned on by AUTH_PROJECT_ID (the Google Cloud project that runs Identity Platform). Without it the app
works as before, with one shared owner "me" (local development, the tests, the class setup).
Not secret: the project id and the web API key only name the project; they are served to the page by
/api/auth/config and kept in Cloud Run settings, not in the code.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import os
import time
import uuid
from urllib.parse import parse_qsl, urlencode

LOCAL_OWNER = "me"
JWKS_URL = "https://www.googleapis.com/service_accounts/v1/jwk/securetoken@system.gserviceaccount.com"
# Paths anyone may call: health, the sign-in settings the page needs before sign-in, the model list,
# and the class's /ask demo (EventSource cannot send a header; it uses no user data).
PUBLIC = ("/api/health", "/api/auth/config", "/api/models", "/api/chat")

_user: contextvars.ContextVar[dict | None] = contextvars.ContextVar("user", default=None)
_jwks = None


def project_id() -> str:
    return os.getenv("AUTH_PROJECT_ID", "").strip()


def enabled() -> bool:
    return bool(project_id())


def config() -> dict:
    """What the page needs to start the Firebase JS SDK. Empty when sign-in is off."""
    if not enabled():
        return {"enabled": False}
    pid = project_id()
    return {
        "enabled": True,
        "projectId": pid,
        "apiKey": os.getenv("AUTH_API_KEY", "").strip(),
        "authDomain": os.getenv("AUTH_DOMAIN", "").strip() or f"{pid}.firebaseapp.com",
        "providers": providers(),
    }


def providers() -> list[str]:
    """Sign-in methods the page offers: AUTH_PROVIDERS, comma-separated, "google" and/or "password".
    Google only by default: Google handles passwords, email checks and 2-step verification.
    The method must also be turned on in Identity Platform > Providers."""
    wanted = [p.strip().lower() for p in os.getenv("AUTH_PROVIDERS", "google").split(",")]
    return [p for p in ("google", "password") if p in wanted] or ["google"]


def current_user() -> dict | None:
    return _user.get()


def current_owner(fallback: str = LOCAL_OWNER) -> str:
    u = _user.get()
    return u["uid"] if u else fallback


def thread_prefix(owner: str) -> str:
    return "u" + hashlib.sha256(owner.encode()).hexdigest()[:16]


def new_thread_id() -> str:
    """A thread id for the caller: prefixed with their owner hash when sign-in is on."""
    u = _user.get()
    return f"{thread_prefix(u['uid'])}-{uuid.uuid4()}" if u else str(uuid.uuid4())


def owns_thread(thread_id: str | None) -> bool:
    u = _user.get()
    return not thread_id or u is None or str(thread_id).startswith(thread_prefix(u["uid"]) + "-")


class AuthError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def verify_token(token: str) -> dict:
    """Check a Firebase / Identity Platform ID token: signature (Google's keys, RS256), audience,
    issuer, expiry and subject. Returns {uid, email, email_verified, provider, name}."""
    global _jwks
    import jwt  # PyJWT

    if _jwks is None:
        _jwks = jwt.PyJWKClient(JWKS_URL, cache_keys=True, lifespan=3600)
    pid = project_id()
    try:
        key = _jwks.get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=pid, issuer=f"https://securetoken.google.com/{pid}",
                            options={"require": ["exp", "iat", "sub"]}, leeway=30)
    except Exception as e:  # expired, wrong project, bad signature, keys unreachable
        raise AuthError(401, f"Sign-in is not valid ({type(e).__name__}). Sign in again.") from None
    if not claims.get("sub"):
        raise AuthError(401, "Sign-in is not valid. Sign in again.")
    provider = (claims.get("firebase") or {}).get("sign_in_provider", "")
    if provider == "password" and not claims.get("email_verified"):
        raise AuthError(403, "Verify your email first: open the link we sent you, then sign in again.")
    return {"uid": claims["sub"], "email": claims.get("email", ""), "email_verified": bool(claims.get("email_verified")),
            "provider": provider, "name": claims.get("name", "")}


def _json(status: int, message: str) -> tuple[dict, bytes]:
    body = json.dumps({"detail": message}).encode()
    start = {"type": "http.response.start", "status": status,
             "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]}
    return start, body


class AuthMiddleware:
    """Pure ASGI middleware (so the signed-in user reaches every endpoint, sync or async)."""

    def __init__(self, app, on_user=None):
        self.app = app
        self.on_user = on_user  # called with the user dict after a good token (accounts table)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not enabled() or not scope["path"].startswith("/api/") or scope["path"].startswith(PUBLIC):
            return await self.app(scope, receive, send)

        async def refuse(status: int, message: str):
            start, body = _json(status, message)
            await send(start)
            await send({"type": "http.response.body", "body": body})

        headers = dict(scope.get("headers") or [])
        auth = headers.get(b"authorization", b"").decode()
        if not auth.lower().startswith("bearer "):
            return await refuse(401, "Sign in to use Career Companion.")
        try:
            user = verify_token(auth[7:].strip())
        except AuthError as e:
            return await refuse(e.status, e.message)

        token = _user.set(user)
        try:
            if self.on_user:
                try:
                    self.on_user(user)
                except Exception as e:  # the accounts table must never block a request
                    logging.getLogger("uvicorn.error").warning("[auth] account update skipped: %s", type(e).__name__)

            # The owner is always the signed-in user, whatever the page sent.
            query = [(k, v) for k, v in parse_qsl(scope.get("query_string", b"").decode(), keep_blank_values=True) if k != "owner"]
            if any(k == "thread_id" and not owns_thread(v) for k, v in query):
                return await refuse(403, "That session belongs to another account.")
            scope = dict(scope, query_string=urlencode([*query, ("owner", user["uid"])]).encode())

            body = b""
            if scope["method"] in ("POST", "PUT", "PATCH", "DELETE"):
                more = True
                while more:
                    message = await receive()
                    body += message.get("body", b"")
                    more = message.get("more_body", False)
                if body and headers.get(b"content-type", b"").startswith(b"application/json"):
                    try:
                        data = json.loads(body)
                    except ValueError:
                        data = None
                    if isinstance(data, dict):
                        if not owns_thread(data.get("thread_id")):
                            return await refuse(403, "That session belongs to another account.")
                        data["owner"] = user["uid"]
                        body = json.dumps(data).encode()
                        scope["headers"] = [(k, v) for k, v in scope["headers"] if k != b"content-length"] + [(b"content-length", str(len(body)).encode())]

                sent = False

                async def replay():
                    nonlocal sent
                    if not sent:
                        sent = True
                        return {"type": "http.request", "body": body, "more_body": False}
                    return await receive()

                return await self.app(scope, replay, send)
            return await self.app(scope, receive, send)
        finally:
            _user.reset(token)


# ---------- accounts: who has signed in, and when ----------

ACCOUNTS_SQL = """
create schema if not exists cse642;
create table if not exists cse642.accounts (
  user_id      text primary key,
  email        text not null default '',
  display_name text not null default '',
  provider     text not null default '',
  role         text not null default 'user',
  created_at   timestamptz not null default now(),
  last_seen_at timestamptz not null default now()
);
"""


class Accounts:
    """cse642.accounts in Postgres when DATABASE_URL is set, a dict otherwise. touch() writes at most
    once a minute per user, so signed-in traffic does not mean a database write per request."""

    def __init__(self, url: str | None = None):
        self.url = url
        self.rows: dict[str, dict] = {}
        self.seen: dict[str, float] = {}
        self.ready = False

    def _conn(self):
        import psycopg

        conn = psycopg.connect(self.url, connect_timeout=5, autocommit=True)
        if not self.ready:
            conn.execute(ACCOUNTS_SQL)
            self.ready = True
        return conn

    def touch(self, user: dict) -> None:
        now = time.time()
        if now - self.seen.get(user["uid"], 0) < 60:
            return
        self.seen[user["uid"]] = now
        role = "admin" if user.get("email", "").lower() in _admins() and user.get("email_verified") else "user"
        if not self.url:
            row = self.rows.setdefault(user["uid"], {"user_id": user["uid"], "created_at": now})
            row.update(email=user.get("email", ""), display_name=user.get("name", ""), provider=user.get("provider", ""),
                       role=role, last_seen_at=now)
            return
        with self._conn() as conn:
            conn.execute(
                "insert into cse642.accounts (user_id, email, display_name, provider, role) values (%s, %s, %s, %s, %s) "
                "on conflict (user_id) do update set email = excluded.email, display_name = excluded.display_name, "
                "provider = excluded.provider, role = excluded.role, last_seen_at = now()",
                (user["uid"], user.get("email", ""), user.get("name", ""), user.get("provider", ""), role))

    def get(self, uid: str) -> dict | None:
        if not self.url:
            return self.rows.get(uid)
        with self._conn() as conn:
            r = conn.execute("select user_id, email, display_name, provider, role, created_at, last_seen_at "
                             "from cse642.accounts where user_id = %s", (uid,)).fetchone()
        if not r:
            return None
        keys = ("user_id", "email", "display_name", "provider", "role", "created_at", "last_seen_at")
        return {k: (v.isoformat(timespec="seconds") if hasattr(v, "isoformat") else v) for k, v in zip(keys, r)}

    def list(self) -> list[dict]:
        if not self.url:
            return sorted(self.rows.values(), key=lambda r: r["created_at"])
        with self._conn() as conn:
            rows = conn.execute("select user_id, email, provider, role, created_at, last_seen_at from cse642.accounts "
                                "order by created_at").fetchall()
        keys = ("user_id", "email", "provider", "role", "created_at", "last_seen_at")
        return [{k: (v.isoformat(timespec="seconds") if hasattr(v, "isoformat") else v) for k, v in zip(keys, r)} for r in rows]

    def delete(self, uid: str) -> None:
        self.seen.pop(uid, None)
        if not self.url:
            self.rows.pop(uid, None)
            return
        with self._conn() as conn:
            conn.execute("delete from cse642.accounts where user_id = %s", (uid,))


def _admins() -> set[str]:
    """ADMIN_EMAILS: comma-separated emails that get the admin role (the accounts list)."""
    return {e.strip().lower() for e in os.getenv("ADMIN_EMAILS", "").split(",") if e.strip()}
