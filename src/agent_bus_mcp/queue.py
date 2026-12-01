"""Durable local policy graph with a single lock, leases, and fences."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import secrets
from types import MappingProxyType
from typing import Iterable, Iterator, Mapping, TypeGuard
import unicodedata
from urllib.parse import urlsplit

MAX_GOAL_BYTES = 4096
MAX_RESULT_BYTES = 2048
MAX_REFERENCES = 4
MAX_REFERENCE_BYTES = 2048
MAX_QUESTION_BYTES = 2048
MAX_ANSWER_BYTES = 2048
MAX_ORIGIN_REF_BYTES = 256
MAX_CONSULTATION_SECONDS = 86400
# The one ceiling for every parked call: wait_unread holds 1..25 seconds and
# ask waits no longer, so one slow call cannot pin a caller beyond the
# parked-call contract.
WAIT_LIMIT_SECONDS = 25
# One board-text ceiling, shared by the door and the live offer payload.
BOARD_TEXT_BYTES = 8192
# The offer payload carries a post's text plus the kind/board/author/key/
# post_id/seq fields, and the live offer encodes ASCII-only, so the text
# grows while escaping: a quotable ASCII byte doubles (1 to 2), but a
# 2-byte character or one half of a surrogate pair becomes a 6-byte
# \uXXXX escape (up to 3x its raw bytes). The post cap itself is measured
# in UTF-8 bytes, so the worst case is 3 * BOARD_TEXT_BYTES; the field
# margin sits on top.
MAX_OFFER_PAYLOAD_BYTES = 3 * BOARD_TEXT_BYTES + 512
LEASE_SECONDS = 900
_TASK_PREFIX = "task_"
_LEASE_PREFIX = "lease_"
_CONSULTATION_PREFIX = "consultation_"
_ROUTE_MODES = frozenset(("task", "consultation"))


class QueueRefused(ValueError):
    """Refusal for untrusted input or stale state.

    A reason names the failed check with byte counts, limits, positions, or
    field names. It never includes secrets or the refused content. An empty
    reason keeps the bare message ``request refused``.
    """

    def __init__(self, reason: str = "") -> None:
        if reason:
            super().__init__("request refused: " + reason)
        else:
            super().__init__("request refused")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _instant(value: datetime | None) -> datetime:
    if value is None:
        return _now()
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise QueueRefused()
    return value.astimezone(timezone.utc)


def _parse_stamp(value: object) -> datetime:
    try:
        if not isinstance(value, str):
            raise ValueError
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.utcoffset() is None:
            raise ValueError
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError) as exc:
        raise QueueRefused() from exc


def _address_host(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        labels = host.split(".")
        return len(labels) > 1 and all(_numeric_label(label) for label in labels)


def _numeric_label(label: str) -> bool:
    if label[:2].lower() == "0x":
        return len(label) > 2 and all(character in "0123456789abcdef" for character in label[2:].lower())
    return bool(label) and label.isdigit()


def _public_https(value: str) -> bool:
    if not _safe_text(value, MAX_REFERENCE_BYTES):
        return False
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        return False
    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith(".local") or _address_host(host):
        return False
    return "." in host


def _text_reason(value: object, maximum_bytes: int, field: str) -> str | None:
    """Return why text is refused, or None if it is acceptable.

    The control-character position is the 0-based index in the Unicode string,
    not a UTF-8 byte offset. The reason never includes the text itself.
    """
    if not isinstance(value, str):
        return f"{field} must be a string"
    if not value:
        return f"{field} is empty"
    size = len(value.encode())
    if size > maximum_bytes:
        return f"{field} is {size} bytes, limit is {maximum_bytes}"
    for index, character in enumerate(value):
        if character not in "\n\r\t" and unicodedata.category(character).startswith("C"):
            return f"contains a control character at position {index}"
    return None


def _safe_text(value: object, maximum_bytes: int) -> bool:
    """Bound text and refuse control characters except ordinary layout whitespace."""
    return _text_reason(value, maximum_bytes, "text") is None


def _require_text(value: object, maximum_bytes: int, field: str) -> None:
    reason = _text_reason(value, maximum_bytes, field)
    if reason is not None:
        raise QueueRefused(reason)


def _identifier(value: str, prefix: str) -> bool:
    """Accept only IDs generated by this module, never filesystem syntax."""
    suffix = value.removeprefix(prefix)
    return value.startswith(prefix) and len(suffix) == 32 and all(char in "0123456789abcdef" for char in suffix)


def _identity(value: object) -> TypeGuard[str]:
    """Closed, portable identity syntax; authorization is configured locally."""
    return (
        type(value) is str
        and 1 <= len(value) <= 64
        and all(char in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-" for char in value)
    )


def _claimed_board(task: dict) -> dict:
    """Return the board link only when this task was promoted. Ordinary tasks omit it."""
    board = task.get("board")
    post_id = task.get("post_id")
    if not _identity(board) or type(post_id) is not str or not post_id.startswith("post_"):
        return {}
    suffix = post_id[5:]
    if len(suffix) != 32 or any(char not in "0123456789abcdef" for char in suffix):
        return {}
    return {"board": board, "post_id": post_id}


def _optional_parent_identifier(value: object, prefix: str) -> bool:
    return value is None or (type(value) is str and _identifier(value, prefix))


def _optional_parent_text(value: object, maximum_bytes: int) -> bool:
    return value is None or (type(value) is str and _safe_text(value, maximum_bytes))


def _parent_stamp(value: object, *, optional: bool = False) -> bool:
    if value is None:
        return optional
    if type(value) is not str:
        return False
    _parse_stamp(value)
    return True


def _board_link_ok(record: dict) -> bool:
    """A task omits the board link or carries one well-formed pair."""
    if "board" not in record and "post_id" not in record:
        return True
    return _claimed_board(record) == {"board": record.get("board"), "post_id": record.get("post_id")}


def _caller_key(value: object) -> bool:
    return (
        type(value) is str
        and bool(value)
        and value not in (".", "..")
        and len(value) <= 160
        and all(char.isalnum() or char in "._-" for char in value)
    )


def _valid_parent_record(record: dict, mode: str) -> bool:
    if mode == "task":
        references = record.get("references")
        return (
            type(record.get("task_id")) is str
            and _identifier(record["task_id"], _TASK_PREFIX)
            and type(record.get("goal")) is str
            and _safe_text(record["goal"], MAX_GOAL_BYTES)
            and type(references) is list
            and len(references) <= MAX_REFERENCES
            and all(type(item) is str and _public_https(item) for item in references)
            and type(record.get("status")) is str
            and record["status"] in ("pending", "leased", "completed", "failed")
            and _optional_parent_identifier(record.get("lease_id"), _LEASE_PREFIX)
            and _parent_stamp(record.get("lease_expires_at"), optional=True)
            and _optional_parent_text(record.get("result"), MAX_RESULT_BYTES)
            and _board_link_ok(record)
        )
    if mode == "consultation":
        idempotency_key = record.get("idempotency_key")
        return (
            type(record.get("consultation_id")) is str
            and _identifier(record["consultation_id"], _CONSULTATION_PREFIX)
            and type(record.get("origin_ref")) is str
            and _safe_text(record["origin_ref"], MAX_ORIGIN_REF_BYTES)
            and type(idempotency_key) is str
            and idempotency_key not in ("", ".", "..")
            and len(idempotency_key) <= 160
            and all(char.isalnum() or char in "._-" for char in idempotency_key)
            and type(record.get("question")) is str
            and _safe_text(record["question"], MAX_QUESTION_BYTES)
            and type(record.get("status")) is str
            and record["status"] in ("pending", "leased", "answered", "expired")
            and _parent_stamp(record.get("created_at"))
            and _parent_stamp(record.get("expires_at"))
            and _optional_parent_identifier(record.get("lease_id"), _LEASE_PREFIX)
            and _parent_stamp(record.get("lease_expires_at"), optional=True)
            and _parent_stamp(record.get("claimed_at"), optional=True)
            and _optional_parent_text(record.get("answer"), MAX_ANSWER_BYTES)
            and _parent_stamp(record.get("answered_at"), optional=True)
        )
    return False


class RoutePolicy:
    """Immutable local authority graph for directional agent routes."""

    __slots__ = ("agents", "routes", "_frozen")

    def __setattr__(self, name: str, value: object) -> None:
        if getattr(self, "_frozen", False):
            raise AttributeError("RoutePolicy is immutable")
        object.__setattr__(self, name, value)

    def __delattr__(self, name: str) -> None:
        raise AttributeError("RoutePolicy is immutable")

    def __init__(
        self,
        *,
        agents: Iterable[str],
        routes: Mapping[tuple[str, str], Iterable[str]],
    ) -> None:
        try:
            configured_agents = frozenset(agents)
        except TypeError as exc:
            raise QueueRefused() from exc
        if (
            not configured_agents
            or not all(_identity(agent) for agent in configured_agents)
            or not isinstance(routes, Mapping)
            or not routes
        ):
            raise QueueRefused()
        configured_routes: dict[tuple[str, str], frozenset[str]] = {}
        for edge, modes in routes.items():
            try:
                source, destination = edge
                allowed_modes = frozenset(modes)
            except (TypeError, ValueError) as exc:
                raise QueueRefused() from exc
            if (
                not isinstance(edge, tuple)
                or len(edge) != 2
                or not _identity(source)
                or not _identity(destination)
                or source not in configured_agents
                or destination not in configured_agents
                or not allowed_modes
                or not all(type(mode) is str for mode in allowed_modes)
                or not allowed_modes <= _ROUTE_MODES
            ):
                raise QueueRefused()
            configured_routes[(source, destination)] = allowed_modes
        self.agents = configured_agents
        self.routes = MappingProxyType(configured_routes)
        self._frozen = True

    def allows(self, source: str, destination: str, mode: str) -> bool:
        return mode in self.routes.get((source, destination), ())

    def destinations(self, source: str, mode: str) -> tuple[str, ...]:
        return tuple(
            sorted(
                destination
                for (route_source, destination), modes in self.routes.items()
                if route_source == source and mode in modes
            )
        )

    def as_record(self) -> dict:
        return {
            "agents": sorted(self.agents),
            "routes": [
                {"source": source, "destination": destination, "modes": sorted(modes)}
                for (source, destination), modes in sorted(self.routes.items())
            ],
        }


class DurableQueue:
    """A filesystem-backed queue. Every state transition is serialized by one lock."""

    def __init__(
        self,
        root: Path,
        *,
        policy: RoutePolicy | None = None,
        agent_id: str | None = None,
        producer_id: str | None = None,
        worker_id: str | None = None,
    ) -> None:
        self._legacy_pair = policy is None
        if policy is None:
            if agent_id is not None or producer_id is None or worker_id is None:
                raise QueueRefused()
            producer = producer_id
            worker = worker_id
            if not _identity(producer) or not _identity(worker):
                raise QueueRefused()
            policy = RoutePolicy(
                agents=(producer, worker),
                routes={(producer, worker): _ROUTE_MODES},
            )
            self._source_id, self._worker_id = producer, worker
        else:
            if (
                not isinstance(policy, RoutePolicy)
                or not _identity(agent_id)
                or agent_id not in policy.agents
                or producer_id is not None
                or worker_id is not None
            ):
                raise QueueRefused()
            self._source_id = self._worker_id = agent_id
        self.root = Path(root)
        self.policy = policy
        self.agent_id = agent_id
        self.producer_id, self.worker_id = self._source_id, self._worker_id
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.root, 0o700)
        (self.root / "tasks").mkdir(exist_ok=True, mode=0o700)
        (self.root / "idempotency").mkdir(exist_ok=True, mode=0o700)
        (self.root / "promotion_idempotency").mkdir(exist_ok=True, mode=0o700)
        (self.root / "consultations").mkdir(exist_ok=True, mode=0o700)
        (self.root / "consultation_idempotency").mkdir(exist_ok=True, mode=0o700)
        self._lock_path = self.root / ".queue.lock"
        self._lock_path.touch(exist_ok=True)
        os.chmod(self._lock_path, 0o600)
        with self._locked():
            policy_path = self.root / "policy.json"
            if policy_path.exists():
                os.chmod(policy_path, 0o600)
                if self._read(policy_path) != self.policy.as_record():
                    raise QueueRefused()
            else:
                for records, mode in (
                    (self._tasks(), "task"),
                    (self._consultations(), "consultation"),
                ):
                    for record in records:
                        if type(record) is not dict or not _valid_parent_record(record, mode):
                            raise QueueRefused()
                        source = record.get("producer_id")
                        destination = record.get("worker_id")
                        if (
                            not _identity(source)
                            or not _identity(destination)
                            or not self.policy.allows(source, destination, mode)
                        ):
                            raise QueueRefused()
                self._write(policy_path, self.policy.as_record())

    def note_availability(self, endpoint: str) -> None:
        """Wake one endpoint's parked wait. The caller holds the queue lock."""
        from .availability import bump

        bump(endpoint)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        with self._lock_path.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _path(self, task_id: str) -> Path:
        return self.root / "tasks" / f"{task_id}.json"

    def _destination(self, destination_id: str | None, mode: str) -> str:
        destinations = self.policy.destinations(self._source_id, mode)
        destination = destinations[0] if destination_id is None and len(destinations) == 1 else destination_id
        if (
            not isinstance(destination, str)
            or not _identity(destination)
            or not self.policy.allows(self._source_id, destination, mode)
        ):
            raise QueueRefused("destination is not allowed")
        return destination

    def _idempotency_path(self, directory: str, destination: str, key: str) -> Path:
        namespace = self.root / directory / self._source_id / destination
        namespace.mkdir(parents=True, exist_ok=True, mode=0o700)
        return namespace / key

    def _consultation_path(self, consultation_id: str) -> Path:
        return self.root / "consultations" / f"{consultation_id}.json"

    def _write(self, path: Path, value: dict) -> None:
        temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
        with temporary.open("x", encoding="utf-8") as handle:
            json.dump(value, handle, separators=(",", ":"), ensure_ascii=True)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
        os.chmod(path, 0o600)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

    @staticmethod
    def _read(path: Path) -> dict:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            raise QueueRefused() from exc

    def enqueue(
        self,
        *,
        goal: str,
        references: list[str],
        idempotency_key: str,
        destination_id: str | None = None,
    ) -> str:
        producer = self._source_id
        destination = self._destination(destination_id, "task")
        _require_text(goal, MAX_GOAL_BYTES, "goal")
        if (
            not isinstance(references, list)
            or len(references) > MAX_REFERENCES
            or not all(isinstance(item, str) and _public_https(item) for item in references)
        ):
            raise QueueRefused("references are invalid")
        if (
            not isinstance(idempotency_key, str)
            or idempotency_key in (".", "..")
            or not idempotency_key
            or len(idempotency_key) > 160
        ):
            raise QueueRefused("key is invalid")
        with self._locked():
            if not all(char.isalnum() or char in "._-" for char in idempotency_key):
                raise QueueRefused("key is invalid")
            key_path = self._idempotency_path("idempotency", destination, idempotency_key)
            legacy_key_path = self.root / "idempotency" / idempotency_key
            if self._legacy_pair and legacy_key_path.exists():
                return str(self._read(legacy_key_path)["task_id"])
            if key_path.exists():
                return str(self._read(key_path)["task_id"])
            task_id = f"{_TASK_PREFIX}{secrets.token_hex(16)}"
            task = {"task_id": task_id, "producer_id": producer, "worker_id": destination, "goal": goal, "references": references, "status": "pending", "lease_id": None, "lease_expires_at": None, "result": None}
            self._write(self._path(task_id), task)
            self._write(key_path, {"task_id": task_id})
            self.note_availability(destination)
            return task_id

    def _write_promoted_task(
        self,
        *,
        goal: str,
        destination_id: str,
        board: str,
        post_id: str,
        promote_key: str,
        existing_task_id: str | None = None,
    ) -> str:
        """Create or reuse one promoted task. The caller holds the queue lock.

        The record is written with its board link in the same replacement as
        the pending task, under a namespace ordinary idempotency keys cannot
        occupy. The lock is still held when this returns, so no claim can run
        until the caller finishes linking the post.
        """
        producer = self._source_id
        if (
            not _safe_text(goal, MAX_GOAL_BYTES)
            or _claimed_board({"board": board, "post_id": post_id}) != {"board": board, "post_id": post_id}
            or not _caller_key(promote_key)
            or destination_id != self._destination(destination_id, "task")
            or (existing_task_id is not None and not _identifier(existing_task_id, _TASK_PREFIX))
        ):
            raise QueueRefused()
        idempotency_key = "promote-%s-%s" % (board, post_id)
        key_path = self._idempotency_path("promotion_idempotency", destination_id, idempotency_key)

        def finish(task_id: str) -> None:
            task = self._read(self._path(task_id))
            if (
                task.get("producer_id") != producer
                or task.get("worker_id") != destination_id
                or task.get("goal") != goal
                or task.get("board") not in (None, board)
                or task.get("post_id") not in (None, post_id)
            ):
                raise QueueRefused()
            if task.get("board") != board or task.get("post_id") != post_id:
                task["board"] = board
                task["post_id"] = post_id
                self._write(self._path(task_id), task)

        if key_path.exists():
            stored = self._read(key_path)
            task_id = stored.get("task_id")
            if (
                stored.get("promote_key") != promote_key
                or stored.get("to") != destination_id
                or stored.get("board") != board
                or stored.get("post_id") != post_id
                or type(task_id) is not str
                or not _identifier(task_id, _TASK_PREFIX)
                or (existing_task_id is not None and task_id != existing_task_id)
            ):
                raise QueueRefused()
            finish(task_id)
            return task_id
        task_id = existing_task_id
        if task_id is None:
            task_id = f"{_TASK_PREFIX}{secrets.token_hex(16)}"
            self._write(
                self._path(task_id),
                {
                    "task_id": task_id,
                    "producer_id": producer,
                    "worker_id": destination_id,
                    "goal": goal,
                    "references": [],
                    "status": "pending",
                    "lease_id": None,
                    "lease_expires_at": None,
                    "result": None,
                    "board": board,
                    "post_id": post_id,
                },
            )
        else:
            finish(task_id)
        self._write(
            key_path,
            {
                "task_id": task_id,
                "promote_key": promote_key,
                "to": destination_id,
                "board": board,
                "post_id": post_id,
            },
        )
        return task_id

    def ask_question(
        self,
        *,
        question: str,
        origin_ref: str,
        idempotency_key: str,
        expires_in_seconds: int,
        destination_id: str | None = None,
        now: datetime | None = None,
    ) -> dict:
        """Create an advice-only consultation from the configured local producer."""
        producer = self._source_id
        destination = self._destination(destination_id, "consultation")
        _require_text(question, MAX_QUESTION_BYTES, "question")
        _require_text(origin_ref, MAX_ORIGIN_REF_BYTES, "origin_ref")
        if (
            not isinstance(idempotency_key, str)
            or idempotency_key in ("", ".", "..")
            or len(idempotency_key) > 160
            or not all(char.isalnum() or char in "._-" for char in idempotency_key)
        ):
            raise QueueRefused("key is invalid")
        if (
            not isinstance(expires_in_seconds, int)
            or isinstance(expires_in_seconds, bool)
            or not 1 <= expires_in_seconds <= MAX_CONSULTATION_SECONDS
        ):
            raise QueueRefused("expires_in_seconds is invalid")
        instant = _instant(now)
        with self._locked():
            key_path = self._idempotency_path(
                "consultation_idempotency", destination, idempotency_key
            )
            legacy_key_path = self.root / "consultation_idempotency" / idempotency_key
            if self._legacy_pair and legacy_key_path.exists():
                existing_id = self._read(legacy_key_path)["consultation_id"]
                return self._read(self._consultation_path(existing_id))
            if key_path.exists():
                existing_id = self._read(key_path)["consultation_id"]
                return self._read(self._consultation_path(existing_id))
            consultation_id = f"{_CONSULTATION_PREFIX}{secrets.token_hex(16)}"
            record = {
                "consultation_id": consultation_id,
                "producer_id": producer,
                "worker_id": destination,
                "origin_ref": origin_ref,
                "idempotency_key": idempotency_key,
                "question": question,
                "status": "pending",
                "created_at": _stamp(instant),
                "expires_at": _stamp(instant + timedelta(seconds=expires_in_seconds)),
                "lease_id": None,
                "lease_expires_at": None,
                "claimed_at": None,
                "answer": None,
                "answered_at": None,
            }
            self._write(self._consultation_path(consultation_id), record)
            self._write(key_path, {"consultation_id": consultation_id})
            return record

    def read_answer(
        self,
        consultation_id: str,
        *,
        now: datetime | None = None,
    ) -> dict:
        """Read consultation state through the configured local producer route."""
        producer = self._source_id
        if (
            not isinstance(consultation_id, str)
            or not _identifier(consultation_id, _CONSULTATION_PREFIX)
        ):
            raise QueueRefused("consultation id is invalid")
        instant = _instant(now)
        with self._locked():
            record = self._read(self._consultation_path(consultation_id))
            if record.get("producer_id") != producer:
                raise QueueRefused("consultation is not readable by this endpoint")
            if record.get("status") in ("pending", "leased") and _parse_stamp(record.get("expires_at")) <= instant:
                record["status"] = "expired"
                self._write(self._consultation_path(consultation_id), record)
            return record

    def _consultations(self) -> list[dict]:
        return [
            self._read(path)
            for path in sorted((self.root / "consultations").glob("consultation_*.json"))
        ]

    def claim_question(
        self,
        now: datetime | None = None,
    ) -> dict | None:
        """Claim one pending or expired-lease consultation for the configured worker."""
        worker = self._worker_id
        instant = _instant(now)
        with self._locked():
            for record in self._consultations():
                if record.get("worker_id") != worker:
                    continue
                expires_at = _parse_stamp(record.get("expires_at"))
                if record.get("status") in ("pending", "leased") and expires_at <= instant:
                    record["status"] = "expired"
                    self._write(self._consultation_path(record["consultation_id"]), record)
                    continue
                lease_expired = (
                    record.get("status") == "leased"
                    and _parse_stamp(record.get("lease_expires_at")) <= instant
                )
                if record.get("status") != "pending" and not lease_expired:
                    continue
                record["status"] = "leased"
                record["lease_id"] = f"{_LEASE_PREFIX}{secrets.token_hex(16)}"
                record["lease_expires_at"] = _stamp(
                    min(instant + timedelta(seconds=LEASE_SECONDS), expires_at)
                )
                record["claimed_at"] = _stamp(instant)
                self._write(self._consultation_path(record["consultation_id"]), record)
                return {
                    key: record[key]
                    for key in (
                        "consultation_id",
                        "origin_ref",
                        "question",
                        "expires_at",
                        "lease_id",
                        "lease_expires_at",
                    )
                }
        return None

    def answer_question(
        self,
        *,
        consultation_id: str,
        lease_id: str,
        answer: str,
        now: datetime | None = None,
    ) -> str:
        """Store a bounded answer for a claimed consultation."""
        worker = self._worker_id
        if (
            not isinstance(consultation_id, str)
            or not _identifier(consultation_id, _CONSULTATION_PREFIX)
        ):
            raise QueueRefused("consultation id is invalid")
        if not isinstance(lease_id, str) or not _identifier(lease_id, _LEASE_PREFIX):
            raise QueueRefused("lease id is invalid")
        _require_text(answer, MAX_ANSWER_BYTES, "answer")
        instant = _instant(now)
        with self._locked():
            record = self._read(self._consultation_path(consultation_id))
            expires_at = _parse_stamp(record.get("expires_at"))
            if expires_at <= instant and record.get("status") in ("pending", "leased"):
                record["status"] = "expired"
                self._write(self._consultation_path(consultation_id), record)
                raise QueueRefused("consultation has expired")
            if (
                record.get("worker_id") != worker
                or record.get("status") != "leased"
                or record.get("lease_id") != lease_id
                or _parse_stamp(record.get("lease_expires_at")) <= instant
            ):
                raise QueueRefused("lease is stale or mismatched")
            record["status"] = "answered"
            record["answer"] = answer
            record["answered_at"] = _stamp(instant)
            self._write(self._consultation_path(consultation_id), record)
            return "answered"

    def _tasks(self) -> list[dict]:
        return [self._read(path) for path in sorted((self.root / "tasks").glob("task_*.json"))]

    def _claim_view(self, task: dict) -> dict:
        returned = {key: task[key] for key in ("task_id", "goal", "references", "lease_id", "lease_expires_at")}
        returned.update(_claimed_board(task))
        return returned

    def _claim_locked(self, instant: datetime, request_id: str | None = None) -> dict | None:
        """Claim one task. The caller holds the queue lock."""
        worker = self._worker_id
        for task in self._tasks():
            if task.get("worker_id") != worker:
                continue
            expired = task["status"] == "leased" and _parse_stamp(task.get("lease_expires_at")) <= instant
            if task["status"] not in ("pending",) and not expired:
                continue
            task["status"] = "leased"
            task["lease_id"] = f"{_LEASE_PREFIX}{secrets.token_hex(16)}"
            task["lease_expires_at"] = _stamp(instant + timedelta(seconds=LEASE_SECONDS))
            if request_id is not None:
                task["remote_request"] = request_id
            self._write(self._path(task["task_id"]), task)
            self.note_availability(worker)
            return self._claim_view(task)
        return None

    def claim(self, now: datetime | None = None) -> dict | None:
        with self._locked():
            return self._claim_locked(_instant(now))

    def _remote_claim_path(self, request_id: str) -> Path:
        directory = self.root / "remote_claims" / self._worker_id
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        return directory / request_id

    def claim_for_request(self, request_id: str, now: datetime | None = None) -> dict:
        """Claim at most once for this endpoint and request id.

        A retry returns the stored result and does not take another task.
        """
        if not _caller_key(request_id):
            raise QueueRefused()
        instant = _instant(now)
        with self._locked():
            path = self._remote_claim_path(request_id)
            if path.exists():
                stored = self._read(path)
                result = stored.get("result")
                if stored.get("request_id") != request_id or type(result) is not dict:
                    raise QueueRefused()
                return result
            for task in self._tasks():
                if task.get("remote_request") == request_id and task.get("worker_id") == self._worker_id:
                    result = {"status": "claimed", **self._claim_view(task)}
                    self._write(path, {"request_id": request_id, "result": result})
                    return result
            claimed = self._claim_locked(instant, request_id)
            result = {"status": "empty"} if claimed is None else {"status": "claimed", **claimed}
            self._write(path, {"request_id": request_id, "result": result})
            return result

    def active_leases(self, now: datetime | None = None) -> list[dict]:
        """List this endpoint's unexpired task leases. This does not claim."""
        worker = self._worker_id
        instant = _instant(now)
        found: list[dict] = []
        with self._locked():
            for task in self._tasks():
                if task.get("worker_id") != worker or task.get("status") != "leased":
                    continue
                if _parse_stamp(task.get("lease_expires_at")) <= instant:
                    continue
                found.append(self._claim_view(task))
        return found

    def finish(self, *, task_id: str, lease_id: str, result: str | None, failed: bool, now: datetime | None = None) -> str:
        worker = self._worker_id
        if not isinstance(task_id, str) or not _identifier(task_id, _TASK_PREFIX):
            raise QueueRefused("task id is invalid")
        if not isinstance(lease_id, str) or not _identifier(lease_id, _LEASE_PREFIX):
            raise QueueRefused("lease id is invalid")
        if not failed:
            _require_text(result, MAX_RESULT_BYTES, "result")
        with self._locked():
            task = self._read(self._path(task_id))
            if task.get("worker_id") != worker:
                raise QueueRefused("task is not assigned to this endpoint")
            if task["status"] in ("completed", "failed"):
                if task["lease_id"] == lease_id:
                    return f"already_{task['status']}"
                raise QueueRefused("lease is stale or mismatched")
            instant = _instant(now)
            if task["status"] != "leased" or task["lease_id"] != lease_id or _parse_stamp(task.get("lease_expires_at")) <= instant:
                raise QueueRefused("lease is stale or mismatched")
            task["status"] = "failed" if failed else "completed"
            task["result"] = None if failed else result
            self._write(self._path(task_id), task)
            self.note_availability(worker)
            return task["status"]

    def read_task(self, task_id: str) -> dict:
        if not isinstance(task_id, str) or not _identifier(task_id, _TASK_PREFIX):
            raise QueueRefused("task id is invalid")
        with self._locked():
            task = self._read(self._path(task_id))
            if task.get("producer_id") != self._source_id:
                raise QueueRefused("task is not readable by this endpoint")
            return task

    def read_result(self, task_id: str) -> dict:
        """Read one promoted task's status and stored result.

        The only allowed reader is the endpoint that promoted the post which
        created the task: the task's producer. Every other endpoint is
        refused. A task that was not promoted from a board has no promoting
        endpoint, so that read is refused too. This does not claim,
        acknowledge, or mutate the task, and it is not part of wait hints.
        """
        if not isinstance(task_id, str) or not _identifier(task_id, _TASK_PREFIX):
            raise QueueRefused("task id is invalid")
        with self._locked():
            task = self._read(self._path(task_id))
            if not _claimed_board(task):
                raise QueueRefused("task was not promoted from a board")
            if task.get("producer_id") != self._source_id:
                raise QueueRefused("not the promoting endpoint")
            return {"task_id": task_id, "status": task["status"], "result": task.get("result")}

    def submit_coding_request(
        self,
        *,
        goal: str,
        references: list[str],
        idempotency_key: str,
        destination_id: str | None = None,
    ) -> str:
        """Create a formal task from the local producer.

        A coding request is not an advice question and is not an MCP tool.
        """
        return self.enqueue(
            goal=goal,
            references=references,
            idempotency_key=idempotency_key,
            destination_id=destination_id,
        )

    def read_coding_request(
        self,
        idempotency_key: str,
        *,
        destination_id: str | None = None,
    ) -> dict:
        """Read the formal task created for one local coding-request key."""
        destination = self._destination(destination_id, "task")
        if (
            not isinstance(idempotency_key, str)
            or idempotency_key in ("", ".", "..")
            or len(idempotency_key) > 160
            or not all(char.isalnum() or char in "._-" for char in idempotency_key)
        ):
            raise QueueRefused("key is invalid")
        with self._locked():
            key_path = self._idempotency_path("idempotency", destination, idempotency_key)
            if not key_path.is_file():
                raise QueueRefused("key is unknown")
            task_id = self._read(key_path).get("task_id")
        if not isinstance(task_id, str):
            raise QueueRefused("key is unknown")
        return self.read_task(task_id)

    def inspect(self, task_id: str) -> dict:
        return self.read_task(task_id)
