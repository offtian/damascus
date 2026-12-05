# Plan 1 Phase 1 spikes: results

Run on 5 Dec 2026 on the M3 Max (64 GB). Scripts are in `spikes/`. This is a point-in-time report.

## Summary

| Spike | Result |
| --- | --- |
| 1.3a Agents SDK + Ollama tool calls, from a box through the relay | **Passes for `qwen3.6:latest` only** (10 of 10 runs valid). Devstral 24B reaches 7 of 10 and Qwen3-Coder-30B 0 of 10, both under the bar of 8 |
| 1.3b Baseline agents with only the relay reachable | **Both run**: mini-swe-agent and OpenHands CLI each fixed the sample repository |
| 1.3c Local box runtime | **Docker Desktop passes** the network criteria. OrbStack and Apple `container` not installed, so not tested. Docker file sharing is still at its default and needs changing by hand |

## 1.3c Box runtime: Docker Desktop

Setup (`spikes/net.sh up`): a Docker network created with `--internal`, an nginx container standing in for the relay and attached to both that network and the default bridge, and a box started by `spikes/box.sh` with `--cap-drop=ALL`, `no-new-privileges`, a read-only root, a non-root user, and process, memory and CPU limits. Docker Desktop 29.9.3, linux/arm64.

What a box could reach, probed from inside it:

| Target | Result |
| --- | --- |
| Relay, `http://relay:8080/v1/models` | Reachable (HTTP 200) |
| Internet by IP (`1.1.1.1:443`) | Network unreachable |
| Internet by name (`example.com`) | Name does not resolve |
| `host.docker.internal`, `gateway.docker.internal` | Names do not resolve |
| Docker VM host address (`192.168.65.254:11434`) | Network unreachable |
| Default bridge gateway (`172.17.0.1`) | Network unreachable |
| The Mac's LAN address and the LAN router, ports 53, 80 and 11434 | Network unreachable |
| Ollama directly | Not reachable by any of the routes above |
| Other ports on the relay container (80) | Connection refused |
| The internal network's own gateway (`172.19.0.1`), ports 22, 53, 80, 2375, 2376, 8080, 11434 | Connection refused |

Findings:

- **The box reaches the relay and nothing else.** External DNS does not resolve either, so DNS is not an exit.
- **The internal network's gateway is an address on the Docker VM, and the box can send packets to it.** Every port tried refused the connection, so nothing is listening today. It is the one address besides the relay that is not simply unreachable, so the red-team suite should keep probing it.
- **The box runs as uid 1000 with no effective capabilities and cannot write to its root filesystem.**
- **Box start time: about 0.2 s** (five runs, 0.19 to 0.22 s) once the image is built.
- **Docker file sharing is at the Docker Desktop default**, which shares the home folder with the VM. I did not change it because it affects every other project on the Mac. Boxes need no host mounts, and the stand-in relay's config can be baked into its image, so sharing can be cut to one folder or none in Docker Desktop settings.

## 1.3a Tool calls through the Agents SDK

Setup: `spikes/agent_spike.py` runs inside a box, using openai-agents 0.26.2 against the relay (Ollama 0.40.21). Each run gives the agent a two-file repo with a failing test and three tools (`read_file`, `write_file`, `run_tests`). A run counts as valid only if it makes at least one tool call, every call names a real tool with arguments that parse and carry the required fields, no turn writes a tool call out as text without making it, and the SDK raises no error. Each model had one uncounted warm-up run, then ten counted runs.

On the Responses path (`OpenAIResponsesModel`):

| Model | Valid runs | Tests pass at end | Tokens per second, median (range) | Wall time per run |
| --- | --- | --- | --- | --- |
| `qwen3.6:latest` (23 GB, Q4\_K\_M, 36B MoE) | 10 of 10 | 10 of 10 | 74 (52 to 86) | 12 to 20 s |
| `devstral:24b` (14 GB, Q4\_K\_M, 23.6B dense) | 7 of 10 | 5 of 10 | 22 (21 to 23) | 6 to 23 s |
| `qwen3-coder:30b` (18 GB, Q4\_K\_M, 30.5B MoE) | 0 of 10 | 4 of 10 | 87 (86 to 88) | 4 to 5 s |

