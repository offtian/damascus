"""The Slack connection: events and button presses in, thread posts out.

`run_listener` opens a Socket Mode connection with Bolt and hands each delivery to `SlackEvents`,
which parses it, drops what is not ours and calls the handlers in `damascus.chat`. Only the
allowed channel is heard; who is allowed to act is decided by the handlers, which are the one
place the allowlist lives. Every delivery is acknowledged first and handled after, so Slack's
three-second window never waits on a database or a workflow.

The id passed to the handlers is derived from what Slack says happened, not from the delivery:
a message is `message:<its timestamp>`, so the message event and the mention event Slack sends
for one message, and a redelivery of either, are one event to the thread store; a press is the
user, the button and the click's own timestamp. A malformed payload is logged and dropped.

`Poster` is the other direction: `Poster.post` has the shape `progress.flush` sends through, and
`post_draft` writes a spec draft with its approve and revise buttons. Spec text comes from a
model reading a thread, so it is escaped before it goes into a block and cannot mention anyone.

Tokens are read from `SLACK_BOT_TOKEN` and `SLACK_APP_TOKEN`, never from the repository; the
listener does not start without them. The caller supplies the handlers, the callback that runs
the spec agent once a thread needs a draft, and the sender used for the short notices.
"""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol

from pydantic import ConfigDict, Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict
from slack_bolt.adapter.socket_mode.aiohttp import AsyncSocketModeHandler
from slack_bolt.async_app import AsyncApp

from damascus.agents.spec import SpecDraft
from damascus.chat import Button, Reply
from damascus.contracts import Frozen
from damascus.progress import Post

log = logging.getLogger(__name__)

APPROVE_ACTION = "damascus_approve"
REVISE_ACTION = "damascus_revise"
_BUTTONS = {APPROVE_ACTION: Button.APPROVE, REVISE_ACTION: Button.REVISE}

_HUMAN_SUBTYPES = ("thread_broadcast", "file_share")

STALE_NOTICE = "That draft is not the newest one. Use the buttons on the newest draft."

_BLOCK_TEXT_LIMIT = 3000  # characters in one section block


# Configuration


class SlackConfigError(RuntimeError):
    """The listener cannot start: a setting is missing or wrong."""


class SlackConfig(BaseSettings):
    model_config = SettingsConfigDict(frozen=True, populate_by_name=True)

    bot_token: SecretStr = Field(default=SecretStr(""), validation_alias="SLACK_BOT_TOKEN")
    app_token: SecretStr = Field(default=SecretStr(""), validation_alias="SLACK_APP_TOKEN")
    channel: str = Field(default="", validation_alias="DAMASCUS_SLACK_CHANNEL")
    # Slack user ids, as a JSON list: DAMASCUS_SLACK_USERS='["U0123ABCD"]'.
    users: frozenset[str] = Field(default=frozenset(), validation_alias="DAMASCUS_SLACK_USERS")


def load_config() -> SlackConfig:
    """The configuration from the environment; raises `SlackConfigError` naming what is wrong."""
    config = SlackConfig()
    problems = [
        f"{name} is not set"
        for name, value in (
            ("SLACK_BOT_TOKEN", config.bot_token.get_secret_value()),
            ("SLACK_APP_TOKEN", config.app_token.get_secret_value()),
            ("DAMASCUS_SLACK_CHANNEL", config.channel),
        )
        if not value
    ]
    if config.bot_token.get_secret_value() and not config.bot_token.get_secret_value().startswith(
        "xoxb-"
    ):
        problems.append("SLACK_BOT_TOKEN must be a bot token, which starts with xoxb-")
    if config.app_token.get_secret_value() and not config.app_token.get_secret_value().startswith(
        "xapp-"
    ):
        problems.append("SLACK_APP_TOKEN must be an app-level token, which starts with xapp-")
    if problems:
        raise SlackConfigError("; ".join(problems))
    return config


# What Slack sends


class _Payload(Frozen):
    model_config = ConfigDict(extra="ignore")


