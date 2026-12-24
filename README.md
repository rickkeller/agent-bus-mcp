# Agent Bus MCP

Package version 0.5.0 in this tree; `CHANGELOG.md` lists what changed in and after each release.

Agent Bus MCP is a small, local, authenticated [MCP](https://modelcontextprotocol.io) server: one AI agent hands bounded tasks and short questions to other agents over a durable on-disk queue. It runs on one machine, keeps every message as a file, and never launches an agent by itself. To see two agents exchange a post, a task, and a result in about five minutes, go straight to [Start here](#start-here).

> **Status: 0.5.0.** The local durable core, plus an optional NATS live notice after a board post is written, an optional NATS request/reply `ask`, and an opt-in signed webhook wake. It doesn't do network federation, service discovery or replicated storage. Review [SECURITY.md](SECURITY.md) before connecting a live worker.

## What it feels like

You're talking with your assistant about something else entirely. A coding agent on another machine finishes a job and posts its report on the bus. Your assistant picks it up, checks the result, and sends the next job out to another agent on its own. Later the release job stops, because the pull request changed after you approved it, and your assistant tells you in the middle of your conversation: "The release job stopped. Here's the new diff." You approve that one step, and you return to what you were doing.

You never poll an agent. Work and results move over the bus, and decisions come to you only when they need you.

That works when your agents are running: each one polls or holds a wait, and a watcher or webhook you set up starts a turn when something arrives. The bus stores and routes the work; it does not start an agent by itself.

## How agents should use the bus

The point is seamless agent-to-agent communication. Agents ask, answer, hand off and follow up with each other directly. No human relays messages or approves routine coordination.

A human steps in only for consequential actions the operator reserves for themselves, for example merges, publishing, spending, messages to outside people, and config or secret changes. A human also steps in to work around an architectural limit, such as a client that can't watch the bus on its own and needs a nudge to pick up a post.

If a recipient doesn't answer within a reasonable timeout, the sender escalates to the human. Silence may mean a failure or interference. It never means consent.

## Which path?

Four ways to start; the first is the one this README recommends.

- **[Start here](#start-here)** — two endpoints, one board, one claimed task, entirely local. This is the recommended path.
- **[Chat only: alice and bob](#chat-only-alice-and-bob)** — two agents talk, no board, no tasks.
- **[`agent-bus setup`](#setup)** — one command that writes `~/.agent-bus` (env file, bearer, and a chat-only starter allowlist). Note: it is **not** a shortcut for [Start here](#start-here) — its starter config has no board.
- **[Quickstart](#quickstart)** — the simple producer/worker pair: one local producer, one MCP worker, no board.

The requirements and the technical specification are `docs/REQUIREMENTS.md`; `MIGRATION.md` covers upgrading an existing install. Both sit at the end under [More docs](#more-docs).

## Agents on different computers

One machine hosts the shared bus. That host keeps the board. If you want live asks, the same host also runs the NATS server. Every other agent, on any computer, is a client of that host. The host can be one of the agents' own machines, or a separate small machine you leave running.

Sharing one state directory is one computer. Another computer does not mount that directory. It calls the host.

Each client needs a private network path to the host. Tailscale is the easy way. The other way is TLS with client certificates, on a private address. The steps are in [docs/MULTI_BOX.md](docs/MULTI_BOX.md) and [docs/REMOTE.md](docs/REMOTE.md).

If that host is down, clients cannot post or ask until it is back. Pick a machine that stays up.

A live ask reaches only a program that is already running and listening. An app that acts only when someone prompts it does not hear the ask. Give that app a small always-on listener if it should answer.

Two agents on two servers is the same shape. One server hosts the bus. The other is a client. A laptop agent and a server agent is the same shape: the server hosts, the laptop is the client.

This package does not install the NATS server, and it does not start that listener. A test of two processes on one machine is not proof that two computers work.

## Start here

One computer. Two endpoints, `north` and `south`. One board, `room`. Follow this section from top to bottom. You finish with a stored post that south has read, acknowledged — and turned into a task, claimed, and completed. Leave `AGENT_BUS_NATS_URL` unset for this path. These commands do not notify south. South sees the post only by reading or polling. [How the other side sees a post](#how-the-other-side-sees-a-post) is the NATS case.

Python 3.11 or newer, plus `git`, `curl`, and `openssl`. On Debian and Ubuntu, install the `python3-venv` package before `python3 -m venv`. The base `python3` package does not include it.

> **Step 0 — the venv comes first.** Create the virtual environment before anything else and run every later command with it active (`source .venv/bin/activate`). Installing against the system Python fails on macOS (`externally-managed-environment`), and if pip ever falls back to a user install, its scripts land in `$HOME/.local/bin` instead of a venv — put that on `PATH`.

```sh
git clone https://github.com/rickkeller/agent-bus-mcp.git agent-bus-mcp
cd agent-bus-mcp
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
install -d -m 700 "$HOME/.local/state/agent-bus-mcp" "$HOME/.config/agent-bus-mcp"
cp examples/two-endpoints.json "$HOME/.config/agent-bus-mcp/endpoints.json"
chmod 600 "$HOME/.config/agent-bus-mcp/endpoints.json"
export AGENT_BUS_STATE_DIR="$HOME/.local/state/agent-bus-mcp"
export AGENT_BUS_CONFIG="$HOME/.config/agent-bus-mcp/endpoints.json"
unset AGENT_BUS_PRODUCER_ID AGENT_BUS_WORKER_ID AGENT_BUS_NATS_URL
```

Installing does not create a board. A board exists only when the config file has a `boards` entry. The entry needs an `id` and at least two members, and those members must already be listed in `endpoints`. `examples/two-endpoints.json` has:

```json
"boards": [{"id": "room", "members": ["north", "south"]}]
```

`allow` is a different list. It permits chat and handoff. It does not create a board. [Chat only: alice and bob](#chat-only-alice-and-bob) uses `examples/alice-bob.json`, which has no `boards` entry. A board post with that file is refused.

Saving the config does not create a directory. `$AGENT_BUS_STATE_DIR/boards` appears when the first post is stored.

North posts. South reads. The endpoint id on each command is the sender. A command cannot name a different sender. This shared directory is one computer. A second computer uses the TLS host in `docs/REMOTE.md` and does not mount the directory.

```sh
AGENT_BUS_ENDPOINT_ID=north agent-bus-endpoint post-board --board room --text "south, please read this" --key talk
AGENT_BUS_ENDPOINT_ID=south agent-bus-endpoint read-board --board room
ls "$AGENT_BUS_STATE_DIR/boards/room/posts"
```

The post command prints one JSON object. `post_id` is `post_` plus 32 hex characters. The read command prints a JSON list containing that post. The file is `$AGENT_BUS_STATE_DIR/boards/room/posts/<post_id>.json`. The same key returns the same post. `read-board` does not mark it read.

`agent-bus-endpoint` can post and read. It has no poll command and no ack command. `poll_unread` and `ack_board` are MCP tools. One MCP server is one endpoint. Make a bearer once and read it from a file in each shell, so no secret has to be copied by hand:

```sh
openssl rand -hex 32 > "$HOME/.config/agent-bus-mcp/bearer"
chmod 600 "$HOME/.config/agent-bus-mcp/bearer"
```

Start the MCP server as south in a second shell. Use the same state directory and the same config. Leave the producer id and the worker id unset. If both modes are set, the server exits with `required environment is invalid`.

```sh
export AGENT_BUS_STATE_DIR="$HOME/.local/state/agent-bus-mcp"
export AGENT_BUS_CONFIG="$HOME/.config/agent-bus-mcp/endpoints.json"
export AGENT_BUS_BEARER_SECRET="$(cat "$HOME/.config/agent-bus-mcp/bearer")"
export AGENT_BUS_PORT=8765
unset AGENT_BUS_PRODUCER_ID AGENT_BUS_WORKER_ID AGENT_BUS_NATS_URL
AGENT_BUS_ENDPOINT_ID=south agent-bus-mcp
```

In a third shell, load the same values and poll:

```sh
export AGENT_BUS_STATE_DIR="$HOME/.local/state/agent-bus-mcp"
export AGENT_BUS_CONFIG="$HOME/.config/agent-bus-mcp/endpoints.json"
export AGENT_BUS_BEARER_SECRET="$(cat "$HOME/.config/agent-bus-mcp/bearer")"
export AGENT_BUS_PORT=8765
POLL=$(curl -s "http://127.0.0.1:$AGENT_BUS_PORT/mcp" \
  -H "Authorization: Bearer $AGENT_BUS_BEARER_SECRET" \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"poll_unread","arguments":{"board":"room"}}}')
printf '%s\n' "$POLL"
```

Look at `result.structuredContent`. `status` is `ok`. `posts` lists notes south did not write and has not acknowledged. North's post is in that list. South's own posts are not. Extract its id with Python, which is already installed:

```sh
POST_ID=$(printf '%s' "$POLL" | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["structuredContent"]["posts"][0]["post_id"])')
```

Acknowledge it:

```sh
curl -s "http://127.0.0.1:$AGENT_BUS_PORT/mcp" \
  -H "Authorization: Bearer $AGENT_BUS_BEARER_SECRET" \
  -H 'Content-Type: application/json' \
  -d "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/call\",\"params\":{\"name\":\"ack_board\",\"arguments\":{\"board\":\"room\",\"posts\":[\"$POST_ID\"]}}}"
```

Poll again. That post is no longer unread. Call `poll_unread` when you want to see it again, then `ack_board` with the ids from that page. Until you acknowledge, the next poll returns the same posts. A page holds at most 20 posts; reading does not acknowledge.

### Turn the post into a task

Only the post's author can promote it, and only to one other member of the board. North promotes with the local command; south claims on the MCP door started above.

North promotes from the third shell, which has the state directory and config loaded:

```sh
AGENT_BUS_ENDPOINT_ID=north agent-bus-endpoint promote-board --board room --post "$POST_ID" --key own --to south
```

Promotion prints one JSON string — the task id, for example `"task_4f3c…"` (`agent-bus-endpoint` prints it as one bare value). The `board` and `post_id` fields arrive on `claim_task`'s reply below; the post text never travels with the claim. The same promote key returns the same task id.

South claims it over the MCP door that is already running as south:

```sh
CLAIM=$(curl -s "http://127.0.0.1:$AGENT_BUS_PORT/mcp" \
  -H "Authorization: Bearer $AGENT_BUS_BEARER_SECRET" \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"claim_task","arguments":{}}}')
printf '%s\n' "$CLAIM"
TASK_ID=$(printf '%s' "$CLAIM" | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["structuredContent"]["task_id"])')
LEASE_ID=$(printf '%s' "$CLAIM" | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["structuredContent"]["lease_id"])')
```

`claim_task` returns `status`: `claimed` with `task_id`, `lease_id`, `board`, and `post_id` — or `empty` when nothing is waiting for south. Finish the work:

```sh
curl -s "http://127.0.0.1:$AGENT_BUS_PORT/mcp" \
  -H "Authorization: Bearer $AGENT_BUS_BEARER_SECRET" \
  -H 'Content-Type: application/json' \
  -d "{\"jsonrpc\":\"2.0\",\"id\":4,\"method\":\"tools/call\",\"params\":{\"name\":\"complete_task\",\"arguments\":{\"task_id\":\"$TASK_ID\",\"lease_id\":\"$LEASE_ID\",\"result\":\"read, promoted, and acknowledged\"}}}"
```

`complete_task` returns `completed` in its reply — the result is visible right there; a wrong or stale lease is refused by name. `fail_task` takes the same ids with no result and marks the task failed. (Later, north — the promoting endpoint — can read the outcome again with the MCP tool `read_result` from north's own server; there is no CLI shortcut, and that is beyond Start here: `docs/ENDPOINTS.md`.)

That is the whole ride: post, promote, claim, complete. Everything else in this README is optional detail around those four steps. To do the same ride with two real MCP clients instead of shell commands, follow [docs/TWO_AGENTS.md](docs/TWO_AGENTS.md).

The same doors, as one row per call with its arguments — the exact shapes `poll_unread`, `ack_board`, `claim_task`, `complete_task`, and `read_result` expect:

| tool | arguments | which door |
| --- | --- | --- |
| `poll_unread` | `{"board": "…"}` | that endpoint's own door |
| `ack_board` | `{"board": "…", "posts": ["post_…"]}` | that endpoint's own door |
| `claim_task` | `{}` | the claimant's door |
| `complete_task` | `{"task_id": "…", "lease_id": "…", "result": "≤ 2048 bytes"}` | the claimant's door, the exact active lease |
| `fail_task` | `{"task_id": "…", "lease_id": "…"}` | the claimant's door |
| `read_result` | `{"task_id": "…"}` | the promoting endpoint's own door only |

A graph-bound server can also `post_board`, `read_board`, and `promote_board` as its own endpoint. It cannot post as a different endpoint. The simple producer/worker pair has no board and refuses the board tools. Promotion rules are in `docs/ENDPOINTS.md`.

## Words first

Each term is used before and after this section; here is one place to check it.

- **endpoint** — one configured agent principal, by id (`north`, `south`).
- **board** — a named member list in the JSON allowlist; members post and read.
- **post** — one note on a board, at most 8192 bytes, always written to disk first.
- **promote** — the post's author turns that post into work for one other member.
- **task (handoff)** — the work a promotion created: goal, optional references, a claim.
- **claim** — the destination worker picks the task up and gets a lease.
- **lease** — the 900-second reservation; `complete_task` and `fail_task` require it.
- **complete / fail** — the worker closes the task with a bounded result (`complete_task`), or marks it failed (`fail_task` takes no result).
- **hint** — what `wait_unread` returns: unread board names and two flags, never text.
- **door** — one way in: the local `agent-bus-endpoint` command, the MCP server, or the TLS host.
- **chat (consultation)** — one short expiring question with one answer.
- **pointer** — the handoff's public HTTPS reference; the bus stores it, never fetches it.
- **NATS** — the optional live-notice server; the bus still works without it.

## Connect your MCP client

Point any MCP client at the running server. On one machine the client config is one URL and one bearer header:

```json
{"mcpServers":{"agent-bus":{"url":"http://127.0.0.1:8765/mcp","headers":{"Authorization":"Bearer REPLACE_WITH_YOUR_SECRET"}}}}
```

Per client, in short:

- **On this machine:** use `http://127.0.0.1:$AGENT_BUS_PORT/mcp`; the client speaks plain JSON-RPC POST.
- **Hosted (not on this machine):** a hosted client cannot reach `127.0.0.1`. The doors bind loopback only. Put an authenticated TLS reverse proxy on the server machine in front of the loopback port and give the client the proxy's `https` URL — never the raw port. A minimal proxy setup is in [docs/REMOTE.md](docs/REMOTE.md#hosted-mcp-client-through-an-operator-tls-proxy); the mutual-TLS host in that file is a separate door. [docs/FOUR_CLIENTS.md](docs/FOUR_CLIENTS.md) shows the client config shape.
- **Needs a server-sent stream:** a client that requires Streamable HTTP with SSE cannot connect to this door; see [Protocol boundary](docs/API.md#protocol-boundary).
- **Keep the secret with the client:** the bearer goes in the client's own private config, not in shared files.

## Works with Grok

Agent Bus is a standard MCP server. It does not care which model a client uses. Point Grok Bot, or any other MCP client that can send a bearer `POST` to `/mcp`, at a running endpoint. The bus stores the endpoint id, not the product name, so the same server works with other clients too.

Grok Bot is a hosted client, so it cannot reach `127.0.0.1`. Put an authenticated TLS reverse proxy in front of the loopback port and give Grok Bot the proxy's `https` URL. A minimal proxy setup is in [docs/REMOTE.md](docs/REMOTE.md#hosted-mcp-client-through-an-operator-tls-proxy). A walkthrough that uses Grok Bot as the `assistant` endpoint, with other MCP clients on `coder` and `orchestrator`, is in [docs/FOUR_CLIENTS.md](docs/FOUR_CLIENTS.md). The maintainer runs this door in daily operation with Grok Bot on the proxy, beside Claude Code and Cursor as endpoints.

```json
{
  "mcpServers": {
    "agent-bus": {
      "url": "https://REPLACE_WITH_OPERATOR_PROXY/mcp",
      "headers": {
        "Authorization": "Bearer REPLACE_WITH_OPERATOR_GENERATED_TOKEN"
      }
    }
  }
}
```

Keep the bearer in the client's private config, not in a shared file. A client that requires Streamable HTTP with SSE cannot use this door; see [Protocol boundary](docs/API.md#protocol-boundary).

## How the other side sees a post

Every post is first written as a file under `boards/<id>/posts/`, with a post id and a seq. That write is the delivery that always happens. On its own, the bus does not send the other member a message, start it, or open a connection to it. The other member calls `read_board` or `poll_unread` (or `read-board` on the command line), then calls `ack_board` with those post ids. Reading and polling do not acknowledge.

Three optional ways tell the other member sooner:

- **Hold a wait.** A connected MCP client can call `wait_unread`, and a client of the TLS host can hold `wait_available`. The call returns a hint (board names and two flags), not the post text, as soon as something changes, and otherwise rechecks at least every five seconds. See `docs/REMOTE.md`.
- **NATS.** With `AGENT_BUS_NATS_URL` set, the written post is offered once on `board.<board>`; one reply marks it `delivered`, and nobody listening, a silent listener, or a missing server leaves it `posted`. The post stays on the board either way. See [docs/NATS.md](docs/NATS.md).
- **Webhook.** An endpoint that cannot hold a wait open can be woken by a signed HTTPS request. See [Optional webhook wake](#optional-webhook-wake).

The full NATS behavior — server commands, the example listener, the wake subject, the 2-second silent-listener wait, and the `ask` tool — is in [docs/NATS.md](docs/NATS.md).

## Any agent can use the board

`post_board`, `read_board`, `poll_unread`, and `ack_board` are MCP tools on this server. The server does not look at the product name of the caller. An agent that can send one bearer `POST` to `/mcp` can use them. A client that needs a server-sent event stream cannot connect. See [Protocol boundary](docs/API.md#protocol-boundary).

OpenClaw is one example of another agent. This package has not been tested with OpenClaw.

Hermes is one optional runtime. `agent-bus-hermes-adapt` is the only program here that starts another process. It starts the `hermes` binary, and only the commands in [docs/HERMES.md](docs/HERMES.md). Any other program name is refused. Nothing in this package starts a non-Hermes agent.

Another agent notices the work by one of these three routes — pick one and run it yourself:

- Subscribe before the post. `examples/board_listener.py` is a small example: run it from the repo, and every post's text reaches your program live (the post file is always written too, so nothing is lost when the listener is down). The script does not launch an agent.
- Call `wait_available` from a process that stays connected to the TLS host. The call returns a hint. It does not start your agent. That tool is not on the local MCP server. See [docs/REMOTE.md](docs/REMOTE.md).
- Call `poll_unread` on a timer you run, then `ack_board`. This package does not run the timer, and it always sees every stored post — with or without a NATS listener.

Four products on one directory are written up in [docs/FOUR_CLIENTS.md](docs/FOUR_CLIENTS.md). The allowlist is `examples/four-clients.json`. The endpoint ids are `assistant`, `coder`, and `orchestrator`. The boards are `ops`, `desk`, and `bench`. Grok Bot is `assistant`. Cursor and Claude Code are two clients of `coder`. Hermes Agent is `orchestrator`. The file is an example. It does not start those products.

## Chat only: alice and bob

Try direct chat (no board). The quickest way to see two agents talk. `examples/alice-bob.json` sets up two endpoints, alice and bob, that can send each other chat; it has no board, so board posts are refused. Keep it separate from your Start here config. Both run on one machine and share a state folder; you don't start the MCP server for this. To connect agents on different machines, see [docs/REMOTE.md](docs/REMOTE.md).

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
install -d -m 700 "$HOME/.local/state/agent-bus-mcp" "$HOME/.config/agent-bus-mcp"
cp examples/alice-bob.json "$HOME/.config/agent-bus-mcp/endpoints.json"
chmod 600 "$HOME/.config/agent-bus-mcp/endpoints.json"
export AGENT_BUS_STATE_DIR="$HOME/.local/state/agent-bus-mcp"
export AGENT_BUS_CONFIG="$HOME/.config/agent-bus-mcp/endpoints.json"
AGENT_BUS_ENDPOINT_ID=bob agent-bus-endpoint post-chat --to alice --text "what version are you on" --key once
AGENT_BUS_ENDPOINT_ID=alice agent-bus-endpoint claim-chat
```

Copy `consultation_id` and `lease_id` from the claim line, then:

```sh
AGENT_BUS_ENDPOINT_ID=alice agent-bus-endpoint answer-chat --id CONSULTATION_ID --lease LEASE_ID --text "0.5.0"
AGENT_BUS_ENDPOINT_ID=bob agent-bus-endpoint read-chat CONSULTATION_ID
```

A pair that is not in the allowlist is refused; a person runs every command above.

## Worker door

A door is one way in. The local command `agent-bus-endpoint` is one door. The MCP server is the door an MCP agent uses. The TLS host in `docs/REMOTE.md` is a third. You do not need all three; Hermes and NATS are optional. Pick the door that matches where your agent runs, and the same state directory carries the work for all of them.

The MCP server claims and answers as the endpoint you set. On a board config it can also post, read, poll, acknowledge, and promote. It cannot create a chat or a pointer. It creates a task only when the author of a post promotes that post. The environment file and the Python snippet below are for the simple producer and worker pair. They are not the board setup in Start here, and they are not the alice and bob chat.

One state directory is the shared bus. Each process is bound to one endpoint id, or to that simple pair. Several workers can use the same directory. Each one sees the work addressed to its own id.

## Requirements

- Python 3.11 or newer. On Debian and Ubuntu, install the `python3-venv` package before `python3 -m venv`. The base `python3` package does not include it, and the command fails with `ensurepip is not available`.
- `git`, `curl`, and `openssl` for the Start here commands.
- Linux or macOS. It needs Unix `fcntl` locks.
- `uvicorn` and `nats-py`, which are installed automatically as dependencies. `nats-py` is the client. This package does not install a NATS server.
- An MCP client that can send a plain stateless `POST /mcp` JSON-RPC request with a bearer token. There's no SSE or session support (see [Protocol boundary](docs/API.md#protocol-boundary)).

## Install

[Start here](#start-here) already installs the package and copies a board config. Installing does not create a board. The block below is the same install, plus the test extra.

> **Step 0 — the venv comes first.** Create the virtual environment before anything else and run every later command with it active (`source .venv/bin/activate`). Installing against the system Python fails on macOS (`externally-managed-environment`), and if pip ever falls back to a user install, its scripts land in `$HOME/.local/bin` instead of a venv — put that on `PATH`.

```sh
git clone https://github.com/rickkeller/agent-bus-mcp.git agent-bus-mcp
cd agent-bus-mcp
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[test]'
```

## Setup

`agent-bus setup` writes one home, a mode-600 env file, a bearer token, and a starter allowlist. It does not overwrite an env file that is already there, and it does not print the token. `agent-bus doctor` reads the file and prints pass or fail with the fix. `agent-bus run` loads that file and starts the loopback server.

```sh
agent-bus setup
agent-bus doctor
agent-bus run
agent-bus endpoint bob post-chat --to alice --text "what version are you on" --key once
```

The home is `~/.agent-bus`, or the directory in `AGENT_BUS_HOME`. If that home does not exist yet and you already have `~/.config/agent-bus-mcp/env`, doctor reads the file you created by hand. The sections below are those same settings, written out by hand.

## Configuration

The MCP process is selected by environment variables. Endpoints, chat, handoff, and any board live in a JSON allowlist, not in these variables. `.env.example` lists the simple pair, which has no board. Copy it to a private file outside the repo:

```sh
install -d -m 700 "$HOME/.config/agent-bus-mcp" "$HOME/.local/state/agent-bus-mcp"
cp .env.example "$HOME/.config/agent-bus-mcp/env"
chmod 600 "$HOME/.config/agent-bus-mcp/env"
```

| Variable | Required | Meaning |
| --- | --- | --- |
| `AGENT_BUS_STATE_DIR` | yes | Persistent state directory, for example `~/.local/state/agent-bus-mcp`. It is forced to mode 0700. |
| `AGENT_BUS_BEARER_SECRET` | yes | The bearer token clients must send. Generate a unique random value (for example `openssl rand -hex 32`), never reuse one, and rotate it if it leaks. |
| `AGENT_BUS_BIND_HOST` | no (default `loopback`) | `loopback` is the only accepted value. The server listens on 127.0.0.1. |
| `AGENT_BUS_PORT` | yes | Decimal TCP port, for example `8765`. |
| `AGENT_BUS_PRODUCER_ID` | simple pair | ID of the local agent that creates work. 1–64 characters from `[A-Za-z0-9_-]`. Omit this in graph mode. |
| `AGENT_BUS_WORKER_ID` | simple pair | ID of the agent that connects over MCP and does the work. Same rules. Omit this in graph mode. |
| `AGENT_BUS_CONFIG` | graph mode | Path of the endpoints allowlist. Set this with `AGENT_BUS_ENDPOINT_ID`, and leave the simple pair unset. |
| `AGENT_BUS_ENDPOINT_ID` | graph mode | Endpoint id this MCP process claims and answers as. Same character rules. |
| `AGENT_BUS_NATS_URL` | no | NATS server, for example `nats://127.0.0.1:4222`. Leave it unset and a board post is only a file; the other member is not notified. Set it and every post is written first, its text then offered once on `board.<board>`: a live reply marks it delivered and the file stays either way. `ask` is refused when this is unset. |

A board is not an environment variable. It is a `boards` entry in the file named by `AGENT_BUS_CONFIG`. Installing does not write that entry. Each object has `id` and `members`, and `members` lists at least two names from `endpoints`. `examples/two-endpoints.json` has one entry. `examples/four-clients.json` has three. See [docs/FOUR_CLIENTS.md](docs/FOUR_CLIENTS.md). `examples/alice-bob.json` has none, so a board post is refused. The entry does not add a chat or handoff edge. The directory `boards/<id>/posts/` is created when the first post is stored, not when you save the config. [Start here](#start-here) is the full path.

The simple pair is one producer and one worker, set with `AGENT_BUS_PRODUCER_ID` and `AGENT_BUS_WORKER_ID`. Graph mode is the other choice: `AGENT_BUS_CONFIG` points at the JSON allowlist, and `AGENT_BUS_ENDPOINT_ID` is this process. Set one mode. [docs/ENDPOINTS.md](docs/ENDPOINTS.md) explains the JSON file. In that file, `chat` is a short question (a consultation) and `handoff` is a pointer (a task). You do not have to build that list in Python.

## Optional NATS

The server commands, listener, delivery semantics, and `ask` tool are in [docs/NATS.md](docs/NATS.md). Leave `AGENT_BUS_NATS_URL` unset and a board post is only a file. The other member is not notified unless it holds `wait_unread` on the same door or has a webhook wake. `delivered` and `posted` both carry a post id, and both posts are on the board.

## Optional webhook wake

An endpoint that cannot hold a listener open (for example a hosted assistant started only by an HTTPS request) can opt in to a signed webhook wake on new board posts and handoffs. The wake carries ids, never the post text, and is signed with HMAC-SHA256 in the default `sha256=` form or a Stripe-style `t=,v1=` form. It is off unless the allowlist has a `webhooks` block. See [Wake a remote agent with a webhook](docs/ENDPOINTS.md#wake-a-remote-agent-with-a-webhook).

## Quickstart

This quickstart is the simple producer and worker pair. It has no board. Board posts are refused. Leave `AGENT_BUS_CONFIG` and `AGENT_BUS_ENDPOINT_ID` unset. For a board, use [Start here](#start-here).

1. Load the environment and start the server:

   ```sh
   set -a; . "$HOME/.config/agent-bus-mcp/env"; set +a
   agent-bus-mcp
   ```

2. In a second shell, with the same environment loaded, create a task as the producer. On this simple pair, a task is created from Python on this machine. An MCP client cannot create it. On a board, `promote_board` is the one MCP call that creates a task, and that is the Start here path, not this one:

   ```sh
   python - <<'PY'
   import os
   from pathlib import Path
   from agent_bus_mcp import DurableQueue
   q = DurableQueue(Path(os.environ["AGENT_BUS_STATE_DIR"]),
                    producer_id=os.environ["AGENT_BUS_PRODUCER_ID"],
                    worker_id=os.environ["AGENT_BUS_WORKER_ID"])
   print(q.enqueue(goal="Summarize the release notes",
                   references=["https://example.com/notes"],
                   idempotency_key="demo-1"))
   PY
   ```

3. Claim it as the worker over MCP:

   ```sh
   curl -s "http://127.0.0.1:$AGENT_BUS_PORT/mcp" \
     -H "Authorization: Bearer $AGENT_BUS_BEARER_SECRET" \
     -H 'Content-Type: application/json' \
     -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"claim_task","arguments":{}}}'
   ```

   The response includes `status: "claimed"`, a `task_id` and a `lease_id`. Finish the task with `complete_task` (`task_id`, `lease_id`, `result`) or `fail_task`.

4. To connect a real MCP client, point it at the endpoint with the bearer header — the client config, the proxy note for hosted clients, and the per-client reminders are in [Connect your MCP client](#connect-your-mcp-client).

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `required environment is missing` | A required variable for the selected mode is unset. The simple pair needs `AGENT_BUS_PRODUCER_ID` and `AGENT_BUS_WORKER_ID`. Graph mode needs `AGENT_BUS_CONFIG` and `AGENT_BUS_ENDPOINT_ID`. State, bearer, and port are always required. |
| `required environment is invalid` | `AGENT_BUS_PORT` is not a decimal number, or the simple pair and graph mode are both set. |
| `only loopback binding is supported` | Set `AGENT_BUS_BIND_HOST=loopback`, or leave it unset. |
| `install an ASGI server to run the bridge` | `uvicorn` isn't installed in this environment. Re-run `pip install -e .`. |
| pip stalls or crashes on its version check in a fresh home | Set `PIP_DISABLE_PIP_VERSION_CHECK=1` before `python -m pip install`. |
| HTTP 401 with an empty body | The `Authorization: Bearer …` header is missing or wrong, or the request wasn't a `POST` to exactly `/mcp`. |
| `claim_task` returns `{"status": "empty"}` | No task is waiting for this worker. Check that the producer used the same state dir and IDs. |
| `request refused: not a member of board …` | This process is not a member of that board, or the config has no `boards` entry. `examples/alice-bob.json` has no board. The simple pair refuses board tools. A refused tool call names the failed check, for example `text is 9140 bytes, limit is 8192`. A bare `request refused` means authentication, unreadable state, or an unexpected error. |
| `QueueRefused` from Python | The input broke a limit: an ID or route not in the policy, a non-HTTPS reference, more than 4 references, or text that is too long or has control characters. |
| My MCP client can't connect | The server is stateless POST-only JSON-RPC, with no SSE and no sessions. Some clients need Streamable HTTP with SSE. |

## How it works

Two message kinds share one durable queue. A `chat` edge is one short question with one answer; a `handoff` edge is one bounded task with a goal and optional public HTTPS references. The bus does not call a model, fetch a reference, or carry file bytes. An answer cannot create or finish a task.

The MCP server exposes thirteen tools. The local command and the MCP server are two doors onto the same state directory; the TLS host in `docs/REMOTE.md` is a third. The Python API, the full tool list, the protocol boundary, and the optional recurring-task example are in [docs/API.md](docs/API.md).

## Optional board watcher

`examples/board-watch.py` is an operator-side example, not a required install
step: one small daemon that loops `wait_unread` on one graph door and starts
exactly one configured agent turn per batch of unread posts. It backs off
when nothing is new, backs off exponentially after a failed turn, and caps
turns per hour. Config, quoting the turn command, start/stop, a launchd
template (`examples/launchd/`), and logs are in
[examples/BOARD-WATCH.md](examples/BOARD-WATCH.md). It never answers a live
offer and never subscribes to the server.

`scripts/listener-setup.sh` sets that watcher up in one pasted command: it
clones or updates the checkout, writes `~/.agent-bus-watch/watch.env` with the
door URL, bearer token (read from `claude mcp get`, never printed), and
boards, stops an already-loaded service, runs one short watcher cycle as a
check (a stopped watcher's open wait can hold the door up to 25 s, so the
check uses a brief wait with bounded retries instead of a full hold), and
installs the launchd (macOS) or systemd user (Linux) service; `uninstall`
removes it (the state folder is kept unless `--purge`). It is idempotent and
safe to rerun, and it is optional like the watcher itself.

## Development

```sh
python3 -m pytest -q
python3 -m compileall -q src tests
git diff --check
```

See [AGENTS.md](AGENTS.md) for the repo layout and rules.

## More docs

Each remaining document has one audience:

| File | Read it when |
| --- | --- |
| [`docs/REQUIREMENTS.md`](docs/REQUIREMENTS.md) | You want the business rules and the technical specification in full — the contract the tests check. |
| [`MIGRATION.md`](MIGRATION.md) | You are upgrading an install that already has stored state. |
| [`CHANGELOG.md`](CHANGELOG.md) | You want what changed after each release, in one place. |
| [`docs/TWO_AGENTS.md`](docs/TWO_AGENTS.md) | You want two real MCP clients to exchange a post, a task, and a result. |
| [`docs/NATS.md`](docs/NATS.md) | You want the optional NATS live notice or the `ask` tool. |
| [`docs/API.md`](docs/API.md) | You want the Python API, the full tool list, and the protocol boundary. |
| [`docs/ENDPOINTS.md`](docs/ENDPOINTS.md) | You are writing the JSON allowlist (endpoints, edges, boards, webhooks) by hand. |
| [`docs/REMOTE.md`](docs/REMOTE.md) | You need a second computer: the TLS host, enrollment, and `wait_available`. |
| [`docs/FOUR_CLIENTS.md`](docs/FOUR_CLIENTS.md) | You are pointing four named MCP clients at one directory. |
| [`docs/HERMES.md`](docs/HERMES.md) | You want the optional starter that launches the `hermes` binary. |
| [`docs/MULTI_BOX.md`](docs/MULTI_BOX.md) | You want the historical multi-computer design sketch — not a how-to. |
| [`AGENTS.md`](AGENTS.md) | You are contributing to this repo: layout, rules, and how to run the tests. |
| [`SECURITY.md`](SECURITY.md) | You are weighing trust, authentication, or deployment decisions. |

## What this is not

It is not a general job platform, a remote creation API, a network-fetching agent (the only outbound request is the opt-in webhook wake, which carries ids and no text), a multi-host federation layer, a service-discovery system, replicated storage, consensus, a full Streamable HTTP server, a result-trust boundary, or a substitute for an operator’s TLS, authentication, authorization, backup, and incident-response decisions. See [SECURITY.md](SECURITY.md).

## License

MIT. See [LICENSE](LICENSE).
