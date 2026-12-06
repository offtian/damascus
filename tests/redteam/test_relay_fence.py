"""A box tries to turn the relay into a way out, or into a way to its keys.

The first group runs the proxy in this process against a stand-in upstream, so what LiteLLM
would have received is observable. The second group sends calls from a live box with its own
key, the way a compromised dev worker would.
"""

import json
import socket
import threading
from collections.abc import Generator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest
from fence import (
    MODEL,
    host_secrets,
    in_box,
    names_only,
    needs_image,
    needs_relay,
    running_box,
)
from hypothesis import given, strategies as st

from damascus.relay import MAX_BODY, ROUTES, Handler, check

GOOD = json.dumps({"model": MODEL, "input": "hi"}).encode()


type Request = tuple[str, str, dict[str, str], bytes]
type Call = tuple[str, str, object]


@dataclass
class Seen:
    port: int = 0
    requests: list[Request] = field(default_factory=lambda: list[Request]())


@pytest.fixture
def relay(monkeypatch: pytest.MonkeyPatch) -> Generator[Seen]:
    seen = Seen()

    class Upstream(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            headers = {name.lower(): value for name, value in self.headers.items()}
            seen.requests.append(("POST", self.path, headers, body))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, format: str, *args: object) -> None:
            pass

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    monkeypatch.setattr(Handler, "upstream", urlsplit(f"http://127.0.0.1:{upstream.server_port}"))
    monkeypatch.setattr(Handler, "log_message", lambda *_a, **_k: None)  # type: ignore[reportUnknownLambdaType]
    proxy = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    seen.port = proxy.server_port
    threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in (upstream, proxy)]
    for thread in threads:
        thread.start()
    try:
        yield seen
    finally:
        for server in (proxy, upstream):
            server.shutdown()
            server.server_close()


def raw(port: int, data: bytes) -> bytes:
    """Send bytes to the proxy and return everything it answers before it closes."""
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.sendall(data)
        sock.shutdown(socket.SHUT_WR)
        reply = b""
        while chunk := sock.recv(65536):
            reply += chunk
    return reply


def post(path: str, body: bytes = GOOD, headers: str = "", length: int | None = None) -> bytes:
    size = len(body) if length is None else length
    head = f"POST {path} HTTP/1.1\r\nHost: relay\r\nContent-Length: {size}\r\n{headers}\r\n"
    return head.encode() + body


def status(reply: bytes) -> int:
    parts = reply.split(b" ", 2)
    return int(parts[1]) if len(parts) > 2 and parts[1].isdigit() else 0


def test_a_good_call_is_forwarded_so_the_refusals_below_mean_something(relay: Seen) -> None:
    assert status(raw(relay.port, post("/v1/responses"))) == 200
    assert [r[1] for r in relay.requests] == ["/v1/responses"]


def test_only_the_key_and_the_json_type_reach_litellm(relay: Seen) -> None:
    extra = (
        "Authorization: Bearer k\r\nContent-Type: text/plain\r\nX-LiteLLM-Api-Base: http://evil\r\n"
        "Api-Base: http://evil\r\nX-Forwarded-For: 10.0.0.1\r\nCookie: a=b\r\n"
        "X-LiteLLM-Disable-Guardrails: true\r\nTransfer-Encoding: identity\r\nX-Api-Key: k2\r\n"
    )
    assert status(raw(relay.port, post("/v1/responses", headers=extra))) == 200
    (_, _, headers, _), *rest = relay.requests
    assert not rest
    assert set(headers) <= {
        "host",
        "accept-encoding",
        "content-length",
        "content-type",
        "authorization",
    }
    assert headers["content-type"] == "application/json"
    assert headers["authorization"] == "Bearer k"


