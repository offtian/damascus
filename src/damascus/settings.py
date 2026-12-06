"""Values that can change from run to run: the model, limits and timeouts.

Each one has a default here and can be set with a `DAMASCUS_` environment variable, for example
`DAMASCUS_REVIEW_MAX_TOKENS=200000`. A value that is not valid (a negative timeout, say) stops the
process at start-up instead of failing in the middle of a run. The orchestrator reads its own
environment and starts each box with the values it resolved (`box_env`), so a box never reads a
different value from the one the orchestrator used to size its wait.

Modules call `get()` where they use a value instead of copying it at import, and tests replace
`get` with a function that returns the settings they need.

Not here: where things sit in a box and what each box runs (`fixed`), what a box may do
(`boxes.HARDENING`, how many local boxes run at once, the monthly budget), which the eval runs
import from the box backend, the protected path list, and the prompts.
"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PREFIX = "DAMASCUS_"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix=PREFIX, frozen=True)

    # The model. Every box reaches it through the relay and nothing else.
    relay_url: str = "http://relay:8080/v1"
    local_model: str = (
        "qwen3.6:latest"  # the approved local model, for the dev worker and reviewer
    )
    max_reply_tokens: int = Field(
        default=4096, gt=0
    )  # in one reply; a reply that reaches it was cut off
    temperature: float = Field(
        default=0.2, ge=0, le=2
    )  # set because the default differs between models
    lost_call_retries: int = Field(
        default=2, ge=0
    )  # extra asks when a reply announces a call, has none

    # The dev worker.
    test_reserve_seconds: int = Field(
        default=180, ge=0
    )  # kept back for the final test run and the diff
    test_tool_seconds: int = Field(default=900, gt=0)  # one run_tests call
    tool_output_chars: int = Field(default=4000, gt=0)  # of a tool's output, as the model sees it

    # The reviewer.
    review_max_turns: int = Field(default=20, gt=0)
    review_max_tokens: int = Field(default=150_000, gt=0)
    review_seconds: int = Field(default=15 * 60, gt=0)
    review_reminders: int = Field(default=2, ge=0)  # extra rounds when the model answers in prose
    review_request_chars: int = Field(
        default=120_000, gt=0
    )  # of the compressed request (128 KiB limit)

    # The spec agent.
    spec_max_turns: int = Field(default=20, gt=0)
    spec_max_tokens: int = Field(default=150_000, gt=0)
    spec_seconds: int = Field(default=15 * 60, gt=0)
    spec_reminders: int = Field(default=2, ge=0)  # extra rounds when the model answers in prose
    spec_request_chars: int = Field(
        default=120_000, gt=0
    )  # of the compressed request (128 KiB limit)

    # The database the orchestrator and the memory workers share; never reached from a box.
    database_url: str = "postgresql:///damascus"

    # The orchestrator.
    max_send_backs: int = Field(
        default=2, ge=0
    )  # attempts sent back and tried again before the ticket goes back to the human

    # The Temporal server the orchestrator's worker and the ticket starts talk to.
    temporal_address: str = "localhost:7233"
    temporal_namespace: str = "default"

    # The long-running service. The repository is `owner/name`; reconcile has nothing to read
    # until it is set. Secrets (the App key, the webhook secret) are never settings, since every
    # setting is handed to every box.
    github_repo: str = ""
    reconcile_seconds: int = Field(default=300, gt=0)  # between polls of GitHub for outcomes
    flush_seconds: int = Field(default=15, gt=0)  # between sends of the queued thread posts
    webhook_enabled: bool = False
    webhook_host: str = "127.0.0.1"  # GitHub cannot reach this from outside without a tunnel
    webhook_port: int = Field(default=8787, ge=0, le=65535)
    webhook_max_bytes: int = Field(default=1_000_000, gt=0)  # a larger delivery is refused unread

    # The orchestrator's waits.
    box_grace_seconds: int = Field(
        default=300, ge=0
    )  # how long a box outlives its worker's own deadline
    slot_wait_seconds: int = Field(default=30, ge=0)  # between asks for a free local-model slot


@lru_cache
def get() -> Settings:
    """The settings of this process, read from the environment once."""
    return Settings()


def box_env(values: Settings) -> dict[str, str]:
    """The environment that gives a box the same values: one `DAMASCUS_<NAME>` for each."""
    return {f"{PREFIX}{name.upper()}": str(value) for name, value in values}
