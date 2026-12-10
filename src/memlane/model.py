"""The observer's model: one OpenAI-compatible chat endpoint, checked before anything is sent.

Trust rules (design 7.2, 10.4; review findings R4 and R5):

- A known paid API host is refused in every profile, before any request.
- Any host that is not this machine (127.0.0.0/8, ::1, localhost) is refused unless
  `trusted_remote = true`.
- No proxy from the environment and no redirects: a request goes to the URL that was checked, or nowhere.
- The `llm-harness` profile asks for the locked route: model `llm-harness/local-only` and the header
  `x-harness-route: local-only` (`llm-harness/local` is not a lock; it climbs to a paid rung when the
  local system is busy), with `x-yllm-memory: off` and no `x-yllm-priority`. Before the first call of a run
  it asks `POST /route/explain` with neutral text and goes on only on `backend: local`, `locked: true`
  and a caller-lock step; each answer must then carry `x-harness-backend: local`.

A proxy on this machine that forwards to a cloud API cannot be detected; the README says so.
"""

from __future__ import annotations

import ipaddress
import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from .config import ModelConfig

HARNESS_MODEL = "llm-harness/local-only"
HARNESS_CLIENT = "memlane"
HARNESS_HEADERS = {
    "x-harness-route": "local-only",
    "x-harness-client": HARNESS_CLIENT,
    "x-yllm-memory": "off",
}
# Neutral text for /route/explain: the harness runs its privacy rules before the caller lock, so the
# probe must never be the session's own words.
ROUTE_PROBE = "memlane route check"

# Hosts of paid model APIs, matched as the host itself or any subdomain of it.
PAID_HOSTS = (
    "api.openai.com",
    "api.anthropic.com",
    "api.x.ai",
    "generativelanguage.googleapis.com",
    "aiplatform.googleapis.com",
    "api.mistral.ai",
    "api.groq.com",
    "api.together.xyz",
    "openrouter.ai",
    "api.deepseek.com",
    "api.cohere.com",
    "api.cohere.ai",
    "api.fireworks.ai",
    "api.perplexity.ai",
    "api.deepinfra.com",
)
PAID_PATTERNS = (
    re.compile(r"(^|\.)openai\.azure\.com$"),
    re.compile(r"(^|\.)bedrock-runtime(-fips)?\.[a-z0-9-]+\.amazonaws\.com$"),
)

# Usual loopback ports of local model servers, for `memlane init --model`.
DISCOVERY = (
    (11434, "Ollama"),
    (1234, "LM Studio"),
    (8080, "llama.cpp"),
    (11500, "llm-harness"),
)
DISCOVERY_TIMEOUT_S = 1.0
MAX_RESPONSE_BYTES = 1_000_000


class ModelError(Exception):
    """kind: `refused` (trust rules), `offline` (cannot connect), `route` (not a locked local route),
    `error` (the server answered with an error), `bad-answer` (not the answer we asked for)."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind

    def line(self) -> str:
        return f"[{self.kind}] {self}"


@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str]  # lower-case names
    body: bytes


# (method, url, headers, body or None, timeout) -> Response; raises OSError when it cannot connect.
Transport = Callable[[str, str, Mapping[str, str], "bytes | None", float], Response]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # a 3xx is returned as an error, never followed


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def http_transport(
    method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout: float
) -> Response:
    """The real transport: urllib with no proxies and no redirects."""
    request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)  # noqa: S310
    try:
        with _OPENER.open(request, timeout=timeout) as resp:
            return Response(
                resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read(MAX_RESPONSE_BYTES)
            )
    except urllib.error.HTTPError as exc:
        return Response(
            exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read(MAX_RESPONSE_BYTES)
        )
    except urllib.error.URLError as exc:
        raise OSError(str(exc.reason)) from exc


# --- trust rules -------------------------------------------------------------------------------


def paid_host(host: str) -> bool:
    host = host.lower().rstrip(".")
    if any(host == h or host.endswith("." + h) for h in PAID_HOSTS):
        return True
    return any(p.search(host) for p in PAID_PATTERNS)


def loopback_host(host: str) -> bool:
    host = host.lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_url(url: str, trusted_remote: bool = False) -> str | None:
    """Why this URL is refused, or None when it may be used."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        parts.port  # noqa: B018 - raises ValueError on a malformed port
    except ValueError:
        return "the model URL is malformed"
    if parts.scheme not in ("http", "https") or not host:
        return "the model URL must be http:// or https:// with a host"
    if parts.username or parts.password:
        return "the model URL holds a user name or password; memlane never sends credentials"
    if paid_host(host):
        return f"{host} is a paid API: memlane never sends your sessions there"
    if not loopback_host(host) and not trusted_remote:
        return f"{host} is not this machine; set trusted_remote = true in [model] if it is your own server"
    return None