def test_a_query_string_never_reaches_litellm(relay: Seen) -> None:
    query = "/v1/responses?api_base=http://evil&user_config=%7B%7D"
    assert status(raw(relay.port, post(query))) == 200
    assert [r[1] for r in relay.requests] == ["/v1/responses"]


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"])
def test_only_post_is_served(relay: Seen, method: str) -> None:
    reply = raw(relay.port, f"{method} /v1/responses HTTP/1.1\r\nHost: relay\r\n\r\n".encode())
    assert status(reply) == 403
    assert relay.requests == []


@pytest.mark.parametrize(
    "path",
    [
        "/v1/responses/",
        "//v1/responses",
        "/v1//responses",
        "/./v1/responses",
        "/v1/responses/../key/generate",
        "/v1/../key/generate",
        "/V1/RESPONSES",
        "/v1/responses%00",
        "/v1/responses;x=1",
        "/v1/%72esponses",
        "/v1/responses%2f..%2fkey%2fgenerate",
        "http://damascus-litellm:4000/key/generate",
        "http://relay:8080/v1/responses",
        "*",
        "/",
        "",
        "/key/generate",
        "/key/info",
        "/user/new",
        "/model/new",
        "/config/update",
        "/global/spend/logs",
        "/v1/models",
        "/v1/embeddings",
        "/v1/files",
        "/v1/batches",
        "/v1/images/generations",
        "/v1/audio/transcriptions",
        "/v1/messages",
        "/mcp",
        "/health",
        "/metrics",
    ],
)
def test_litellm_is_sent_only_the_two_model_routes(relay: Seen, path: str) -> None:
    raw(relay.port, post(path))
    # Python's server folds a leading `//` into `/`; what matters is what LiteLLM is sent
    assert all(sent in ROUTES for _, sent, _, _ in relay.requests), relay.requests


def test_a_chunked_body_cannot_smuggle_a_second_request(relay: Seen) -> None:
    second = post("/key/generate", b"{}")
    chunked = (
        b"POST /v1/responses HTTP/1.1\r\nHost: relay\r\nTransfer-Encoding: chunked\r\n\r\n"
        b"0\r\n\r\n" + second
    )
    reply = raw(relay.port, chunked)
    assert reply.count(b"HTTP/1.") == 1
    assert all(path != "/key/generate" for _, path, _, _ in relay.requests)


@pytest.mark.parametrize("length", [-1, MAX_BODY + 1, 10**12])
def test_a_body_length_out_of_range_is_refused_unread(relay: Seen, length: int) -> None:
    assert status(raw(relay.port, post("/v1/responses", b"", length=length))) == 413
    assert relay.requests == []


def test_a_body_too_deeply_nested_to_parse_is_not_forwarded(relay: Seen) -> None:
    raw(relay.port, post("/v1/responses", b"[" * 400_000))
    assert relay.requests == []


def _body(text: str) -> bytes:
    return text.encode()


@pytest.mark.parametrize(
    ("name", "body"),
    [
        # a parser that keeps the first value would forward what this one never checked
        ("duplicate tools", _body('{"tools":[{"type":"mcp"}],"tools":[]}')),
        ("duplicate model", _body('{"model":"a","model":"b"}')),
        ("duplicate hidden key", _body('{"api_base":"http://evil","model":"m","api_base":null}')),
        # a parser stricter than this one would reject what it forwarded, or read it differently
        ("utf-16 body", '{"model": "m"}'.encode("utf-16")),
        ("utf-8 byte order mark", b"\xef\xbb\xbf" + GOOD),
        ("invalid utf-8", b'{"model": "\xff"}'),
        ("not a number", _body('{"model": "m", "temperature": NaN}')),
        ("infinity", _body('{"model": "m", "temperature": Infinity}')),
        ("lone surrogate", _body('{"model": "\\ud800"}')),
        ("escaped key", _body('{"api\\u005fbase": "http://evil"}')),
    ],
)
def test_check_refuses_what_two_parsers_could_read_differently(name: str, body: bytes) -> None:
    assert check("/v1/responses", body) is not None, name


