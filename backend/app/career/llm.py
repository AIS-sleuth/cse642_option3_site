"""The only code in the LangGraph graph that calls a chat model (profile, job matching, resume, interview).
The one other model call is embeddings for Meaning match: jobs.embed() in jobs.py, OpenRouter only.

Two providers, chosen by the key the user types: an OpenRouter key (sk-or-...) reaches any model
through OpenRouter; an Anthropic key (sk-ant-...) calls Claude directly through the Anthropic SDK.

The model id and the key arrive in the LangGraph graph's runtime CONTEXT, set per request
by the user in the app. Context is never checkpointed. (config["configurable"] IS copied into
checkpoint metadata, so a key put there gets saved: tests/test_intake.py proves it.)
"""
import json
import os
import re
from pathlib import Path

import anthropic
import httpx
import yaml
from dataclasses import dataclass, field
from functools import lru_cache

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
# Cap each reply. Without a cap OpenRouter reserves the model's full output limit (65k tokens for some
# models) against your balance and refuses the call (402) on a small or free-tier account.
MAX_TOKENS = int(os.getenv("MAX_TOKENS", "4000"))
OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"
MODELS_FILE = Path(__file__).resolve().parents[2] / "config" / "models.yaml"
OFFLINE = "offline"


def load_models() -> dict:
    return yaml.safe_load(MODELS_FILE.read_text())


@dataclass
class CoachContext:
    """Per-request settings. Passed to the LangGraph graph as graph.invoke(..., context=CoachContext(...))."""

    model: str = OFFLINE
    openrouter_api_key: str = ""  # the main key: OpenRouter (sk-or-) or Anthropic (sk-ant-)
    embedding_api_key: str = ""   # optional OpenRouter key used only for embeddings (Meaning match)
    retriever: str = "lexical"  # Session 10: "lexical" (offline) or "pgvector" (embeddings in Postgres)
    top_k: int = 5              # how many postings retrieve_roles hands to the fan-out
    owner: str = "me"           # whose saved job descriptions to search (Session 12 adds real sign-in)
    # Filled while the request runs: one entry per model or embedding call. Context is never saved.
    usage: list[dict] = field(default_factory=list, compare=False)

    def __repr__(self) -> str:  # never print a key into a log or a trace
        key = "***" if self.openrouter_api_key else ""
        ekey = "***" if self.embedding_api_key else ""
        return f"CoachContext(model={self.model!r}, openrouter_api_key={key!r}, embedding_api_key={ekey!r}, retriever={self.retriever!r}, top_k={self.top_k}, owner={self.owner!r}, calls={len(self.usage)})"


# ---------- Anthropic (direct Claude) ----------

ANTHROPIC_KEY_PREFIX = "sk-ant-"
# A Claude reply can include adaptive thinking, which counts toward max_tokens: give it room.
ANTHROPIC_MAX_TOKENS = int(os.getenv("ANTHROPIC_MAX_TOKENS", "16000"))
# Dollars per million tokens (input, output), Anthropic list prices, for the cost meter.
ANTHROPIC_PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}


def is_anthropic_key(key: str) -> bool:
    return key.strip().startswith(ANTHROPIC_KEY_PREFIX)


def embedding_key(ctx: "CoachContext | None") -> str:
    """The OpenRouter key for embeddings: the separate one if given, else the main key when it is
    an OpenRouter key. "" when there is none (an Anthropic key cannot embed)."""
    if ctx is None:
        return ""
    extra = ctx.embedding_api_key.strip()
    if extra and not is_anthropic_key(extra):
        return extra
    main = ctx.openrouter_api_key.strip()
    return main if main and not is_anthropic_key(main) else ""


def anthropic_model(model: str) -> str:
    """The Anthropic API id for a model, or "" when it is not a Claude model.
    Accepts direct ids (claude-opus-5-5) and OpenRouter ids (anthropic/claude-opus-5.5)."""
    m = model.strip()
    if m.startswith("anthropic/"):
        m = m.removeprefix("anthropic/").replace(".", "-")
    return m if m.startswith("claude-") else ""


def _anthropic_client(key: str) -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=key.strip(), timeout=120.0, max_retries=2)


def _anthropic_json(system: str, user: str, model: str, key: str, ctx: CoachContext | None) -> dict:
    claude = anthropic_model(model)
    if not claude:
        raise ValueError(
            f"An Anthropic key only works with Claude models, and {model!r} is not one. "
            "Pick a Claude model in Settings, or use an OpenRouter key."
        )
    response = _anthropic_client(key).messages.create(
        model=claude,
        max_tokens=ANTHROPIC_MAX_TOKENS,
        system=system + "\n\nReply with one JSON object and nothing else.",
        messages=[{"role": "user", "content": user}],
    )
    if response.stop_reason == "refusal":
        raise ValueError("Claude declined this request. Rephrase it, or try another model.")
    price_in, price_out = ANTHROPIC_PRICES.get(claude, (0.0, 0.0))
    usage = response.usage
    record_usage(ctx, claude, {
        "prompt_tokens": usage.input_tokens,
        "completion_tokens": usage.output_tokens,
        "cost": (usage.input_tokens * price_in + usage.output_tokens * price_out) / 1_000_000 if price_in else None,
    })
    text = "".join(b.text for b in response.content if b.type == "text")
    if response.stop_reason == "max_tokens" and not text.strip():
        raise ValueError("Claude ran out of room before answering. Raise ANTHROPIC_MAX_TOKENS or pick a smaller task.")
    match = re.search(r"\{.*\}", text, re.S)  # tolerate prose or code fences around the JSON
    return json.loads(match.group(0) if match else text)


def _verify_anthropic_key(key: str) -> None:
    try:
        _anthropic_client(key).models.list(limit=1)
    except anthropic.AuthenticationError:
        raise ValueError("Anthropic rejected this API key. Check that it is correct and active.") from None
    except anthropic.PermissionDeniedError:
        raise ValueError("This Anthropic key is not allowed to use the API.") from None


def settings(ctx: CoachContext | None) -> tuple[str, str]:
    """(model, api_key) from the runtime context."""
    ctx = ctx or CoachContext()
    model = ctx.model or load_models()["default"]
    key = ctx.openrouter_api_key
    if model != OFFLINE and not key:
        raise ValueError("No API key: type an OpenRouter or Anthropic key in the app, or pick the offline model.")
    return model, key


def verify_api_key(api_key: str) -> None:
    """Check OpenRouter authentication without invoking a model or returning key metadata."""
    if not api_key.strip():
        raise ValueError("Enter an OpenRouter or Anthropic API key first.")
    if is_anthropic_key(api_key):
        return _verify_anthropic_key(api_key)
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


def complete_json(system: str, user: str, ctx: CoachContext | None, temperature: float = 0) -> dict:
    """Ask the model for one JSON object and return it parsed. temperature > 0 (OpenRouter only) varies the
    answer between runs, for brainstorming; current Claude models choose their own sampling."""
    model, key = settings(ctx)
    if model == OFFLINE:
        return offline_extract(user)
    if is_anthropic_key(key):
        return _anthropic_json(system, user, model, key, ctx)
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_object"},
        "temperature": temperature,
        "max_tokens": MAX_TOKENS,
        "usage": {"include": True},  # ask OpenRouter for tokens and cost in the reply
    }
    r = httpx.post(OPENROUTER_URL, json=payload, headers={"Authorization": f"Bearer {key}"}, timeout=90)
    if getattr(r, "status_code", 200) in (400, 404) and "response_format" in r.text:
        # Some models (often the free ones) have no JSON mode: ask again without it; the prompt still asks for JSON.
        payload.pop("response_format")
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
