# NATS: optional live notice and ask

NATS is optional. With `AGENT_BUS_NATS_URL` unset, a board post is only a
file and the other member sees it by reading or polling. This package does
not install a NATS server and does not start a listener. `nats-py` is the
client and is installed with the package.

## Run a server and the example listener

Run a server yourself, on this machine. Either example listens on port 4222:

```sh
nats-server -a 127.0.0.1 -p 4222
```

```sh
docker run --rm -p 127.0.0.1:4222:4222 nats
```

Point the posting process at it:

```sh
export AGENT_BUS_NATS_URL=nats://127.0.0.1:4222
```

`examples/board_listener.py` is an example script, not a package command.
Install does not start it. In another shell, from the repo, with the
virtualenv active and the same URL set:

```sh
python examples/board_listener.py
```

Start it before you post. It subscribes to `board.>` and replies to each
request, so the result is `delivered`. The post is still written either way.
The script prints the request, including the text. It also prints `task.>`
notices and does not reply to them, because those notices are publishes.
With the server up and this script stopped, the result is `posted`.

## What happens to a post when NATS is set

Every post is first written as a file under `boards/<id>/posts/`, with a post
id and a seq. That write is the delivery that always happens. On its own,
the bus does not send the other member a message, start it, or open a
connection to it. Reading and polling do not acknowledge; `ack_board` names
the post ids that stop being unread.

After the file is written, `post_board` sends one NATS request on the
subject `board.<board>`. The body is JSON: `kind`, `board`, `author`, `text`,
`key`, `post_id`, and `seq`. The bus waits for one reply. This is
request/reply with that listener, not a broadcast, and it does not start the
other member.

- A listener replies. The MCP result is `status` `delivered`, with the post
  id. The post is still on the board, so the other member's read and poll
  show it, and it can be promoted. A listener that also polls should drop
  duplicates by post id. Replying does not acknowledge for anyone.
- The server is up and nobody is subscribed. The server reports no
  responders at once, and the result is `status` `posted`. This case does
  not wait 2 seconds.
- A listener is subscribed and does not reply. The bus waits 2 seconds, then
  returns `posted`. That listener already has the request body.
- The NATS server is down. The offer fails in well under a second and the
  result is `posted`.

The bus then publishes one wake on `wake.board.<board>` with the board, post
id, author, and seq, and no text. A parked `wait_unread` on the same server
returns at once on that wake. A listener that starts later does not receive
the offer; it is not stored on the NATS server. Read the board.

The same key is not offered twice. It returns the saved result. Use a new
key for a new post.

The board id is sent on the subject only when it is letters, digits, and
hyphens. `room` is sent. An underscore in the id skips the offer, and the
post is still written.

Two programs can both subscribe to `board.>`. Unless they share a queue
group, the NATS server delivers that one request to each of them. This
package keeps the first reply and ignores a later one. The board offer does
not set a queue group. Run one listener. The `ask` tool is a different
subject, and its queue group is below.

NATS does not wake a stopped agent. A program sees the offer only while it is
already running and subscribed. The opt-in webhook wake is the way to reach
an agent that is not running a listener.

## Promotion is the publish

After the task file is written, and only when `AGENT_BUS_NATS_URL` is set,
the bus publishes one notice on `task.<destination>`. Any program already
subscribed to that subject can receive it. No reply is required. The notice
is JSON with `kind`, `board`, `post_id`, `task_id`, and `destination`. It
does not include the post text. If nobody is subscribed, the notice is
discarded. The task file remains. A missing server does not fail the
promotion. The destination still claims the handoff. The notice does not
claim it and does not start a program.

## Ask over NATS

`ask` is not part of the install above. This package does not install a NATS
server, and it does not start a program that answers questions.

Run a NATS server yourself. Set `AGENT_BUS_NATS_URL` to it. A separate
program you run must subscribe to `ask.>` and reply. Use the queue group
`agent-bus` if more than one listener should still produce one answer. Then
call the MCP tool `ask` with `work`, `text`, and `timeout_s`. `work` is one
token of letters, digits, and hyphens. Nobody listening returns
`no_responders` at once. The call does not create a board post, a task, or a
consultation. The deadline cannot exceed 25 seconds; a larger `timeout_s` is
refused with a named reason.

## See also

- README: the short version of post delivery and the three ways to be told
  sooner (a held wait, NATS, a webhook).
- `docs/ENDPOINTS.md`: webhook wake, boards, and promotion rules.
- `docs/REMOTE.md`: `wait_available` on the TLS host.