class _MessageEvent(_Payload):
    user: str
    channel: str
    ts: str
    thread_ts: str | None = None
    subtype: str | None = None
    bot_id: str | None = None


class _Id(_Payload):
    id: str


class _Message(_Payload):
    ts: str
    thread_ts: str | None = None


class _Action(_Payload):
    action_id: str
    value: str
    action_ts: str


class _ButtonPress(_Payload):
    user: _Id
    channel: _Id
    message: _Message
    actions: list[_Action] = Field(min_length=1)


class Handlers(Protocol):
    """The part of `damascus.chat.Chat` the listener calls."""

    def has_thread(self, channel: str, thread_ts: str) -> bool: ...

    async def on_message(
        self, user: str, channel: str, thread_ts: str, event_id: str
    ) -> Reply: ...

    async def on_button(
        self,
        user: str,
        channel: str,
        thread_ts: str,
        event_id: str,
        button: Button,
        revision: int,
    ) -> Reply: ...


type Drafting = Callable[[str, str], Awaitable[None]]  # channel, thread timestamp


class SlackEvents:
    def __init__(self, chat: Handlers, *, channel: str, drafting: Drafting, notify: Post) -> None:
        self._chat, self._channel, self._drafting, self._notify = chat, channel, drafting, notify

    async def message(self, payload: dict[str, Any]) -> None:
        """A message. Only one in a thread the bot already holds counts; a mention opens one."""
        event = self._ours(payload)
        if event is None:
            return
        if event.thread_ts is None or not self._chat.has_thread(event.channel, event.thread_ts):
            return
        await self._heard(event, event.thread_ts)

    async def mention(self, payload: dict[str, Any]) -> None:
        """The bot was mentioned: in a thread, or at the top of the channel, which starts one."""
        event = self._ours(payload)
        if event is None:
            return
        await self._heard(event, event.thread_ts or event.ts)

    def _ours(self, payload: dict[str, Any]) -> _MessageEvent | None:
        # Edits, deletions, joins and the bot's own posts carry a subtype or a bot id, and often
        # no user, so they are dropped before parsing rather than logged as malformed. A reply
        # also sent to the channel, or with a file, is still a person's message.
        if payload.get("subtype") not in (None, *_HUMAN_SUBTYPES) or payload.get("bot_id"):
            return None
        event = _parse(_MessageEvent, payload)
        return event if event and event.channel == self._channel else None

    async def _heard(self, event: _MessageEvent, thread_ts: str) -> None:
        reply = await self._chat.on_message(
            event.user, event.channel, thread_ts, f"message:{event.ts}"
        )
        await self._after(reply, event.channel, thread_ts)

    async def button(self, body: dict[str, Any]) -> None:
        press = _parse(_ButtonPress, body)
        if press is None or press.channel.id != self._channel:
            return
        action = press.actions[0]
        button = _BUTTONS.get(action.action_id)
        if button is None or not action.value.isdecimal():
            log.warning("ignored a press of %s with value %r", action.action_id, action.value)
            return
        thread_ts = press.message.thread_ts or press.message.ts
        reply = await self._chat.on_button(
            press.user.id,
            press.channel.id,
            thread_ts,
            f"button:{press.user.id}:{action.action_id}:{action.action_ts}",
            button,
            int(action.value),
        )
        await self._after(reply, press.channel.id, thread_ts)

    async def _after(self, reply: Reply, channel: str, thread_ts: str) -> None:
        match reply:
            case Reply.DRAFT:
                await self._drafting(channel, thread_ts)
            case Reply.STALE:
                await asyncio.to_thread(self._notify, channel, thread_ts, STALE_NOTICE)
            case Reply.IGNORED | Reply.NOTED | Reply.BUILD_STARTED:
                pass


def _parse[T: _Payload](model: type[T], payload: dict[str, Any]) -> T | None:
    try:
        return model.model_validate(payload, strict=False)
    except ValidationError as error:
        log.warning("dropped a malformed Slack payload: %s", error.errors(include_input=False))
        return None


