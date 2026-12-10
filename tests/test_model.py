"""The observer's model client: trust rules, the llm-harness locked route, discovery. All data is made up.

No test opens a socket: every request goes to a fake transport that records it.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any

import pytest

from memlane import model
from memlane.config import ModelConfig
from memlane.model import Client, ModelError, Response

LOCKED = {
    "backend": "local",
    "ruleId": "caller-lock",
    "locked": True,
    "trace": [{"step": "caller-lock", "source": "header", "matched": True}],
}


def chat_body(content: str) -> bytes:
    return json.dumps({"choices": [{"message": {"role": "assistant", "content": content}}]}).encode()


class FakeTransport:
    """Answers by path; records (method, url, headers, body). An exception as answer is raised."""

    def __init__(self, answers: Mapping[str, Any]) -> None:
        self.answers = dict(answers)
        self.calls: list[tuple[str, str, dict[str, str], Any]] = []

    def __call__(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout: float
    ) -> Response:
        self.calls.append((method, url, dict(headers), json.loads(body) if body else None))
        for suffix, answer in self.answers.items():
            if url.endswith(suffix):
                if isinstance(answer, BaseException):
                    raise answer
                if callable(answer):
                    result: Response = answer()
                    return result
                return answer  # type: ignore[no-any-return]
        raise ConnectionRefusedError(url)


def harness(explain: Any = None, chat: Any = None) -> FakeTransport:
    return FakeTransport(
        {
            "/route/explain": explain or Response(200, {}, json.dumps(LOCKED).encode()),
            "/v1/chat/completions": chat or Response(200, {"x-harness-backend": "local"}, chat_body("{}")),
        }
    )


HARNESS = ModelConfig(profile="llm-harness", url="http://127.0.0.1:11500")
OLLAMA = ModelConfig(profile="openai", url="http://localhost:11434/v1", name="tiny-model:1b")


# --- trust rules -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://api.openai.com/v1",
        "https://api.anthropic.com",
        "https://api.x.ai/v1",
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "https://openrouter.ai/api/v1",
        "https://api.groq.com/openai/v1",
        "https://myres.openai.azure.com/openai",
        "https://bedrock-runtime.eu-west-1.amazonaws.com",
        "https://API.OpenAI.com./v1",
    ],
)
def test_a_paid_api_url_is_refused_even_when_trusted(url: str) -> None:
    transport = FakeTransport({})
    for trusted in (False, True):
        for profile in ("openai", "llm-harness"):
            mc = ModelConfig(profile=profile, url=url, name="m", trusted_remote=trusted)
            with pytest.raises(ModelError) as err:
                Client(mc, transport)
            assert err.value.kind == "refused"
            assert "paid API" in str(err.value)
    assert transport.calls == []  # refused before anything is sent


@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1:11434/v1", "http://127.1.2.3:8080", "http://[::1]:1234/v1", "http://localhost:11500"],
)
def test_loopback_urls_are_allowed(url: str) -> None:
    assert model.check_url(url) is None


def test_another_machine_needs_trusted_remote() -> None:
    url = "http://192.168.1.20:11434/v1"
    assert "not this machine" in (model.check_url(url) or "")
    assert model.check_url(url, trusted_remote=True) is None
    with pytest.raises(ModelError, match="not this machine"):
        Client(ModelConfig(url=url, name="m"), FakeTransport({}))


@pytest.mark.parametrize(
    "url", ["ftp://127.0.0.1/", "127.0.0.1:11434", "http://user:pw@127.0.0.1:1/", "http://127.0.0.1:99999/"]
)
def test_malformed_or_credentialed_urls_are_refused(url: str) -> None:
    assert model.check_url(url, trusted_remote=True) is not None


def test_no_model_configured_is_refused() -> None:
    with pytest.raises(ModelError) as err:
        Client(ModelConfig(url="http://127.0.0.1:11434/v1"), FakeTransport({}))
    assert err.value.kind == "refused"


def test_the_real_transport_ignores_proxies_and_redirects() -> None:
    handlers = {type(h).__name__ for h in model._OPENER.handlers}
    assert "_NoRedirect" in handlers
    # build_opener drops ProxyHandler({}) (it has no *_open methods) and adds no default one,
    # so no handler of this opener ever sends through a proxy.
    assert all(getattr(h, "proxies", {}) == {} for h in model._OPENER.handlers)
    assert "ProxyHandler" not in handlers


# --- llm-harness profile (R4) ------------------------------------------------------------------


def test_harness_headers_and_model_are_the_locked_route() -> None:
    transport = harness()
    Client(HARNESS, transport).chat("system", "user")
    explain, chat = transport.calls
    assert explain[1] == "http://127.0.0.1:11500/route/explain"
    assert chat[1] == "http://127.0.0.1:11500/v1/chat/completions"
    for _, _, headers, body in (explain, chat):
        assert body["model"] == "llm-harness/local-only"
        assert headers["x-harness-route"] == "local-only"
        assert headers["x-harness-client"] == "memlane"
        assert headers["x-yllm-memory"] == "off"
        assert not any(name.lower() == "x-yllm-priority" for name in headers)


def test_the_route_probe_is_neutral_text() -> None:
    transport = harness()
    Client(HARNESS, transport).chat("system", "made-up session words")
    probe = transport.calls[0][3]
    assert probe["messages"] == [{"role": "user", "content": model.ROUTE_PROBE}]


def test_route_is_checked_once_per_client() -> None:
    transport = harness()
    client = Client(HARNESS, transport)
    client.chat("s", "u")
    client.chat("s", "u")
    assert [c[1].rsplit("/", 1)[-1] for c in transport.calls] == ["explain", "completions", "completions"]


@pytest.mark.parametrize(
    "decision",
    [
        {**LOCKED, "locked": False},
        {**LOCKED, "backend": "grok"},
        {**LOCKED, "trace": [{"step": "privacy", "matched": False}]},
        {**LOCKED, "trace": [{"step": "caller-lock", "matched": False}]},
        {"backend": "local"},
        ["not", "an", "object"],
    ],
)
def test_explain_that_is_not_a_locked_local_route_stops_before_any_chat(decision: Any) -> None:
    transport = harness(explain=Response(200, {}, json.dumps(decision).encode()))
    with pytest.raises(ModelError) as err:
        Client(HARNESS, transport).chat("s", "u")
    assert err.value.kind == "route"
    assert len(transport.calls) == 1


@pytest.mark.parametrize(
    "answer, kind",
    [
        (ConnectionRefusedError("down"), "offline"),
        (TimeoutError("slow"), "offline"),
        (Response(404, {}, b"not found"), "route"),
        (Response(200, {}, b"<html>"), "route"),
    ],
)
def test_explain_failures_fail_closed(answer: Any, kind: str) -> None:
    transport = harness(explain=answer)
    with pytest.raises(ModelError) as err:
        Client(HARNESS, transport).chat("s", "u")
    assert err.value.kind == kind
    assert len(transport.calls) == 1


@pytest.mark.parametrize("backend", [None, "grok", "openai"])
def test_a_chat_answer_not_from_the_local_backend_is_not_used(backend: str | None) -> None:
    headers = {"x-harness-backend": backend} if backend else {}
    transport = harness(chat=Response(200, headers, chat_body('{"goal": "x"}')))
    with pytest.raises(ModelError) as err:
        Client(HARNESS, transport).chat("s", "u")
    assert err.value.kind == "route"


# --- openai profile ----------------------------------------------------------------------------


def test_openai_profile_sends_no_extra_headers_and_no_explain() -> None:
    transport = FakeTransport({"/v1/chat/completions": Response(200, {}, chat_body("hello"))})
    assert Client(OLLAMA, transport).chat("s", "u") == "hello"
    ((method, url, headers, body),) = transport.calls
    assert (method, url) == ("POST", "http://localhost:11434/v1/chat/completions")
    assert set(headers) == {"content-type", "accept"}
    assert body["model"] == "tiny-model:1b"
    assert body["stream"] is False


@pytest.mark.parametrize(
    "answer, kind",
    [
        (Response(500, {}, b"boom"), "error"),
        (Response(200, {}, b"not json"), "bad-answer"),
        (Response(200, {}, b'{"choices": []}'), "bad-answer"),
        (OSError("refused"), "offline"),
    ],
)
def test_openai_profile_errors(answer: Any, kind: str) -> None:
    transport = FakeTransport({"/v1/chat/completions": answer})
    with pytest.raises(ModelError) as err:
        Client(OLLAMA, transport).chat("s", "u")
    assert err.value.kind == kind


# --- discovery ---------------------------------------------------------------------------------


def models(*ids: str) -> Callable[[], Response]:
    return lambda: Response(200, {}, json.dumps({"data": [{"id": i} for i in ids]}).encode())


def test_discover_lists_servers_on_loopback_ports_only() -> None:
    transport = FakeTransport(
        {
            "127.0.0.1:11434/v1/models": models("tiny-model:1b", "other-model:3b"),
            "127.0.0.1:11500/v1/models": models("llm-harness/local-only", "llm-harness/auto"),
        }
    )
    found = model.discover(transport)
    assert [(f.port, f.label, f.profile) for f in found] == [
        (11434, "Ollama", "openai"),
        (11500, "llm-harness", "llm-harness"),
    ]
    assert found[0].models == ("tiny-model:1b", "other-model:3b")
    assert all(c[0] == "GET" and c[1].startswith("http://127.0.0.1:") for c in transport.calls)
    assert len(transport.calls) == len(model.DISCOVERY)


def test_discover_finds_nothing_when_nothing_answers() -> None:
    assert model.discover(FakeTransport({})) == []
