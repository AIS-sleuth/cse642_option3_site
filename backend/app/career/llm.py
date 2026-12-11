"""The only code in the graph that talks to a model.

The model id and the OpenRouter key arrive in the graph's runtime CONTEXT, set per request
by the user in the app. Context is never checkpointed. (config["configurable"] IS copied into
checkpoint metadata, so a key put there gets saved: tests/test_intake.py proves it.)
"""
import json
import re
from pathlib import Path

import httpx
import yaml
from dataclasses import dataclass, field
from functools import lru_cache

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"
MODELS_FILE = Path(__file__).resolve().parents[2] / "config" / "models.yaml"
OFFLINE = "offline"


def load_models() -> dict:
    return yaml.safe_load(MODELS_FILE.read_text())


@dataclass
class CoachContext:
    """Per-request settings. Passed as graph.invoke(..., context=CoachContext(...))."""

    model: str = OFFLINE
    openrouter_api_key: str = ""
    retriever: str = "lexical"  # Session 10: "lexical" (offline) or "pgvector" (embeddings in Postgres)
    top_k: int = 5              # how many postings retrieve_roles hands to the fan-out
    owner: str = "me"           # whose saved job descriptions to search (Session 12 adds real sign-in)
    # Filled while the request runs: one entry per model or embedding call. Context is never saved.
    usage: list[dict] = field(default_factory=list, compare=False)

    def __repr__(self) -> str:  # never print a key into a log or a trace
        key = "***" if self.openrouter_api_key else ""
        return f"CoachContext(model={self.model!r}, openrouter_api_key={key!r}, retriever={self.retriever!r}, top_k={self.top_k}, owner={self.owner!r}, calls={len(self.usage)})"


def settings(ctx: CoachContext | None) -> tuple[str, str]:
    """(model, api_key) from the runtime context."""
    ctx = ctx or CoachContext()
    model = ctx.model or load_models()["default"]
    key = ctx.openrouter_api_key
    if model != OFFLINE and not key:
        raise ValueError("No OpenRouter key: type one in the app, or pick the offline model.")
    return model, key


def verify_api_key(api_key: str) -> None:
    """Check OpenRouter authentication without invoking a model or returning key metadata."""
    if not api_key.strip():
        raise ValueError("Enter an OpenRouter API key first.")
    response = httpx.get(
        OPENROUTER_KEY_URL,
        headers={"Authorization": f"Bearer {api_key.strip()}"},
        timeout=15,
    )
    if response.status_code == 401:
        raise ValueError("OpenRouter rejected this API key. Check that it is correct and active.")
    if response.status_code == 403:
        raise ValueError("This API key is not allowed to check its status.")
    response.raise_for_status()


def complete_json(system: str, user: str, ctx: CoachContext | None) -> dict:
    """Ask the model for one JSON object and return it parsed."""
    model, key = settings(ctx)
    if model == OFFLINE:
        return offline_extract(user)
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_object"},
        "temperature": 0,
        "usage": {"include": True},  # ask OpenRouter for tokens and cost in the reply
    }
    r = httpx.post(OPENROUTER_URL, json=payload, headers={"Authorization": f"Bearer {key}"}, timeout=90)
    r.raise_for_status()
    body = r.json()
    record_usage(ctx, model, body.get("usage") or {})
    text = body["choices"][0]["message"]["content"]
    match = re.search(r"\{.*\}", text, re.S)  # some models wrap JSON in prose or fences
    return json.loads(match.group(0) if match else text)


# ---------- cost: tokens x price, per request ----------

MODELS_URL = "https://openrouter.ai/api/v1/models"


@lru_cache(maxsize=1)
def _prices() -> dict[str, tuple[float, float]]:
    """(input, output) dollars per token for every OpenRouter model. Public list, no key needed."""
    try:
        data = httpx.get(MODELS_URL, timeout=10).json()["data"]
    except Exception:  # no network: cost shows as tokens only
        return {}
    out = {}
    for m in data:
        p = m.get("pricing") or {}
        try:
            out[m["id"]] = (float(p.get("prompt") or 0), float(p.get("completion") or 0))
        except (TypeError, ValueError):
            continue
    return out


def record_usage(ctx: CoachContext | None, model: str, usage: dict) -> None:
    """Add one call to the request's meter. Prefer OpenRouter's own cost; else tokens x listed price."""
    if ctx is None:
        return
    prompt = int(usage.get("prompt_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    cost = usage.get("cost")
    if cost is None:
        price_in, price_out = _prices().get(model, (0.0, 0.0))
        cost = prompt * price_in + completion * price_out
    ctx.usage.append({"model": model, "prompt_tokens": prompt, "completion_tokens": completion, "cost_usd": float(cost)})


def usage_summary(ctx: CoachContext) -> dict:
    """One line for the Settings panel: what this run cost."""
    return {
        "calls": len(ctx.usage),
        "tokens": sum(u["prompt_tokens"] + u["completion_tokens"] for u in ctx.usage),
        "cost_usd": round(sum(u["cost_usd"] for u in ctx.usage), 6),
        "models": sorted({u["model"] for u in ctx.usage}),
    }


# ---------- offline model: deterministic, for learning and for tests ----------

LABELS = {
    "name": "name",
    "current role": "current_role",
    "years of experience": "years_experience",
    "skills": "skills",
    "interests": "interests",
    "target role": "target_role",
}


def offline_extract(text: str) -> dict:
    """Read 'Label: value' lines. Real models read free prose; this one needs labels."""
    out: dict = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        label, value = (p.strip() for p in line.split(":", 1))
        key = LABELS.get(label.lower().lstrip("-* #"))
        if not key or not value:
            continue
        if key in ("skills", "interests"):
            items = [v.strip() for v in value.split(",") if v.strip()]
            out[key] = [{"name": v} for v in items] if key == "skills" else items
        elif key == "years_experience":
            digits = re.search(r"\d+", value)
            out[key] = int(digits.group(0)) if digits else 0
        else:
            out[key] = value
    return out
