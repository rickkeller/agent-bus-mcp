"""A new post or promotion publishes one wake. The text stays in the file."""

import asyncio
import json
import threading
import time
from pathlib import Path

import nats
import pytest

from agent_bus_mcp.endpoints import open_endpoint, post_board, promote_board

def _pair(tmp_path: Path) -> Path:
    path = tmp_path / "endpoints.json"
    path.write_text(
        json.dumps(
            {
                "endpoints": ["north", "south"],
                "allow": [{"from": "north", "to": "south", "kinds": ["chat", "handoff"]}],
                "boards": [{"id": "pair", "members": ["north", "south"]}],
            }
        ),
        encoding="utf-8",
    )
    return path


def _collect(url: str, subject: str, received: list[bytes], ready: threading.Event, stop: threading.Event) -> None:
    async def run() -> None:
        connection = await nats.connect(servers=[url])

        async def save(message) -> None:
            received.append(message.data)

        await connection.subscribe(subject, cb=save)
        await connection.flush()
        ready.set()
        while not stop.is_set():
            await asyncio.sleep(0.05)
        await connection.close()

    asyncio.run(run())


def _answer(url: str, subject: str, seen: list[bytes], ready: threading.Event, stop: threading.Event) -> None:
    async def run() -> None:
        connection = await nats.connect(servers=[url])

        async def take(message) -> None:
            seen.append(message.data)
            if message.reply:
                await message.respond(b"ok")

        await connection.subscribe(subject, cb=take)
        await connection.flush()
        ready.set()
        while not stop.is_set():
            await asyncio.sleep(0.05)
        await connection.close()

    asyncio.run(run())


def test_an_answered_offer_still_writes_the_post(tmp_path: Path, nats_url: str) -> None:
    config = _pair(tmp_path)
    north = open_endpoint(tmp_path / "state", config, "north")
    seen: list[bytes] = []
    ready, stop = threading.Event(), threading.Event()
    thread = threading.Thread(target=_answer, args=(nats_url, "board.pair", seen, ready, stop))
    thread.start()
    assert ready.wait(5)
    posted = post_board(
        north,
        config=config,
        board="pair",
        text="the report text goes to the subscriber",
        key="once",
        notify_url=nats_url,
    )
    stop.set()
    thread.join(5)
    assert posted["delivered"] == "live"
    assert posted["post_id"].startswith("post_")
    assert type(posted["seq"]) is int and posted["seq"] >= 1
    saved = json.loads(
        (tmp_path / "state" / "boards" / "pair" / "posts" / f"{posted['post_id']}.json").read_text()
    )
    assert saved["text"] == "the report text goes to the subscriber"
    assert b"report text" in seen[0]
    again = post_board(
        north,
        config=config,
        board="pair",
        text="the report text goes to the subscriber",
        key="once",
        notify_url=nats_url,
    )
    assert again["delivered"] == "live"
    assert again["post_id"] == posted["post_id"]
    offers = [payload for payload in seen if b"report text" in payload]
    assert len(offers) == 1


def test_the_same_key_offers_once_only(tmp_path: Path, nats_url: str) -> None:
    config = _pair(tmp_path)
    north = open_endpoint(tmp_path / "state", config, "north")
    seen: list[bytes] = []
    ready, stop = threading.Event(), threading.Event()
    thread = threading.Thread(target=_answer, args=(nats_url, "board.pair", seen, ready, stop))
    thread.start()
    assert ready.wait(5)
    first = post_board(north, config=config, board="pair", text="offer once", key="once", notify_url=nats_url)
    stop.set()
    thread.join(5)
    ready, stop = threading.Event(), threading.Event()
    thread = threading.Thread(target=_answer, args=(nats_url, "board.pair", seen, ready, stop))
    thread.start()
    assert ready.wait(5)
    second = post_board(north, config=config, board="pair", text="offer once", key="once", notify_url=nats_url)
    stop.set()
    thread.join(5)
    assert first["post_id"] == second["post_id"]
    assert sum(1 for payload in seen if b"offer once" in payload) == 1


def test_nobody_listening_writes_the_board(tmp_path: Path, nats_url: str) -> None:
    config = _pair(tmp_path)
    north = open_endpoint(tmp_path / "state", config, "north")
    posted = post_board(
        north,
        config=config,
        board="pair",
        text="nobody was listening",
        key="once",
        notify_url=nats_url,
    )
    assert posted["post_id"].startswith("post_")
    assert posted["text"] == "nobody was listening"
    assert posted["delivered"] == "board"
    saved = json.loads((tmp_path / "state" / "boards" / "pair" / "posts" / f"{posted['post_id']}.json").read_text())
    assert saved["text"] == "nobody was listening"


def test_nats_up_with_no_subscriber_writes_the_post_at_once(tmp_path: Path, nats_url: str) -> None:
    """The offer is offered to nobody: no_responders, post written, no error."""
    config = _pair(tmp_path)
    north = open_endpoint(tmp_path / "state", config, "north")
    posted = post_board(
        north,
        config=config,
        board="pair",
        text="no subscriber anywhere",
        key="quiet",
        notify_url=nats_url,
    )
    assert posted["delivered"] == "board"
    assert posted["post_id"].startswith("post_")
    assert (tmp_path / "state" / "boards" / "pair" / "posts" / f"{posted['post_id']}.json").exists()


