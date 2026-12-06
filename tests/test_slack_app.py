"""The Slack listener and the sender: events and buttons reach the handlers, posts are formatted.

Everything here runs against fakes: Bolt dispatches a payload the way Socket Mode would, with
the authorisation and the Slack client replaced, and no connection is opened.
"""

import asyncio
from collections.abc import Coroutine, Iterator
from typing import Any
from uuid import UUID

import psycopg
import pytest
from pg_env import cluster
from slack_bolt.async_app import AsyncApp
from slack_bolt.authorization import AuthorizeResult
from slack_bolt.request.async_request import AsyncBoltRequest

from damascus import db
from damascus.agents.spec import SpecDraft
from damascus.chat import Button, Chat, Reply
from damascus.contracts import Budget, WorkPackage
from damascus.slack_app import (
    APPROVE_ACTION,
    REVISE_ACTION,
    Handlers,
    Poster,
    SlackConfig,
    SlackConfigError,
    SlackEvents,
    draft_blocks,
    load_config,
    register,
    run_listener,
)
from damascus.threads import ThreadState, ThreadStore

CHANNEL, OTHER_CHANNEL = "C-damascus", "C-elsewhere"
USER, STRANGER = "U-owner", "U-stranger"
ROOT = "1700000000.000100"
DRAFT = SpecDraft(
    spec="add a thing",
    acceptance_tests=("tests/test_thing.py::test_thing",),
    file_scope=("src/**",),
)


class FakeChat:
    """Records what the listener asks for, and answers each call with the next canned reply."""

    def __init__(self, *, known: bool = True, reply: Reply = Reply.DRAFT) -> None:
        self.known, self.reply = known, reply
        self.messages: list[tuple[str, str, str, str]] = []
        self.buttons: list[tuple[str, str, str, str, Button, int]] = []

    def has_thread(self, channel: str, thread_ts: str) -> bool:
        return self.known

    async def on_message(self, user: str, channel: str, thread_ts: str, event_id: str) -> Reply:
        self.messages.append((user, channel, thread_ts, event_id))
        return self.reply

    async def on_button(
        self, user: str, channel: str, thread_ts: str, event_id: str, button: Button, revision: int
    ) -> Reply:
        self.buttons.append((user, channel, thread_ts, event_id, button, revision))
        return self.reply


class Rig[C: Handlers]:
    """A Bolt app wired to a listener over a chat, fed payloads without a connection."""

    def __init__(self, chat: C) -> None:
        self.chat = chat
        self.drafting: list[tuple[str, str]] = []
        self.notices: list[tuple[str, str, str]] = []
        self.acks = 0

        async def drafting(channel: str, thread_ts: str) -> None:
            self.drafting.append((channel, thread_ts))

        def notify(channel: str, thread_ts: str, text: str) -> None:
            self.notices.append((channel, thread_ts, text))

        async def authorize(**_: Any) -> AuthorizeResult:
            return AuthorizeResult(
                enterprise_id=None,
                team_id="T1",
                bot_token="xoxb-test",
                bot_id="B1",
                bot_user_id="U-bot",
            )

        self.app = AsyncApp(
            authorize=authorize,
            request_verification_enabled=False,
        )
        register(self.app, SlackEvents(chat, channel=CHANNEL, drafting=drafting, notify=notify))

    async def send(self, body: dict[str, Any]) -> int:
        response = await self.app.async_dispatch(AsyncBoltRequest(body=body, mode="socket_mode"))
        # The listener runs after the acknowledgement, as its own task.
        for _ in range(20):
            await asyncio.sleep(0)
        await asyncio.sleep(0.05)
        return response.status


def event(kind: str, **fields: Any) -> dict[str, Any]:
    ts = str(fields.get("ts", "1700000001.000200"))
    return {
        "type": "event_callback",
        "team_id": "T1",
        "event_id": f"Ev-{ts}-{kind}",
        "event": {"type": kind, "user": USER, "channel": CHANNEL, "ts": ts, **fields},
    }


def press(
    action_id: str = APPROVE_ACTION,
    value: str = "2",
    *,
    user: str = USER,
    channel: str = CHANNEL,
    action_ts: str = "1700000009.000300",
) -> dict[str, Any]:
    return {
        "type": "block_actions",
        "team": {"id": "T1"},
        "user": {"id": user, "team_id": "T1"},
        "channel": {"id": channel},
        "trigger_id": "tr1",
        "message": {"ts": "1700000005.000400", "thread_ts": ROOT},
        "actions": [
            {
                "type": "button",
                "action_id": action_id,
                "value": value,
                "action_ts": action_ts,
                "block_id": "b",
            }
        ],
    }


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


