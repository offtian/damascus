"""The server for GitHub webhook deliveries, from the standard library.

It is off unless the settings turn it on, and it listens on the loopback address unless they name
another: a Mac behind a router has no address GitHub can reach, so receiving deliveries needs a
tunnel that the owner sets up outside this code. Until then `github_events.reconcile`, run on a
timer, finds the same facts by polling.

A request is checked in this order, and each check runs before any later work: the method is POST,
the path is `/github`, the body length is declared and within the limit (a larger body is refused
unread), the body is read in full, its signature matches the secret, and only then is it parsed.
`deliver` is called once per accepted request; the reply is sent after it returns, so a delivery
that failed is answered with 500 and GitHub's redelivery, or the next reconcile, picks it up.
"""

import contextlib
import json
import logging
import socket
import threading
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from damascus.github_events import verify_signature

log = logging.getLogger(__name__)

PATH = "/github"
READ_TIMEOUT_SECONDS = 10  # one read that stalls drops the client
READ_DEADLINE_SECONDS = 30  # a client that trickles bytes is dropped when the request is not in
MAX_CONNECTIONS = 16  # open at once; one more is closed unanswered
MAX_DIGITS = 12  # of a declared length; more is refused before it is turned into a number

type Deliver = Callable[[str, dict[str, Any]], object]  # event name, payload; raises on failure


def make_server(
    host: str, port: int, secret: bytes, max_bytes: int, deliver: Deliver
) -> ThreadingHTTPServer:
    """A server bound to host:port that is not yet serving; call `serve_forever` on a thread."""
    if not secret:
        # An empty secret makes every signature computable by anyone.
        raise ValueError("a webhook receiver needs a secret")

    class Handler(BaseHTTPRequestHandler):
        timeout = READ_TIMEOUT_SECONDS
        deadline: threading.Timer | None = None

        def handle(self) -> None:
            self.deadline = threading.Timer(READ_DEADLINE_SECONDS, self.drop)
            self.deadline.start()
            try:
                super().handle()
            finally:
                self.deadline.cancel()

        def drop(self) -> None:
            with contextlib.suppress(OSError):
                self.connection.shutdown(socket.SHUT_RDWR)

        def log_message(self, format: str, *args: Any) -> None:
            log.debug("webhook: " + format, *args)

        def reply(self, status: HTTPStatus) -> None:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def refuse_method(self) -> None:
            self.send_response(HTTPStatus.METHOD_NOT_ALLOWED)
            self.send_header("Allow", "POST")
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = refuse_method

        def do_POST(self) -> None:
            if self.path != PATH:
                return self.reply(HTTPStatus.NOT_FOUND)
            declared = self.headers.get("Content-Length", "")
            if self.headers.get("Transfer-Encoding") or not (
                declared.isascii() and declared.isdigit()
            ):
                return self.reply(HTTPStatus.LENGTH_REQUIRED)
            if len(declared) > MAX_DIGITS or int(declared) > max_bytes:
                return self.reply(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            body = self.rfile.read(int(declared))
            if self.deadline is not None:
                self.deadline.cancel()  # the deadline is for reading; handling may take longer
            if len(body) < int(declared):
                return self.reply(HTTPStatus.BAD_REQUEST)
            if not verify_signature(secret, body, self.headers.get("X-Hub-Signature-256")):
                log.warning("webhook: a delivery with a bad signature was refused")
                return self.reply(HTTPStatus.UNAUTHORIZED)
            event = self.headers.get("X-GitHub-Event", "")
            try:
                payload: Any = json.loads(body)
            except ValueError:
                return self.reply(HTTPStatus.BAD_REQUEST)
            if not event or not isinstance(payload, dict):
                return self.reply(HTTPStatus.BAD_REQUEST)
            try:
                deliver(event, payload)  # pyright: ignore[reportUnknownArgumentType]
            except Exception:
                log.exception("webhook: handling a %s delivery failed", event)
                return self.reply(HTTPStatus.INTERNAL_SERVER_ERROR)
            return self.reply(HTTPStatus.NO_CONTENT)

    class Server(ThreadingHTTPServer):
        slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

        def process_request(self, request: Any, client_address: Any) -> None:
            if self.slots.acquire(blocking=False):
                super().process_request(request, client_address)
            else:
                self.shutdown_request(request)

        def process_request_thread(self, request: Any, client_address: Any) -> None:
            try:
                super().process_request_thread(request, client_address)
            finally:
                self.slots.release()

    return Server((host, port), Handler)
