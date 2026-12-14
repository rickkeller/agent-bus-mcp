# Agent Bus API and protocol reference

This is the detail behind the README's "How it works" summary. The board
path in Start here does not need any of it. NATS and Hermes stay optional.

## Two ways to use it

An edge is one allowed direction: one endpoint may send one kind of message
to another. In the JSON allowlist, `chat` is a consultation and `handoff` is
a task.

- **Quick question:** a `chat` edge asks for one short piece of advice, such
as “Which heading is clearer?” The question expires, its addressed adviser
may answer it once, and nothing is carried out automatically.
- **Formal task:** a `handoff` edge hands off a bounded job with a goal and
optional public web references. Its addressed worker claims it, then marks
it completed or failed. A coding request is this formal task, created only
by the local producer through `submit_coding_request`. It is not an advice
question, and it is not an MCP tool.

For example, an agent preparing a weekly update can ask, “Should the risks
be a table or a short list?” The adviser can answer, “Use a short list for
three items.” If someone then wants the report changed, the operator
explicitly creates a normal task. The answer itself cannot make the change.

A quick question has no structured fields for file or web references,
payloads, execution scope, attachments, a caller-selected source or return
route, task completion, or delivery authority. The local producer selects
only a policy-allowed destination. Do not put commands or credentials in
free text. An answer cannot create or finish a task. Remote clients cannot
create questions or ordinary tasks through this server. A graph-bound
server can post on a member board. That post is not work. Only
`promote_board`, called as the post's author, creates the one handoff.

## How the boundary works

Agent Bus MCP is a small, vendor-neutral, MIT-licensed Python package.
`RoutePolicy` declares configured agents and a closed set of directional
edges; every edge separately allows formal tasks, advice-only consultations,
or both. Principal identities are exact built-in strings of 1–64 ASCII
letters, digits, `_`, or `-`; non-ASCII identities are refused rather than
normalized. Each `DurableQueue` API object is bound to one configured
principal, so callers cannot supply a source or worker identity in enqueue,
claim, read, answer, or finish calls. The exact graph is persisted with the
private state root.

Task and consultation records use separate directories. Idempotency is
namespaced by mode, source, and destination. A single process lock, atomic
JSON replacement, file and directory `fsync`, expiring leases, and lease
fencing make state transitions durable and predictable.

The MCP worker surface exposes thirteen tools:

- `claim_task`, `complete_task`, `fail_task`, and `read_result` for formal
  work. `read_result` returns one promoted task's status and stored result
  only to the endpoint that promoted the post which created that task.
  Every other endpoint is refused. A task that was not promoted from a
  board is refused. The result text is not part of `wait_available`.
- `claim_question` and `answer_question` for advice-only consultations.
- `post_board`, `read_board`, `poll_unread`, `ack_board`, `wait_unread`, and
  `promote_board` for a graph-bound member. A board post is at most 8192
  bytes and is always written: a live NATS answer marks it delivered but
  never removes it. A refused tool call keeps JSON-RPC code `-32600` and
  names the failed check; it does not echo the refused text. Reading and
  polling do not acknowledge. Own posts are not unread. `ack_board` names
  the posts that stop being unread. Each page has at most 20 posts.
  `wait_unread` holds one call up to 25 seconds for a hint of unread boards,
  a claimable task, or a held lease; it never reads, acks, or claims. With
  `AGENT_BUS_NATS_URL` set, the written text is also offered once on
  `board.<board>`; a live answer returns `delivered` with the same post id,
  and nobody listening, a timeout, or a missing server returns `posted`.
  The simple pair refuses these six.
- `ask` sends one question on subject `ask.<work>` over NATS request/reply
  and waits for one answer. It needs `AGENT_BUS_NATS_URL`. It does not
  create a board post, a task, or a consultation. A spaced work name is
  refused. Nobody listening returns `no_responders` at once.

Each bearer-authenticated `MCPApplication` wraps one principal-bound queue
object. MCP calls cannot choose or override source, worker, agent, or author
identities. No tool fetches URLs, opens files, runs a shell command, or
routes to another worker. A consultation or an ordinary task is still
created only by the local process. `promote_board` is the one MCP call that
creates a task, and only from a post that bound endpoint authored.

## Connect installed endpoints

An installed program does not have to use one fixed product name. Copy
`examples/endpoints.json`, keep the names you want, and delete the rest. That
file has no `boards` entry. A board post with it is refused. For a board, use
the README's Start here and `examples/two-endpoints.json`. `chat` is one
expiring message. `handoff` is one public HTTPS pointer. The bus does not
call a model, fetch the pointer, or carry file bytes.

Each endpoint is a local process. Set `AGENT_BUS_STATE_DIR` to one shared
directory, `AGENT_BUS_CONFIG` to that file, and `AGENT_BUS_ENDPOINT_ID` to
this process. A message cannot name a different sender.