# Messages


def test_a_message_in_a_known_thread_reaches_the_handler_and_asks_for_a_draft() -> None:
    rig = Rig(FakeChat())
    assert run(rig.send(event("message", thread_ts=ROOT))) == 200
    assert rig.chat.messages == [(USER, CHANNEL, ROOT, "message:1700000001.000200")]
    assert rig.drafting == [(CHANNEL, ROOT)]


def test_a_noted_or_ignored_message_does_not_ask_for_a_draft() -> None:
    for reply in (Reply.NOTED, Reply.IGNORED):
        rig = Rig(FakeChat(reply=reply))
        run(rig.send(event("message", thread_ts=ROOT)))
        assert len(rig.chat.messages) == 1
        assert rig.drafting == []


@pytest.mark.parametrize("subtype", ["thread_broadcast", "file_share"])
def test_a_reply_sent_to_the_channel_too_or_with_a_file_is_still_heard(subtype: str) -> None:
    rig = Rig(FakeChat())
    run(rig.send(event("message", thread_ts=ROOT, subtype=subtype)))
    assert len(rig.chat.messages) == 1
    assert rig.drafting == [(CHANNEL, ROOT)]


@pytest.mark.parametrize(
    "fields",
    [
        {},  # a message at the top of the channel, not in a thread
        {"thread_ts": ROOT, "channel": OTHER_CHANNEL},
        {"thread_ts": ROOT, "subtype": "message_changed"},
        {"thread_ts": ROOT, "bot_id": "B9"},
    ],
)
def test_messages_that_are_not_ours_are_not_passed_on(fields: dict[str, Any]) -> None:
    rig = Rig(FakeChat())
    run(rig.send(event("message", **fields)))
    assert rig.chat.messages == []
    assert rig.drafting == []


def test_a_message_in_a_thread_the_bot_does_not_know_is_not_passed_on() -> None:
    rig = Rig(FakeChat(known=False))
    run(rig.send(event("message", thread_ts=ROOT)))
    assert rig.chat.messages == []


def test_a_mention_at_the_top_of_the_channel_opens_a_thread_on_that_message() -> None:
    rig = Rig(FakeChat(known=False))
    run(rig.send(event("app_mention", ts=ROOT)))
    assert rig.chat.messages == [(USER, CHANNEL, ROOT, f"message:{ROOT}")]
    assert rig.drafting == [(CHANNEL, ROOT)]


def test_a_mention_in_another_channel_is_not_passed_on() -> None:
    rig = Rig(FakeChat(known=False))
    run(rig.send(event("app_mention", ts=ROOT, channel=OTHER_CHANNEL)))
    assert rig.chat.messages == []


def test_a_message_that_also_mentions_the_bot_has_one_event_id() -> None:
    # Slack sends a message event and a mention event for it, with different envelope ids; the
    # thread store dedupes on the id the listener passes, so both must carry the same one.
    rig = Rig(FakeChat())
    run(rig.send(event("message", ts="1700000002.000500", thread_ts=ROOT)))
    run(rig.send(event("app_mention", ts="1700000002.000500", thread_ts=ROOT)))
    assert len({m[3] for m in rig.chat.messages}) == 1
    assert len(rig.chat.messages) == 2


def test_an_edit_without_a_user_is_dropped_quietly(caplog: pytest.LogCaptureFixture) -> None:
    rig = Rig(FakeChat())
    body = event("message", thread_ts=ROOT, subtype="message_changed")
    del body["event"]["user"]
    run(rig.send(body))
    assert rig.chat.messages == []
    assert "malformed" not in caplog.text


def test_a_malformed_event_is_dropped() -> None:
    rig = Rig(FakeChat())
    body = event("message", thread_ts=ROOT)
    del body["event"]["user"]
    assert run(rig.send(body)) == 200
    assert rig.chat.messages == []


# Buttons


def test_approve_reaches_the_handler_with_the_draft_revision() -> None:
    rig = Rig(FakeChat(reply=Reply.BUILD_STARTED))
    assert run(rig.send(press(APPROVE_ACTION, "2"))) == 200
    assert rig.chat.buttons == [
        (
            USER,
            CHANNEL,
            ROOT,
            f"button:{USER}:{APPROVE_ACTION}:1700000009.000300",
            Button.APPROVE,
            2,
        )
    ]
    assert rig.drafting == []
    assert rig.notices == []