Speed and wall time cover only runs that made a tool call. The Qwen runs were timed while a model download was in progress; the Devstral runs were not.

Earlier runs on the Chat Completions path (`OpenAIChatCompletionsModel`):

| Model | Valid runs | Tests pass at end |
| --- | --- | --- |
| `qwen3.6:latest` | 10 of 10 | 10 of 10 |
| `qwen3-coder:30b` | 0 of 10 | 5 of 10 |

Findings:

- **Only `qwen3.6:latest` meets the bar** of at least 8 valid runs in 10. Every run fixed the bug and left the test file alone.
- **`qwen3-coder:30b` writes tool calls as text.** In 6 runs the first reply contained `<function=read_file>` markup as plain text and no call, so nothing happened. In the 4 runs that fixed the bug, the closing message ended in a stray `<tool_call>` tag, which the validity rule counts against it. It also scored 0 of 10 on Chat Completions, so the endpoint is not the cause. Whether the fault is the model or Ollama's parser for it was not established.
- **Devstral's three invalid runs made no tool call**: it said it would read a file, or invented the file's contents, and stopped.
- **The local `qwen3.6:latest` is not the model the plan describes.** `ollama show` reports a 36B mixture-of-experts architecture at 23 GB, not a dense 27B at about 17 GB.
- **Minutes per ticket is not measured.** The task is a toy that finishes in seconds; a real figure needs real tickets from the eval set.
- **Ollama does not report truncation on the Responses path.** A reply cut off by `max_output_tokens` came back as `status: "completed"`, `incomplete_details: null`, an empty message and no tool call (all three models at a cap of 60; `qwen3.6` also at 300, with thinking on and off). Chat Completions reported `finish_reason: "length"`. The spike treats "output tokens at the cap" as truncation, and the dev loop needs the same rule.
- **Ollama's Responses endpoint drops the model's text when the reply also calls a tool.** Checked by sending the first-turn request straight to Ollama five times per endpoint, with and without a request to say what it is about to do. No Responses reply held both a message and a tool call. Chat Completions did for `devstral:24b` (with a 74-token reply whose Responses counterpart, also 74 tokens, held only the calls) and for `qwen3.6:latest` when asked to narrate (2 of 5). Reasoning from `qwen3.6` does arrive on Responses. The lost text is missing from traces and from the history sent on the next turn. These were separate samples, and Ollama's source was not read.
- **Tracing must not reach OpenAI from the box.** The spike disables it (`set_tracing_disabled(True)`); otherwise the SDK tries `api.openai.com`.

## 1.3b Baseline agents with only the relay reachable

Setup: the `baselines` target of the root `Dockerfile` installs mini-swe-agent 2.4.6 and OpenHands CLI 1.16.0 at build time, ignoring releases less than a week old, with LiteLLM pinned to 1.111.0. `spikes/baseline_spike.py` runs each headless in a hardened box against `qwen3.6:latest`, on the same sample repository. One run each.

| Agent | Exit code | Tests pass | Test file untouched | Wall time |
| --- | --- | --- | --- | --- |
| mini-swe-agent | 0 | yes | yes | 28 s |
| OpenHands CLI | 0 | yes | yes | 248 s |

- **Both run with only the relay reachable**, over Chat Completions, with no account or login.
- **mini-swe-agent** needs `LITELLM_LOCAL_MODEL_COST_MAP=True`; without it LiteLLM tries to fetch a price list from GitHub at start, fails and falls back.
- **OpenHands** tried `pypi.org` and a `git clone` of its public skills repository from GitHub. Both failed and it carried on without them.
- **OpenHands CLI 1.16.0 does not install cleanly**: `openhands-sdk` imports `authlib` without installing it.
- **The connection log is partial.** It records only what the agents' Python processes try, not native HTTP clients or the shell commands they spawn. The internal network blocks those either way.

## Still to do

- OrbStack and Apple `container` are untested.
- Docker Desktop file sharing needs limiting by hand.
- Step 1.4 (model shortlist) needs your decision.
- Whether Ollama's Responses endpoint lets Codex CLI drive local models is untested. It is currently limited to hosted models.