def register(app: AsyncApp, events: SlackEvents) -> None:
    """Subscribe `events` to the app's messages, mentions and button presses."""

    @app.event("message")  # pyright: ignore[reportUnknownMemberType]
    async def _message(event: dict[str, Any]) -> None:  # pyright: ignore[reportUnusedFunction]
        await events.message(event)

    @app.event("app_mention")  # pyright: ignore[reportUnknownMemberType]
    async def _mention(event: dict[str, Any]) -> None:  # pyright: ignore[reportUnusedFunction]
        await events.mention(event)

    @app.action(re.compile(f"^({APPROVE_ACTION}|{REVISE_ACTION})$"))  # pyright: ignore[reportUnknownMemberType]
    async def _button(ack: Callable[[], Awaitable[None]], body: dict[str, Any]) -> None:  # pyright: ignore[reportUnusedFunction]
        await ack()
        await events.button(body)


async def run_listener(
    chat: Handlers,
    *,
    drafting: Drafting,
    notify: Post,
    config: SlackConfig | None = None,
) -> None:
    """Listen until cancelled. Raises `SlackConfigError` before connecting if a token is missing.

    `drafting(channel, thread_ts)` runs once a thread needs a draft written or rewritten.
    """
    config = config or load_config()
    app = AsyncApp(token=config.bot_token.get_secret_value())
    register(app, SlackEvents(chat, channel=config.channel, drafting=drafting, notify=notify))
    handler = AsyncSocketModeHandler(app, config.app_token.get_secret_value())
    await handler.start_async()  # pyright: ignore[reportUnknownMemberType]


# What the bot posts


class PostClient(Protocol):
    """The part of `slack_sdk.WebClient` the sender uses."""

    def chat_postMessage(
        self,
        *,
        channel: str,
        thread_ts: str,
        text: str,
        blocks: Sequence[dict[str, Any]] | None = None,
    ) -> object: ...


def _escape(text: str) -> str:
    """Slack's own escaping, so model-written text cannot mention a channel or a user."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _section(text: str) -> dict[str, Any]:
    if len(text) > _BLOCK_TEXT_LIMIT:
        text = text[: _BLOCK_TEXT_LIMIT - 1] + "…"
    return {"type": "section", "text": {"type": "mrkdwn", "text": text}}


def _bullets(items: Sequence[str]) -> str:
    return "\n".join(f"• `{_escape(item).replace('`', "'")}`" for item in items)


def _button(action_id: str, label: str, revision: int, *, primary: bool = False) -> dict[str, Any]:
    button: dict[str, Any] = {
        "type": "button",
        "action_id": action_id,
        "text": {"type": "plain_text", "text": label},
        "value": str(revision),
    }
    if primary:
        button["style"] = "primary"
    return button


def draft_blocks(revision: int, draft: SpecDraft) -> list[dict[str, Any]]:
    """The blocks for a draft: its spec, tests and file scope, and the approve and revise buttons
    that carry the revision, so a press on an older draft is recognised as one."""
    return [
        _section(f"*Spec, draft {revision}*\n{_escape(draft.spec)}"),
        _section(f"*Acceptance tests*\n{_bullets(draft.acceptance_tests)}"),
        _section(f"*File scope*\n{_bullets(draft.file_scope)}"),
        {
            "type": "actions",
            "block_id": f"draft-{revision}",
            "elements": [
                _button(APPROVE_ACTION, "Approve", revision, primary=True),
                _button(REVISE_ACTION, "Revise", revision),
            ],
        },
    ]


class Poster:
    def __init__(self, client: PostClient) -> None:
        self._client = client

    def post(self, channel: str, thread_ts: str, text: str) -> None:
        """Reply in the thread; raises if Slack does not accept it, which is what
        `progress.flush` needs to keep the post queued."""
        self._client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=text)

    def post_draft(self, channel: str, thread_ts: str, revision: int, draft: SpecDraft) -> None:
        self._client.chat_postMessage(
            channel=channel,
            thread_ts=thread_ts,
            text=f"Spec draft {revision} is ready for approval.",
            blocks=draft_blocks(revision, draft),
        )