```sh
AGENT_BUS_ENDPOINT_ID=bob agent-bus-endpoint post-chat --to alice --text "what version are you on" --key once
AGENT_BUS_ENDPOINT_ID=alice agent-bus-endpoint claim-chat
AGENT_BUS_ENDPOINT_ID=alice agent-bus-endpoint answer-chat --id CONSULTATION_ID --lease LEASE_ID --text "0.5.0"
AGENT_BUS_ENDPOINT_ID=bob agent-bus-endpoint read-chat CONSULTATION_ID
```

A pair that is not in the file is refused. Dave to Carol, Carol to Eve, and
Eve to Carol are the same commands with different ids. The MCP server still
cannot create a chat or a pointer. Those stay on this local command.

## Consultation API

The local producer asks and reads questions through `DurableQueue`:

```python
from pathlib import Path
from agent_bus_mcp import DurableQueue, RoutePolicy

policy = RoutePolicy(
    agents={"controller", "worker_a", "worker_b", "advisor"},
    routes={
        ("controller", "worker_a"): {"task"},
        ("controller", "worker_b"): {"task"},
        ("controller", "advisor"): {"consultation"},
    },
)
controller = DurableQueue(
    Path("state/agent-bus"), policy=policy, agent_id="controller"
)
question = controller.ask_question(
    destination_id="advisor",
    question="Would a table be clearer here?",
    origin_ref="weekly-update-17",
    idempotency_key="weekly-update-17-layout",
    expires_in_seconds=3600,
)
answer = controller.read_answer(question["consultation_id"])
```

A consultation binds its generated ID, policy-derived producer and worker
IDs, caller-provided origin reference, idempotency key, question, creation,
claim and answer timestamps, expiry, status, lease, and terminal answer.
Retrying `ask_question` with the same mode/source/destination/idempotency
key returns the original record. Questions and answers are each limited to
2048 UTF-8 bytes; origin references are limited to 256 bytes; expiry must be
1–86400 seconds. Text containing disallowed control characters is refused.

For a simple or existing two-agent deployment, pass both identities
explicitly. This constructs a one-edge compatibility policy that allows
both modes:

```python
queue = DurableQueue(
    Path("state/agent-bus"),
    producer_id="example_producer",
    worker_id="example_worker",
)
```

When an older state directory has records but no `policy.json`, the first
graph-mode open admits it only if every stored task edge allows `task` and
every stored consultation edge allows `consultation`. Any absent edge or
mode refuses the whole open before policy creation or record mutation. A
fresh install has no such directory.

`claim_question` returns `status=empty` or a claimed question with its
`consultation_id`, `origin_ref`, `question`, consultation expiry, lease ID,
and lease expiry. A lease lasts at most 900 seconds and never extends beyond
the question expiry. An expired lease may be reclaimed with a new fence
while the question remains live. `answer_question` requires the exact live
lease and one bounded answer. Wrong identities or leases, expired questions
or leases, and every second answer are refused. The error names the failed
check and does not include the refused text.

## Formal task API

A bound local producer calls `enqueue` with a policy-allowed
`destination_id`, a bounded goal, zero to four syntactically public-HTTPS
references, and an idempotency key. When its source has exactly one task
destination, `destination_id` may be omitted for compatibility. The
addressed MCP worker calls `claim_task`, then either `complete_task` with a
result of at most 2048 bytes or `fail_task` without a result.

`claim_task` returns `status=empty` or a task with a 900-second lease.
Expired task leases may be reclaimed with a new fence. Terminal task calls
refuse stale or mismatched leases; an exact retry returns
`already_completed` or `already_failed`.

## Protocol boundary

The authenticated endpoint is stateless `POST /mcp` JSON-RPC. It accepts one
request per POST and rejects batches. Notifications without an `id` receive
HTTP 202 with an empty body. A valid bearer on `GET /mcp` receives HTTP 405
with `Allow: POST`. A missing or wrong bearer is still HTTP 401. It supports
`initialize`, `ping`, `tools/list`, and calls to the thirteen tools above.

This is intentionally not full Streamable HTTP: there are no sessions, SSE
streams, resumability, server-initiated messages, or heartbeats. One MCP
application serves one bound worker principal; multiple policy agents do
not turn this adapter into a federated or multi-host transport. Confirm
that the selected MCP client can use this stateless POST-only contract.

Every tool response includes both ordinary MCP text content and the same
object as structured content:

```json
{"result":{"content":[{"type":"text","text":"{\"status\":\"empty\"}"}],"structuredContent":{"status":"empty"}}}
```

## Optional recurring-task example

The checked-in public-research manifest is an example formal-task producer,
not the product. It remains explicitly bound to the producer and worker IDs
supplied on its command line. Its reference uses the reserved `.invalid`
domain and is never fetched by this package. The included user-service
examples load `%h/.config/agent-bus-mcp/env` and preserve state at
`%h/.local/state/agent-bus-mcp`.

```sh
agent-bus-public-research --cadence weekly --state-dir "$HOME/.local/state/agent-bus-mcp" --producer-id example_producer --worker-id example_worker
```

Review and adapt the example service files before enabling them in any
environment.