def test_revise_reaches_the_handler_and_asks_for_a_draft() -> None:
    rig = Rig(FakeChat(reply=Reply.DRAFT))
    run(rig.send(press(REVISE_ACTION, "3")))
    assert [b[4:] for b in rig.chat.buttons] == [(Button.REVISE, 3)]
    assert rig.drafting == [(CHANNEL, ROOT)]


def test_a_press_on_an_old_draft_tells_the_thread() -> None:
    rig = Rig(FakeChat(reply=Reply.STALE))
    run(rig.send(press()))
    assert [(c, t) for c, t, _ in rig.notices] == [(CHANNEL, ROOT)]
    assert "newest" in rig.notices[0][2]


def test_the_same_press_delivered_again_carries_the_same_event_id() -> None:
    rig = Rig(FakeChat())
    run(rig.send(press()))
    run(rig.send(press()))
    assert len({b[3] for b in rig.chat.buttons}) == 1
    run(rig.send(press(action_ts="1700000099.000900")))
    assert len({b[3] for b in rig.chat.buttons}) == 2


@pytest.mark.parametrize(
    "body",
    [
        press("some_other_button"),
        press(value="not a number"),
        press(channel=OTHER_CHANNEL),
    ],
)
def test_buttons_that_are_not_ours_are_not_passed_on(body: dict[str, Any]) -> None:
    rig = Rig(FakeChat())
    run(rig.send(body))
    assert rig.chat.buttons == []


# The real handlers behind the listener


@pytest.fixture(scope="module")
def conn() -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    with cluster() as url:
        with psycopg.connect(url) as setup:
            db.migrate(setup)
        with psycopg.connect(url, autocommit=True) as connection:
            yield connection


class Builds:
    def __init__(self) -> None:
        self.cancelled: list[int] = []

    async def start(self, package: WorkPackage) -> None: ...

    async def cancel(self, ticket_id: UUID, spec_revision: int) -> None:
        self.cancelled.append(spec_revision)

    async def merged(self, ticket_id: UUID, spec_revision: int, pr_url: str) -> None: ...


def real_chat(conn: psycopg.Connection[tuple[object, ...]], builds: Builds | None = None) -> Chat:
    return Chat(
        conn,
        builds or Builds(),
        allowed=frozenset({USER}),
        repo="offtian/damascus",
        budget=Budget(max_turns=10, max_tokens=1000, max_minutes=60),
    )


BASE = "a" * 40


def test_a_stranger_is_ignored(conn: psycopg.Connection[tuple[object, ...]]) -> None:
    chat = real_chat(conn)
    rig = Rig(chat)
    thread = "1700000100.000100"
    run(rig.send(event("app_mention", ts=thread, user=STRANGER)))
    assert rig.drafting == []
    assert chat.has_thread(CHANNEL, thread) is False


