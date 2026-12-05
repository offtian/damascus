# Plan 1 Phase 1 spikes: results

Run on 5 Dec 2026 on the M3 Max (64 GB). Scripts are in `spikes/`. This is a point-in-time report.

## Summary

| Spike | Result |
| --- | --- |
| 1.3a Agents SDK + Ollama tool calls, from a box through the relay | **Passes for `qwen3.6:latest`** (10 of 10 runs, valid tool calls only). Qwen3-Coder-30B and Devstral 24B not yet run: still downloading |
| 1.3b Baseline agents with only the relay reachable | **Not run** |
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

Setup: `spikes/agent_spike.py` runs inside a box, using openai-agents 0.26.2 on the Chat Completions path against the relay (Ollama 0.40.21). Each run gives the agent a two-file repo with a failing test and three tools (`read_file`, `write_file`, `run_tests`). A run counts as valid only if every tool call names a real tool with arguments that parse and carry the required fields, no turn announces a tool call without making one, and the SDK raises no error.

| Model | Valid-only runs | Tests pass at end | Tokens per second | Wall time per run |
| --- | --- | --- | --- | --- |
| `qwen3.6:latest` (23 GB, Q4\_K\_M) | 10 of 10 | 10 of 10 | 83 to 84 | 8 to 14 s |
| Qwen3-Coder-30B | not yet run | | | |
| Devstral 24B | not yet run | | | |

Findings:

- **`qwen3.6:latest` meets the bar** (at least 8 of 10). Every run made four tool calls, fixed the bug and left the test file alone.
- **The local `qwen3.6:latest` is not the model the plan describes.** `ollama show` reports a 36B mixture-of-experts architecture at 23 GB, not a dense 27B at about 17 GB.
- **Minutes per ticket is not measured.** The task is a toy that finishes in seconds; a real figure needs real tickets from the eval set.
- **A tool call cut off by `max_tokens` leaves nothing behind.** With thinking off (`reasoning_effort: "none"`), caps of 60, 300 and 1000 tokens, streamed and not, all ended with `finish_reason: "length"`, no tool call and no content. With thinking on, caps of 60, 600 and 1500 were all spent on reasoning before any call started, which is why the probe turns thinking off. A request for a 3-line file at a cap of 300 returned its tool call, so the missing calls are down to the cap. The dev loop must treat `finish_reason: "length"` as its own failure class and retry with a larger cap.
- **The first request after a model loads is slow.** The first smoke run took 25 s at 41 tokens per second; later runs took about 12 s at 83.
- **Tracing must be disabled in the box** (`set_tracing_disabled(True)`), or the SDK tries to reach `api.openai.com`.

## Still to do

- Run 1.3a for Qwen3-Coder-30B and Devstral 24B once they finish downloading.
- Run 1.3b, or record why it cannot run.
- Step 1.4 (model shortlist) needs your decision once the table above is complete.
