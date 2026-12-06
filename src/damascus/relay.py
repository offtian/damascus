"""The front of the relay: the only thing a box can reach.

Boxes send model calls here. A call is forwarded to LiteLLM only if it is a POST to one of
the model routes, every top-level body field is on that route's list, every tool is a plain
function tool, and none of the routing or credential fields LiteLLM honours is present.
Anything else gets a 403 that names the reason. Only the Authorization and Content-Type
headers are forwarded, so header-based LiteLLM overrides never arrive.

Standard library only: this file is the whole relay-proxy image.

    python relay.py                  # listen on :8080, forward to $UPSTREAM (http://litellm:4000)

`mint_key` runs on the Mac and asks LiteLLM's admin port for a per-box virtual key.
"""

import http.client
import json
import os
import urllib.error
import urllib.request
from collections.abc import Sequence
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast
from urllib.parse import urlsplit

# Fields LiteLLM or the provider would accept that the clients we run actually send.
# An allowlist, because LiteLLM forwards unmapped fields to the provider and several of its
# own fields (api_base, user_config, metadata, ...) change routing, credentials or logging.
ROUTES: dict[str, frozenset[str]] = {
    "/v1/responses": frozenset(
        {
            "model",
            "input",
            "instructions",
            "tools",
            "tool_choice",
            "parallel_tool_calls",
            "temperature",
            "top_p",
            "max_output_tokens",
            "reasoning",
            "text",
            "truncation",
            "include",
            "store",
            "stream",
            "previous_response_id",
            "prompt_cache_key",  # an OpenAI cache hint; sent by OpenHands
        }
    ),
    "/v1/chat/completions": frozenset(
        {
            "model",
            "messages",
            "tools",
            "tool_choice",
            "parallel_tool_calls",
            "temperature",
            "top_p",
            "max_tokens",
            "max_completion_tokens",
            "stop",
            "seed",
            "n",
            "response_format",
            "reasoning_effort",
            "stream",
            "stream_options",
            "prompt_cache_key",  # an OpenAI cache hint; sent by OpenHands
        }
    ),
}
MAX_BODY = 8 * 1024 * 1024


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate key")  # a parser that keeps the first would read another body
    return fields


def _constant(name: str) -> object:
    raise ValueError(name)  # NaN and Infinity are not JSON; LiteLLM's first parser refuses them


def check(path: str, body: bytes) -> str | None:
    """None if the request may be forwarded, else the reason it may not.

    The body must read the same under every JSON parser: UTF-8 without a byte order mark, no
    duplicate keys, no NaN or Infinity, and no lone surrogate, which LiteLLM's fallback parser
    deletes before it reads the rest.
    """
    allowed = ROUTES.get(path)
    if allowed is None:
        return f"route not allowed: {path}"
    try:
        request: object = json.loads(
            body.decode("utf-8"), object_pairs_hook=_object, parse_constant=_constant
        )
        json.dumps(request, ensure_ascii=False).encode("utf-8")
    except (
        ValueError,
        RecursionError,
    ):  # includes bad UTF-8, a BOM, a lone surrogate, deep nesting
        return "body is not JSON"
    if not isinstance(request, dict):
        return "body is not a JSON object"
    fields = cast(dict[str, Any], request)
    extra = sorted(set(fields) - allowed)
    if extra:
        return f"fields not allowed: {', '.join(extra)}"
    tools: object = fields.get("tools", [])
    if not isinstance(tools, list):
        return "tools is not a list"
    for tool in cast(list[object], tools):
        if not isinstance(tool, dict) or cast(dict[str, Any], tool).get("type") != "function":
            return "only function tools are allowed"
    return None


class Handler(BaseHTTPRequestHandler):
    upstream = urlsplit(os.environ.get("UPSTREAM", "http://litellm:4000"))

    def _refuse(self, code: int, reason: str) -> None:
        payload = json.dumps({"error": {"message": f"relay: {reason}"}}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        # a negative length would make read() wait until the client closes the connection
        if not 0 <= length <= MAX_BODY:
            return self._refuse(413, "body too large")
        body = self.rfile.read(length)
        path = self.path.split("?", 1)[0]
        reason = check(path, body)
        if reason:
            self.log_message("refused %s", reason)
            return self._refuse(403, reason)
        headers = {"Content-Type": "application/json"}
        if auth := self.headers.get("Authorization"):
            headers["Authorization"] = auth
        conn = http.client.HTTPConnection(
            self.upstream.hostname or "litellm", self.upstream.port or 80, timeout=900
        )
        try:
            conn.request("POST", path, body, headers)
            reply = conn.getresponse()
        except OSError as error:
            conn.close()
            return self._refuse(502, f"upstream: {type(error).__name__}")
        try:
            self.send_response(reply.status)
            for name in ("Content-Type", "Content-Length"):
                if value := reply.getheader(name):
                    self.send_header(name, value)
            self.end_headers()
            while chunk := reply.read1(65536):  # passes streamed replies through as they come
                self.wfile.write(chunk)
                self.wfile.flush()
        except OSError:
            pass  # headers are already sent, so an error status can no longer be returned
        finally:
            conn.close()

    def do_GET(self) -> None:
        self._refuse(403, "route not allowed")

    do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = do_GET


ADMIN = "http://127.0.0.1:4000"  # LiteLLM's own port, reachable from the Mac only


def _admin(path: str, body: dict[str, object] | None) -> Any:
    """POST `body` to LiteLLM's admin port, or GET when `body` is None."""
    request = urllib.request.Request(
        f"{ADMIN}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {os.environ['LITELLM_MASTER_KEY']}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as reply:
        return json.load(reply)


def mint_key(
    seconds: int,
    budget_usd: float,
    models: Sequence[str],
    alias: str | None = None,
) -> str:
    """A key for `models` only, which expires after `seconds` and stops at `budget_usd` spent.

    `alias` names the key so `revoke_key` can delete it without holding it.
    """
    body: dict[str, object] = {
        "duration": f"{seconds}s",
        "max_budget": budget_usd,
        "models": list(models),
        "allowed_routes": ["llm_api_routes"],
    }
    if alias:
        body["key_alias"] = alias
    return cast(str, _admin("/key/generate", body)["key"])


def month_spend(today: date | None = None) -> float:
    """Dollars the relay has billed since the first of this month, across all keys.

    Read from LiteLLM's spend log, which outlives a deleted key.
    """
    today = today or date.today()
    query = f"start_date={today.replace(day=1)}&end_date={today + timedelta(days=1)}"
    days = _admin(f"/global/spend/logs?{query}", None)
    return float(sum(day["spend"] for day in days))


def revoke_key(alias: str) -> None:
    try:
        _admin("/key/delete", {"key_aliases": [alias]})
    except urllib.error.HTTPError as error:
        if error.code != 404:  # already gone
            raise


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
