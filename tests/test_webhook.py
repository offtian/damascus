"""The webhook server over a real loopback socket, with the handler replaced by a recorder."""

import hashlib
import hmac
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any

import pytest

from damascus import settings, webhook

SECRET = b"s3cret"
LIMIT = 1000


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail = False

    def __call__(self, event: str, payload: dict[str, Any]) -> None:
        if self.fail:
            raise RuntimeError("the database is down")
        self.calls.append((event, payload))


@pytest.fixture
def recorder() -> Recorder:
    return Recorder()


@pytest.fixture
def url(recorder: Recorder) -> Iterator[str]:
    server = webhook.make_server("127.0.0.1", 0, SECRET, LIMIT, recorder)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host, port = server.server_address[:2]
    yield f"http://{host}:{port}{webhook.PATH}"
    server.shutdown()
    server.server_close()


def signed(body: bytes, secret: bytes = SECRET) -> str:
    return "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()


def send(
    url: str,
    body: bytes,
    *,
    method: str = "POST",
    signature: str | None = "",
    event: str | None = "pull_request",
) -> int:
    headers: dict[str, str] = {}
    if signature is not None:
        headers["X-Hub-Signature-256"] = signature or signed(body)
    if event is not None:
        headers["X-GitHub-Event"] = event
    request = urllib.request.Request(url, data=body or None, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def test_a_good_delivery_is_handled_once(url: str, recorder: Recorder) -> None:
    body = json.dumps({"action": "opened"}).encode()
    assert send(url, body) == 204
    assert recorder.calls == [("pull_request", {"action": "opened"})]


def test_a_bad_signature_is_refused_and_nothing_is_parsed(url: str, recorder: Recorder) -> None:
    body = b"not json at all"
    assert send(url, body, signature=signed(body, b"other")) == 401
    assert send(url, body, signature=None) == 401
    assert recorder.calls == []


def test_a_body_over_the_limit_is_refused_unread(url: str, recorder: Recorder) -> None:
    body = json.dumps({"pad": "x" * LIMIT}).encode()
    assert send(url, body) == 413
    assert recorder.calls == []


def test_a_body_that_never_arrives_is_not_waited_for(url: str, recorder: Recorder) -> None:
    host, port = url.removeprefix("http://").split("/")[0].split(":")
    declared = len(b'{"a": 1}') + 100  # promises more than it sends
    with socket.create_connection((host, int(port)), timeout=5) as sock:
        sock.sendall(
            f"POST {webhook.PATH} HTTP/1.1\r\nContent-Length: {declared}\r\n"
            f"X-GitHub-Event: ping\r\n\r\n".encode()
            + b'{"a": 1}'
        )
        sock.shutdown(socket.SHUT_WR)  # the client gives up; the server must not call deliver
        assert sock.recv(100).startswith(b"HTTP/1.0 400")
    assert recorder.calls == []


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE", "PATCH", "HEAD"])
def test_only_post_is_allowed(url: str, recorder: Recorder, method: str) -> None:
    assert send(url, b"", method=method) == 405
    assert recorder.calls == []


def test_another_path_is_not_found(url: str, recorder: Recorder) -> None:
    other = url.removesuffix(webhook.PATH) + "/elsewhere"
    assert send(other, b"{}") == 404
    assert recorder.calls == []


def test_chunked_and_unlengthed_bodies_are_refused(url: str, recorder: Recorder) -> None:
    host, port = url.removeprefix("http://").split("/")[0].split(":")
    for header in ("Transfer-Encoding: chunked", "Content-Length: -5", "Content-Length: "):
        with socket.create_connection((host, int(port)), timeout=5) as sock:
            sock.sendall(f"POST {webhook.PATH} HTTP/1.1\r\n{header}\r\n\r\n".encode())
            assert sock.recv(100).startswith(b"HTTP/1.0 411")
    assert recorder.calls == []


def test_a_signed_body_that_is_not_an_object_is_refused(url: str, recorder: Recorder) -> None:
    assert send(url, b"[1, 2]") == 400
    assert send(url, b"{broken") == 400
    assert send(url, b"{}", event=None) == 400
    assert recorder.calls == []


def test_a_handler_failure_is_a_server_error(url: str, recorder: Recorder) -> None:
    recorder.fail = True
    assert send(url, b"{}") == 500


def test_a_receiver_without_a_secret_cannot_be_made(recorder: Recorder) -> None:
    with pytest.raises(ValueError, match="secret"):
        webhook.make_server("127.0.0.1", 0, b"", LIMIT, recorder)


def test_it_is_off_and_on_the_loopback_address_by_default() -> None:
    assert settings.Settings().webhook_host == "127.0.0.1"
    assert settings.Settings().webhook_enabled is False


def connect(url: str) -> socket.socket:
    host, port = url.removeprefix("http://").split("/")[0].split(":")
    return socket.create_connection((host, int(port)), timeout=10)


def request_line(extra: str) -> bytes:
    return f"POST {webhook.PATH} HTTP/1.1\r\n{extra}".encode()


def test_odd_headers_get_an_answer_not_a_crash(url: str, recorder: Recorder) -> None:
    with connect(url) as sock:
        sock.sendall(
            request_line("Content-Length: 7\r\nX-GitHub-Event: ping\r\n")
            + b"X-Hub-Signature-256: sha256=\xe9\xe9\r\n\r\n"
            + b'{"a":1}'
        )
        assert sock.recv(100).startswith(b"HTTP/1.0 401")
    with connect(url) as sock:
        sock.sendall(request_line(f"Content-Length: {'9' * 5000}\r\n\r\n"))
        assert sock.recv(100).startswith(b"HTTP/1.0 413")
    assert recorder.calls == []


def test_a_client_that_trickles_bytes_is_dropped(
    url: str, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(webhook, "READ_DEADLINE_SECONDS", 0.5)
    with connect(url) as sock:
        sock.sendall(f"POST {webhook.PATH} HTTP/1.1\r\n".encode())
        for _ in range(20):  # each read is well inside the per-read timeout
            time.sleep(0.1)
            try:
                sock.sendall(b"X-A: b\r\n")
            except OSError:
                break
        else:
            pytest.fail("the server kept a client that never finished its request")
    assert recorder.calls == []


def test_connections_over_the_cap_are_closed(
    recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(webhook, "MAX_CONNECTIONS", 2)
    server = webhook.make_server("127.0.0.1", 0, SECRET, LIMIT, recorder)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = (str(server.server_address[0]), int(server.server_address[1]))
    try:
        held = [socket.create_connection(address, timeout=5) for _ in range(2)]
        for sock in held:
            sock.sendall(b"POST /github HTTP/1.1\r\n")  # started, never finished
        time.sleep(0.3)
        with socket.create_connection(address, timeout=5) as third:
            assert third.recv(10) == b""  # closed without an answer
        for sock in held:
            sock.close()
    finally:
        server.shutdown()
        server.server_close()