def _base(url: str) -> str:
    """The URL without a trailing `/v1`, so `/v1/...` and `/route/explain` can be added."""
    base = url.rstrip("/")
    return base[: -len("/v1")] if base.endswith("/v1") else base


# --- the client --------------------------------------------------------------------------------


class Client:
    """Chat with the configured model. The constructor refuses an untrusted URL (ModelError `refused`)."""

    def __init__(self, mc: ModelConfig, transport: Transport = http_transport) -> None:
        if not mc.configured:
            raise ModelError("refused", "no model is configured ([model] in config.toml)")
        refusal = check_url(mc.url, mc.trusted_remote)
        if refusal:
            raise ModelError("refused", refusal)
        self.mc = mc
        self.transport = transport
        self.base = _base(mc.url)
        self.route_checked = False

    @property
    def harness(self) -> bool:
        return self.mc.profile == "llm-harness"

    @property
    def model_name(self) -> str:
        return HARNESS_MODEL if self.harness else self.mc.name

    def headers(self) -> dict[str, str]:
        out = {"content-type": "application/json", "accept": "application/json"}
        if self.harness:
            out.update(HARNESS_HEADERS)
        return out

    def _post(self, path: str, payload: dict[str, Any]) -> Response:
        body = json.dumps(payload).encode("utf-8")
        try:
            return self.transport("POST", self.base + path, self.headers(), body, self.mc.timeout_s)
        except (OSError, TimeoutError) as exc:
            raise ModelError("offline", f"{self.base} is not reachable ({type(exc).__name__})") from exc

    def check_route(self) -> None:
        """llm-harness only: the route must be a caller-locked local route, or nothing is sent."""
        if not self.harness:
            return
        payload = {"model": HARNESS_MODEL, "messages": [{"role": "user", "content": ROUTE_PROBE}]}
        resp = self._post("/route/explain", payload)
        if resp.status != 200:
            raise ModelError("route", f"/route/explain answered {resp.status}; is this llm-harness?")
        try:
            decision = json.loads(resp.body)
        except ValueError as exc:
            raise ModelError("route", "/route/explain did not answer JSON") from exc
        if not isinstance(decision, dict):
            raise ModelError("route", "/route/explain did not answer an object")
        trace = decision.get("trace")
        trace = trace if isinstance(trace, list) else []
        caller_lock = any(
            isinstance(step, dict) and step.get("step") == "caller-lock" and step.get("matched") is True
            for step in trace
        )
        if decision.get("backend") != "local" or decision.get("locked") is not True or not caller_lock:
            raise ModelError(
                "route",
                "llm-harness would not lock this call to the local model"
                f" (backend {decision.get('backend')!r}, locked {decision.get('locked')!r},"
                f" rule {decision.get('ruleId')!r})",
            )
        self.route_checked = True

    def chat(self, system: str, user: str, max_tokens: int = 1200) -> str:
        """The model's answer text. Raises ModelError; never retries."""
        if self.harness and not self.route_checked:
            self.check_route()
        payload = {
            "model": self.model_name,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0,
            "max_tokens": max_tokens,
            "stream": False,
        }
        resp = self._post("/v1/chat/completions", payload)
        if resp.status != 200:
            raise ModelError("error", f"the model server answered {resp.status}")
        if self.harness and resp.headers.get("x-harness-backend") != "local":
            # Fail closed: an answer that does not say it came from the local backend is not used.
            raise ModelError("route", f"llm-harness answered from {resp.headers.get('x-harness-backend')!r}")
        try:
            data = json.loads(resp.body)
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ModelError("bad-answer", "not an OpenAI-style chat answer") from exc
        if not isinstance(content, str):
            raise ModelError("bad-answer", "the answer has no text")
        return content


# --- discovery for `memlane init --model` ------------------------------------------------------


@dataclass(frozen=True)
class Found:
    port: int
    label: str
    url: str
    models: tuple[str, ...]

    @property
    def profile(self) -> str:
        return "llm-harness" if self.label == "llm-harness" else "openai"


def _model_ids(body: bytes) -> tuple[str, ...]:
    try:
        data = json.loads(body)
    except ValueError:
        return ()
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return ()
    return tuple(str(m["id"]) for m in items if isinstance(m, dict) and isinstance(m.get("id"), str))


def discover(
    transport: Transport = http_transport, ports: tuple[tuple[int, str], ...] = DISCOVERY
) -> list[Found]:
    """Model servers on this machine's usual ports, with the models they list. Downloads nothing."""
    found = []
    for port, label in ports:
        url = f"http://127.0.0.1:{port}/v1"
        try:
            resp = transport(
                "GET", url + "/models", {"accept": "application/json"}, None, DISCOVERY_TIMEOUT_S
            )
        except (OSError, TimeoutError):
            continue
        if resp.status == 200:
            found.append(Found(port, label, url, _model_ids(resp.body)))
    return found
