"""Anthropic keys (sk-ant-...) call Claude directly; OpenRouter keys keep going to OpenRouter.
No network: the Anthropic client is replaced by a fake."""
from types import SimpleNamespace

import pytest

from app.career import llm
from app.career.llm import CoachContext, anthropic_model, complete_json, is_anthropic_key

ANT_KEY = "sk-ant-api03-FAKE-KEY-FOR-TESTS"


def test_key_kinds():
    assert is_anthropic_key(ANT_KEY)
    assert not is_anthropic_key("sk-or-v1-FAKE")


def test_model_ids():
    assert anthropic_model("claude-opus-5-5") == "claude-opus-5-5"
    assert anthropic_model("anthropic/claude-opus-5.5") == "claude-opus-5-5"
    assert anthropic_model("google/gemini-3.5-flash-lite") == ""


class FakeMessages:
    def __init__(self, reply, stop="end_turn"):
        self.reply, self.stop, self.calls = reply, stop, []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            stop_reason=self.stop,
            content=[SimpleNamespace(type="text", text=self.reply)],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=100),
        )


def fake_client(monkeypatch, messages):
    seen = {}

    def make(key):
        seen["key"] = key
        return SimpleNamespace(messages=messages)

    monkeypatch.setattr(llm, "_anthropic_client", make)
    return seen


def test_anthropic_key_calls_claude(monkeypatch):
    messages = FakeMessages('Here you go: {"name": "Ada"}')
    seen = fake_client(monkeypatch, messages)
    ctx = CoachContext(model="claude-haiku-5-5", openrouter_api_key=ANT_KEY)
    assert complete_json("Extract.", "resume text", ctx) == {"name": "Ada"}
    assert seen["key"] == ANT_KEY
    assert messages.calls[0]["model"] == "claude-haiku-5-5"
    assert ctx.usage[0]["cost_usd"] == pytest.approx((1000 * 0.10 + 100 * 0.50) / 1_000_000)


def test_anthropic_key_translates_openrouter_claude_id(monkeypatch):
    messages = FakeMessages("{}")
    fake_client(monkeypatch, messages)
    complete_json("s", "u", CoachContext(model="anthropic/claude-opus-5.5", openrouter_api_key=ANT_KEY))
    assert messages.calls[0]["model"] == "claude-opus-5-5"


def test_anthropic_key_with_other_model_is_a_clear_error(monkeypatch):
    fake_client(monkeypatch, FakeMessages("{}"))
    with pytest.raises(ValueError, match="only works with Claude models"):
        complete_json("s", "u", CoachContext(model="google/gemini-3.5-flash-lite", openrouter_api_key=ANT_KEY))


def test_refusal_is_reported(monkeypatch):
    fake_client(monkeypatch, FakeMessages("", stop="refusal"))
    with pytest.raises(ValueError, match="declined"):
        complete_json("s", "u", CoachContext(model="claude-opus-5-5", openrouter_api_key=ANT_KEY))


def test_key_never_in_repr():
    assert ANT_KEY not in repr(CoachContext(model="claude-opus-5-5", openrouter_api_key=ANT_KEY))


def test_openrouter_retries_without_json_mode_when_model_lacks_it(monkeypatch):
    import httpx

    calls = []

    def fake_post(url, json, headers, timeout):
        calls.append(dict(json))
        if "response_format" in json:
            return httpx.Response(404, json={"error": {"message": "No endpoints found that support response_format"}},
                                  request=httpx.Request("POST", url))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}], "usage": {}},
                              request=httpx.Request("POST", url))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    out = complete_json("s", "u", CoachContext(model="google/gemma-4-31b-it:free", openrouter_api_key="sk-or-v1-FAKE"))
    assert out == {"ok": True} and len(calls) == 2 and "response_format" not in calls[1]