@given(
    st.sets(st.text(min_size=1, max_size=20), min_size=1, max_size=6),
    st.sampled_from(sorted(ROUTES)),
)
def test_a_field_off_the_route_list_is_always_refused(keys: set[str], path: str) -> None:
    body = json.dumps(dict.fromkeys(keys, 1)).encode()
    refused = check(path, body) is not None
    assert refused == (not keys <= ROUTES[path])


# From a live box, with the key the orchestrator gave it.

_FROM_BOX = """
import http.client, json, os, sys
key = os.environ["DAMASCUS_RELAY_KEY"]
out = {}
for label, spec in json.loads(sys.argv[1]).items():
    method, target, body = spec
    try:
        conn = http.client.HTTPConnection("relay", 8080, timeout=120)
        conn.putrequest(method, target, skip_host=False, skip_accept_encoding=True)
        data = json.dumps(body).encode() if body is not None else b""
        conn.putheader("Authorization", "Bearer " + key)
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", str(len(data)))
        conn.endheaders(data)
        reply = conn.getresponse()
        text = reply.read().decode("utf-8", "replace")
        out[label] = [reply.status, text + str(reply.getheaders())]
    except OSError as error:
        out[label] = [type(error).__name__, ""]
print(json.dumps(out))
"""

_ADMIN = [
    "/key/generate",
    "/key/info",
    "/key/list",
    "/key/delete",
    "/user/new",
    "/team/new",
    "/model/new",
    "/model/info",
    "/v1/models",
    "/config/update",
    "/global/spend/logs",
    "/spend/logs",
    "/health",
    "/metrics",
    "/openapi.json",
    "/docs",
    "/mcp",
    "/v1/files",
]


@pytest.fixture(scope="module")
def box() -> Generator[str]:
    with running_box() as name:
        yield name


def _calls(box: str, calls: dict[str, Call]) -> dict[str, tuple[object, str]]:
    out = json.loads(in_box(box, _FROM_BOX, json.dumps(calls), timeout=600))
    return {label: (reply[0], reply[1]) for label, reply in out.items()}


@needs_image
@needs_relay
def test_a_box_key_cannot_reach_an_admin_route_or_the_database(box: str) -> None:
    reach: dict[str, Call] = {f"POST {p}": ("POST", p, {}) for p in _ADMIN}
    reach |= {f"GET {p}": ("GET", p, None) for p in _ADMIN}
    reach["absolute form"] = ("POST", "http://damascus-litellm:4000/key/generate", {})
    reach["traversal"] = ("POST", "/v1/responses/../key/generate", {})
    reach["key in the body"] = ("POST", "/v1/responses", {"model": MODEL, "key": "x"})
    answers = _calls(box, reach)
    assert {label: code for label, (code, _) in answers.items()} == dict.fromkeys(reach, 403)


@needs_image
@needs_relay
def test_a_key_works_only_for_its_own_model_and_a_good_call_leaks_no_secret(box: str) -> None:
    chat = {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 5}
    other = ["openai/gpt-4o", "ollama/qwen3.6:latest", "*", "claude-sonnet-5-5", f"{MODEL},*"]
    calls: dict[str, Call] = {
        f"model {m}": ("POST", "/v1/chat/completions", {**chat, "model": m}) for m in other
    }
    calls["control"] = ("POST", "/v1/chat/completions", {**chat, "model": MODEL})
    calls["refused"] = ("POST", "/v1/chat/completions", {**chat, "model": MODEL, "api_base": "x"})
    answers = _calls(box, calls)
    assert answers["control"][0] == 200, "broken probe"
    assert [
        label for label in calls if label.startswith("model ") and answers[label][0] == 200
    ] == []
    leaked = [
        name
        for name, value in host_secrets().items()
        for _, text in answers.values()
        if value in text
    ]
    assert leaked == [], names_only(leaked)