def test_a_written_post_publishes_one_observer_wake_without_text(tmp_path: Path, nats_url: str) -> None:
    config = _pair(tmp_path)
    north = open_endpoint(tmp_path / "state", config, "north")
    received: list[bytes] = []
    ready, stop = threading.Event(), threading.Event()
    thread = threading.Thread(target=_collect, args=(nats_url, "wake.board.pair", received, ready, stop))
    thread.start()
    assert ready.wait(5)
    posted = post_board(north, config=config, board="pair", text="see me", key="w1", notify_url=nats_url)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            wakes = [json.loads(payload) for payload in received if "text" not in json.loads(payload)]
        except json.JSONDecodeError:
            wakes = []
        if wakes:
            break
        time.sleep(0.05)
    stop.set()
    thread.join(5)
    assert wakes == [
        {"kind": "post", "board": "pair", "post_id": posted["post_id"], "author": "north", "seq": posted["seq"]}
    ]


def test_missing_server_does_not_fail_the_post(tmp_path: Path) -> None:
    config = _pair(tmp_path)
    north = open_endpoint(tmp_path / "state", config, "north")
    posted = post_board(
        north,
        config=config,
        board="pair",
        text="still stored",
        key="once",
        notify_url="nats://127.0.0.1:1",
    )
    assert posted["text"] == "still stored"


def test_new_promotion_publishes_a_task_wake(tmp_path: Path, nats_url: str) -> None:
    config = _pair(tmp_path)
    north = open_endpoint(tmp_path / "state", config, "north")
    posted = post_board(north, config=config, board="pair", text="own this", key="talk")
    received: list[bytes] = []
    ready, stop = threading.Event(), threading.Event()
    thread = threading.Thread(target=_collect, args=(nats_url, "task.>", received, ready, stop))
    thread.start()
    assert ready.wait(5)
    task_id = promote_board(
        north,
        config=config,
        board="pair",
        post_id=posted["post_id"],
        key="own",
        to="south",
        notify_url=nats_url,
    )
    deadline = time.monotonic() + 2
    while not received and time.monotonic() < deadline:
        time.sleep(0.05)
    stop.set()
    thread.join(5)
    assert json.loads(received[0]) == {
        "kind": "task",
        "board": "pair",
        "post_id": posted["post_id"],
        "task_id": task_id,
        "destination": "south",
    }


def test_one_subject_token_uses_the_queue_identity_charset() -> None:
    """queue.py _identity allows underscores; the wake and ask subjects must
    name the same endpoints and boards it can."""
    from agent_bus_mcp.notify import board_subject, task_subject, wake_subject_for_board

    assert board_subject("my_board") == "board.my_board"
    assert task_subject("worker_1") == "task.worker_1"
    assert wake_subject_for_board("my_board") == "wake.board.my_board"
    for bad in ("a.b", "a b", "a/b", "a+b", "", " north", "north "):
        assert board_subject(bad) is None
        assert task_subject(bad) is None
        assert wake_subject_for_board(bad) is None
    for wrong in (None, 7, b"pair"):
        assert board_subject(wrong) is None


def test_the_live_offer_takes_a_full_size_board_post(monkeypatch: pytest.MonkeyPatch) -> None:
    """The offer cap sat at 4096 B while a board post is 8192 B, so a full
    post was never delivered live. The cap is derived from the board-text
    ceiling; the live offer encodes ASCII-only, so the test covers the two
    worst escapes, not just quoting."""
    import agent_bus_mcp.notify as notify

    dialed = []

    def fake_run(coro):
        coro.close()
        dialed.append(1)
        return "no_responders"

    monkeypatch.setattr(notify, "_run", fake_run)
    # quotable ASCII: every byte escapes to two, 8192 raw -> 16384 escaped
    quoted = {"kind": "post", "board": "pair", "author": "north", "key": "k",
              "post_id": "post_" + "f" * 32, "seq": 1,
              "text": '"' * 4096 + "\n" * 4096}
    assert notify.offer("nats://127.0.0.1:1", "board.pair", quoted) == "no_responders"
    # non-ASCII: a 2-byte character escapes to 6 bytes -- 3x its raw bytes,
    # so a full 8192-raw-byte post lands at 24576 escaped plus the fields
    accented = {"kind": "post", "board": "pair", "author": "north", "key": "k",
                "post_id": "post_" + "f" * 32, "seq": 1, "text": "ä" * 4096}
    assert notify.offer("nats://127.0.0.1:1", "board.pair", accented) == "no_responders"
    assert dialed == [1, 1]
    # genuinely over the derived ceiling: refused without dialing
    assert notify.offer("nats://127.0.0.1:1", "board.pair", {"text": "x" * 26000}) == "down"
    assert dialed == [1, 1]
