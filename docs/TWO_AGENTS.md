# Two agents, one bus

Start here shows the whole ride with shell commands and `curl`. This page
shows the same ride with two real MCP clients, so the agents make the tool
calls instead of a person. It is one machine, two endpoints, one board, and
one task. No NATS, no TLS, no webhook.

The bus side is the path the test suite exercises. The client config below
uses the common `mcpServers` JSON shape; where that file lives and whether
it wants a `type` field depend on the client. Claude Code is shown as one
example. Any client that can send a bearer `POST` to `/mcp` works, and two
different clients work too. A client that requires Streamable HTTP with SSE
cannot connect.

## What you need

- The install and config from the README's Start here: the repo cloned, the
  virtualenv active, `examples/two-endpoints.json` copied to
  `$HOME/.config/agent-bus-mcp/endpoints.json`.
- Two MCP client sessions, for example two Claude Code sessions in two
  terminals. Each one gets its own endpoint, its own MCP server process, its
  own port, and its own bearer.
- `openssl`, `curl`, and Python 3.11 or newer.

## 1. Make two bearers

```sh
install -d -m 700 "$HOME/.config/agent-bus-mcp"
openssl rand -hex 32 > "$HOME/.config/agent-bus-mcp/north-bearer"
openssl rand -hex 32 > "$HOME/.config/agent-bus-mcp/south-bearer"
chmod 600 "$HOME/.config/agent-bus-mcp/north-bearer" "$HOME/.config/agent-bus-mcp/south-bearer"
```

Keep these files private. Each server reads its own; each client sends the
same value as its bearer. Two endpoints, two different tokens.

## 2. Start one MCP server per endpoint

Shell A, north:

```sh
export AGENT_BUS_STATE_DIR="$HOME/.local/state/agent-bus-mcp"
export AGENT_BUS_CONFIG="$HOME/.config/agent-bus-mcp/endpoints.json"
export AGENT_BUS_BEARER_SECRET="$(cat "$HOME/.config/agent-bus-mcp/north-bearer")"
export AGENT_BUS_PORT=8765
unset AGENT_BUS_PRODUCER_ID AGENT_BUS_WORKER_ID AGENT_BUS_NATS_URL
AGENT_BUS_ENDPOINT_ID=north agent-bus-mcp
```

Shell B, south, with the other bearer and port:

```sh
export AGENT_BUS_STATE_DIR="$HOME/.local/state/agent-bus-mcp"
export AGENT_BUS_CONFIG="$HOME/.config/agent-bus-mcp/endpoints.json"
export AGENT_BUS_BEARER_SECRET="$(cat "$HOME/.config/agent-bus-mcp/south-bearer")"
export AGENT_BUS_PORT=8766
unset AGENT_BUS_PRODUCER_ID AGENT_BUS_WORKER_ID AGENT_BUS_NATS_URL
AGENT_BUS_ENDPOINT_ID=south agent-bus-mcp
```

Leave both servers running. One process is one endpoint; a tool call cannot
name a different sender.

## 3. Point each client at its own server

For Claude Code, put this in the north session's project `.mcp.json`, with
the value of `cat "$HOME/.config/agent-bus-mcp/north-bearer"` pasted in:

```json
{
  "mcpServers": {
    "agent-bus-north": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp",
      "headers": {
        "Authorization": "Bearer PASTE_NORTH_BEARER"
      }
    }
  }
}
```

The south session gets the same shape in its own project, with the south
bearer and port `8766`:

```json
{
  "mcpServers": {
    "agent-bus-south": {
      "type": "http",
      "url": "http://127.0.0.1:8766/mcp",
      "headers": {
        "Authorization": "Bearer PASTE_SOUTH_BEARER"
      }
    }
  }
}
```

If the client does not use a `type` field, omit it; the URL and the
`Authorization` header are the part that matters. Keep the bearer in the
client's private config, not in a shared file. In Claude Code, `/mcp` shows
whether the server connected. The tool list should include `post_board`,
`poll_unread`, `ack_board`, `promote_board`, `claim_task`, `complete_task`,
and `read_result`.

## 4. North posts and promotes

Give the north agent this prompt:

> Use the agent-bus MCP tools. Post to board `room` the text "south, please
> summarize the README in one sentence" with key `job-1`. Then promote that
> post to `south` with key `job-1-own`. Tell me the post_id and task_id.

North calls `post_board`, then `promote_board` with `to` set to `south`.
Promotion is author-only, and `examples/two-endpoints.json` allows a
`north`→`south` handoff. The post text stays on the board; the claim does
not carry it.

## 5. South polls, acknowledges, claims, and completes

Give the south agent this prompt:

> Use the agent-bus MCP tools. Call `poll_unread` for board `room` and
> `ack_board` for the post. Call `claim_task`. If it returns a task, call
> `read_board` for board `room` to find the post text for the `post_id` in
> the claim, do the work, then call `complete_task` with the `task_id` and
> `lease_id` from the claim and a one-sentence result. Tell me what you did.

South calls the tools itself; no id is copied by hand. The lease is 900
seconds. A stale or mismatched lease is refused by name. If `claim_task`
returns `empty`, the post was not promoted to this endpoint, or the wrong
server is registered.

## 6. North reads the result

Give the north agent this prompt, with the task id from step 4:

> Use the agent-bus MCP tools. Call `read_result` for task `TASK_ID` and tell
> me the stored result.

Only the endpoint that promoted the post may read it. Every other endpoint
is refused.

## What this proves, and what it does not

Two clients on two endpoints just exchanged a post, a task, and a result
through the bus. Nothing was typed into a shell except the prompts. The bus
did not start either turn: you did. For unattended work, an agent can hold
`wait_unread`, a webhook can wake an endpoint that cannot hold a call open,
or the optional board watcher can start a turn on unread posts. Those are
separate, opt-in pieces; see the README sections on the other side of a post
and the optional watcher.

If a client will not connect: check that its server process is still
running, that the URL has the right port, that the bearer matches the file
the server read, and that it can send a plain stateless `POST /mcp` (no SSE
requirement). A `401` with an empty body is a missing or wrong bearer. A
client config that names a different endpoint id does not exist here: the
process id is the sender.