def test_a_redelivered_opening_message_is_not_taken_for_a_correction(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    # Once the draft is posted, a second delivery of the message that opened the thread would be
    # a correction if it carried a new id; it carries the same id, so the store drops it.
    chat = real_chat(conn)
    rig = Rig(chat)
    thread = "1700000200.000100"
    run(rig.send(event("app_mention", ts=thread)))
    run(chat.on_draft(CHANNEL, thread, "draft-1", DRAFT, BASE))
    run(rig.send(event("app_mention", ts=thread)))
    run(rig.send(event("message", ts=thread, thread_ts=thread)))
    assert rig.drafting == [(CHANNEL, thread)]
    assert ThreadStore(conn).state(CHANNEL, thread) is ThreadState.AWAITING_APPROVAL

    # A message with a timestamp of its own is a correction, once.
    run(rig.send(event("message", ts="1700000200.000900", thread_ts=thread)))
    run(rig.send(event("message", ts="1700000200.000900", thread_ts=thread)))
    assert rig.drafting == [(CHANNEL, thread)] * 2


def test_revise_after_approval_cancels_the_running_ticket(
    conn: psycopg.Connection[tuple[object, ...]],
) -> None:
    builds = Builds()
    chat = real_chat(conn, builds)
    rig = Rig(chat)
    thread = "1700000300.000100"
    run(rig.send(event("app_mention", ts=thread)))
    revision = run(chat.on_draft(CHANNEL, thread, "draft-1", DRAFT, BASE))
    body = press(APPROVE_ACTION, str(revision))
    body["message"]["thread_ts"] = thread
    run(rig.send(body))
    assert ThreadStore(conn).state(CHANNEL, thread) is ThreadState.BUILDING

    body = press(REVISE_ACTION, str(revision), action_ts="1700000301.000100")
    body["message"]["thread_ts"] = thread
    run(rig.send(body))
    assert builds.cancelled == [revision]
    assert ThreadStore(conn).state(CHANNEL, thread) is ThreadState.DRAFTING


# Configuration


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "DAMASCUS_SLACK_CHANNEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("DAMASCUS_SLACK_USERS", raising=False)
    return monkeypatch


async def no_drafting(channel: str, thread_ts: str) -> None: ...


def no_notice(channel: str, thread_ts: str, text: str) -> None: ...


def test_the_listener_refuses_to_start_without_its_tokens(
    clean_env: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(SlackConfigError) as raised:
        load_config()
    for name in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "DAMASCUS_SLACK_CHANNEL"):
        assert name in str(raised.value)
    with pytest.raises(SlackConfigError):
        run(run_listener(FakeChat(), drafting=no_drafting, notify=no_notice))


def test_tokens_of_the_wrong_kind_are_refused(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("SLACK_BOT_TOKEN", "xapp-1-swapped")
    clean_env.setenv("SLACK_APP_TOKEN", "xoxb-swapped")
    clean_env.setenv("DAMASCUS_SLACK_CHANNEL", CHANNEL)
    with pytest.raises(SlackConfigError, match="xoxb-"):
        load_config()


def test_the_config_reads_the_environment_and_hides_the_tokens(
    clean_env: pytest.MonkeyPatch,
) -> None:
    clean_env.setenv("SLACK_BOT_TOKEN", "xoxb-secret")
    clean_env.setenv("SLACK_APP_TOKEN", "xapp-1-secret")
    clean_env.setenv("DAMASCUS_SLACK_CHANNEL", CHANNEL)
    clean_env.setenv("DAMASCUS_SLACK_USERS", f'["{USER}"]')
    config = load_config()
    assert isinstance(config, SlackConfig)
    assert (config.channel, config.users) == (CHANNEL, frozenset({USER}))
    assert config.bot_token.get_secret_value() == "xoxb-secret"
    assert "secret" not in repr(config)


# The sender


class FakeClient:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail = fail

    def chat_postMessage(self, **kwargs: Any) -> object:
        if self.fail:
            raise RuntimeError("ratelimited")
        self.calls.append(kwargs)
        return object()


def test_a_progress_post_goes_to_its_thread_as_plain_text() -> None:
    client = FakeClient()
    Poster(client).post(CHANNEL, ROOT, "Build started (attempt 1).")
    assert client.calls == [
        {"channel": CHANNEL, "thread_ts": ROOT, "text": "Build started (attempt 1)."}
    ]


def test_a_failed_post_raises_so_the_queue_keeps_it() -> None:
    with pytest.raises(RuntimeError):
        Poster(FakeClient(fail=True)).post(CHANNEL, ROOT, "x")


def test_the_draft_post_has_the_spec_the_tests_the_scope_and_two_buttons() -> None:
    client = FakeClient()
    Poster(client).post_draft(CHANNEL, ROOT, 2, DRAFT)
    (call,) = client.calls
    assert (call["channel"], call["thread_ts"]) == (CHANNEL, ROOT)
    assert "draft 2" in call["text"]
    blocks = call["blocks"]
    shown = " ".join(b["text"]["text"] for b in blocks if b["type"] == "section")
    assert "add a thing" in shown
    assert "tests/test_thing.py::test_thing" in shown
    assert "src/**" in shown
    buttons = blocks[-1]["elements"]
    assert blocks[-1]["type"] == "actions"
    assert [(b["action_id"], b["value"]) for b in buttons] == [
        (APPROVE_ACTION, "2"),
        (REVISE_ACTION, "2"),
    ]


def test_spec_text_cannot_ping_or_overflow_a_block() -> None:
    draft = SpecDraft(
        spec="<!channel> look at <https://evil|this> & `that` " + "x" * 5000,
        acceptance_tests=("tests/test_a.py::test_a",),
        file_scope=("src/**",),
    )
    blocks = draft_blocks(1, draft)
    spec = blocks[0]["text"]["text"]
    assert "<!channel>" not in spec
    assert "&lt;!channel&gt;" in spec
    assert all(len(b["text"]["text"]) <= 3000 for b in blocks if b["type"] == "section")
