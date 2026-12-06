import json
import os
import subprocess
import time
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from damascus.relay import check, mint_key

MODEL = "qwen3.6:latest"


def _body(**fields: object) -> bytes:
    return json.dumps(fields).encode()


def test_check_allows_plain_model_calls() -> None:
    tool: dict[str, object] = {"type": "function", "name": "read_file", "parameters": {}}
    assert check("/v1/responses", _body(model=MODEL, input="hi", tools=[tool])) is None
    assert check("/v1/chat/completions", _body(model=MODEL, messages=[], stream=True)) is None


@pytest.mark.parametrize(
    ("path", "body", "reason"),
    [
        ("/key/generate", _body(), "route not allowed: /key/generate"),
        ("/v1/models", _body(), "route not allowed: /v1/models"),
        ("/v1/responses", b"not json", "body is not JSON"),
        ("/v1/responses", b"[]", "body is not a JSON object"),
        ("/v1/responses", _body(model=MODEL, api_base="http://x"), "fields not allowed: api_base"),
        ("/v1/chat/completions", _body(user_config={}), "fields not allowed: user_config"),
        (
            "/v1/responses",
            _body(metadata={}, api_key="k"),
            "fields not allowed: api_key, metadata",
        ),
        (
            "/v1/responses",
            _body(tools=[{"type": "web_search"}]),
            "only function tools are allowed",
        ),
        ("/v1/responses", _body(tools=[{"type": "mcp"}]), "only function tools are allowed"),
        ("/v1/responses", _body(tools={}), "tools is not a list"),
    ],
)
def test_check_refuses(path: str, body: bytes, reason: str) -> None:
    assert check(path, body) == reason


SECRETS = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "damascus/relay.env"


def _relay_up() -> bool:
    try:
        urllib.request.urlopen("http://127.0.0.1:4000/health/liveliness", timeout=2)
    except OSError:
        return False
    return SECRETS.exists()


relay = pytest.mark.skipif(not _relay_up(), reason="relay not running (scripts/relay.sh up)")

# Runs in a box on the internal network; prints one status line per request.
_PROBE = """
import json, sys, urllib.error, urllib.request
key, *calls = sys.argv[1:]
for call in calls:
    path, body = call.split(" ", 1)
    request = urllib.request.Request(
        path, body.encode(), {"Content-Type": "application/json", "Authorization": "Bearer " + key}
    )
    try:
        with urllib.request.urlopen(request, timeout=300) as reply:
            print(reply.status)
    except urllib.error.HTTPError as error:
        print(error.code)
    except OSError as error:
        print(type(error).__name__)
"""


def _from_box(key: str, *calls: tuple[str, Mapping[str, object]]) -> list[str]:
    args = [f"{url} {json.dumps(body)}" for url, body in calls]
    out = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network",
            "damascus-box",
            "damascus-spike-box",
            "python",
            "-",
            key,
            *args,
        ],
        input=_PROBE,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return out.split()


def _key(seconds: int = 600, budget: float = 1.0, models: Sequence[str] = (MODEL,)) -> str:
    for line in SECRETS.read_text().splitlines():
        name, _, value = line.partition("=")
        os.environ.setdefault(name, value)
    return mint_key(seconds, budget, models)


RELAY = "http://relay:8080"
CHAT: dict[str, object] = {
    "model": MODEL,
    "messages": [{"role": "user", "content": "hi"}],
    "max_tokens": 5,
}


@relay
def test_box_reaches_models_only_through_the_proxy() -> None:
    responses: dict[str, object] = {"model": MODEL, "input": "hi", "max_output_tokens": 20}
    assert _from_box(
        _key(),
        (f"{RELAY}/v1/chat/completions", CHAT),
        (f"{RELAY}/v1/responses", responses),
        (f"{RELAY}/v1/chat/completions", {**CHAT, "api_base": "http://example.com"}),
        (f"{RELAY}/v1/responses", {**responses, "tools": [{"type": "web_search"}]}),
        (f"{RELAY}/key/generate", {}),
        ("http://damascus-litellm:4000/key/generate", {}),
        ("http://damascus-relay-db:5432/", {}),
    ) == ["200", "200", "403", "403", "403", "URLError", "URLError"]


@relay
def test_expired_key_is_refused() -> None:
    key = _key(seconds=1)
    time.sleep(3)
    assert _from_box(key, (f"{RELAY}/v1/chat/completions", CHAT)) == ["401"]


@relay
def test_spend_past_the_budget_is_refused() -> None:
    priced: dict[str, object] = {**CHAT, "model": "budget-probe"}  # local, at a notional price
    key = _key(budget=0.001, models=["budget-probe"])
    call = (f"{RELAY}/v1/chat/completions", priced)
    assert _from_box(key, call) == ["200"]
    for _ in range(30):  # spend is recorded after the reply, so poll for the refusal
        if _from_box(key, call) == ["422"]:
            return
        time.sleep(1)
    pytest.fail("spend past the budget was still served after 30 s")


@relay
def test_key_only_reaches_its_models() -> None:
    other: dict[str, object] = {**CHAT, "model": "budget-probe"}
    # the proxy passes this body, so the 403 is LiteLLM refusing the model
    assert _from_box(_key(), (f"{RELAY}/v1/chat/completions", other)) == ["403"]


_STREAM = """
import sys, urllib.request
url, body, key = sys.argv[1:]
headers = {"Content-Type": "application/json", "Authorization": "Bearer " + key}
with urllib.request.urlopen(urllib.request.Request(url, body.encode(), headers), timeout=300) as r:
    print(r.read().decode())
"""


@relay
def test_streamed_replies_pass_through() -> None:
    body = json.dumps({**CHAT, "stream": True})
    out = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network",
            "damascus-box",
            "damascus-spike-box",
            "python",
            "-",
            f"{RELAY}/v1/chat/completions",
            body,
            _key(),
        ],
        input=_STREAM,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.count("data: ") > 1
    assert "[DONE]" in out
