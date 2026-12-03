"""Atomic management records and process-safe lifecycle ownership."""

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import tempfile

from filelock import FileLock, Timeout
from pydantic import BaseModel, Field, PrivateAttr, ValidationError

from digital_twin_universe.capabilities.universe.runtime import CURRENT
from digital_twin_universe.schemas import (
    Destroyed,
    DigitalTwinUniverseError,
    LaunchTerminalWitness,
    LifecyclePhase,
    UnreadableUniverse,
    UrlSpec,
)

STATE_ROOT = Path.home() / ".digital-twin-universe" / "universes"
RECORD_FILE = "universe.json"
LIFECYCLE_FILE = "lifecycle.yaml"
ID_PREFIX = "dtu"


def root() -> Path:
    return (CURRENT.get().state_root or STATE_ROOT).expanduser().resolve()


class UniverseRecord(BaseModel):
    """Durable ownership receipt; Docker remains authoritative for actual container state."""

    id: str
    name: str
    description: str | None
    profile_path: Path
    twin_machine: str
    created_at: datetime
    urls: list[UrlSpec] = Field(default_factory=list)
    operation_id: str | None = None
    phase: LifecyclePhase = "ready"
    docker_host: str | None = None
    expected_services: list[str] = Field(default_factory=list)
    profile_digest: str | None = None
    request_profile: str | None = None
    _root: Path | None = PrivateAttr(default=None)

    @property
    def state_path(self) -> Path:
        return (self._root or root()) / self.id


def checked_id(id: str) -> str:
    if not re.fullmatch(r"dtu-[a-zA-Z0-9][a-zA-Z0-9_-]*", id):
        raise DigitalTwinUniverseError("universe-id-invalid", "Invalid universe id.", "Use the id returned by launch.")
    return id


def new_id(name: str, operation_id: str | None = None) -> str:
    if operation_id is not None:
        if not operation_id or len(operation_id) > 512:
            raise DigitalTwinUniverseError(
                "operation-id-invalid", "Operation id must contain 1 to 512 characters.", "Use a durable request id."
            )
        digest = hashlib.sha256(f"{root()}\0{operation_id}".encode()).hexdigest()[:32]
        return f"{ID_PREFIX}-op-{digest}"
    return f"{ID_PREFIX}-{name}-{secrets.token_hex(16)}"


def atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        temporary_path.replace(path)
        if os.name == "posix":
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        temporary_path.unlink(missing_ok=True)


def write(record: UniverseRecord) -> None:
    checked_id(record.id)
    record._root = record._root or root()
    atomic_text(record.state_path / RECORD_FILE, record.model_dump_json(indent=2))


def launch_witness_path(id: str) -> Path:
    return root() / f".{checked_id(id)}.launch-terminal.json"


def endpoint_digest(host: str) -> str:
    return hashlib.sha256(host.encode()).hexdigest()


def launch_terminal_witness(operation_id: str) -> LaunchTerminalWitness | None:
    id = new_id("launch", operation_id)
    path = launch_witness_path(id)
    try:
        if not path.is_file():
            return None
        with path.open("rb") as stream:
            payload = stream.read(8193)
        if len(payload) > 8192:
            return None
        witness = LaunchTerminalWitness.model_validate_json(payload)
    except (OSError, ValidationError):
        return None
    if witness.operation_id != operation_id or witness.project != id:
        return None
    requested = CURRENT.get().docker_host
    if requested and witness.docker_endpoint_sha256 != endpoint_digest(requested):
        return None
    if witness.completed not in (
        ("final-up",),
        ("bootstrap-up", "final-up"),
        ("bootstrap-up", "buildx-bake", "final-up"),
    ):
        return None
    return witness


def allocate(record: UniverseRecord) -> None:
    checked_id(record.id)
    record._root = root()
    record.state_path.mkdir(parents=True, exist_ok=False, mode=0o700)
    write(record)


def read(id: str) -> UniverseRecord:
    path = root() / checked_id(id) / RECORD_FILE
    if not path.is_file():
        raise DigitalTwinUniverseError(
            "universe-not-found", f"No universe with id {id!r}: {path} does not exist.", _not_found_remedy(id)
        )
    try:
        # Bytes, so a record that is not UTF-8 is a validation error rather than an escaping UnicodeDecodeError.
        record = UniverseRecord.model_validate_json(path.read_bytes())
    except ValidationError as error:
        raise DigitalTwinUniverseError(
            "state-unreadable",
            f"The record for {id}, {path}, is not a universe record: {error.errors()[0]['msg']}.",
            _inspect_remedy(id, path),
            universe_id=id,
        ) from error
    except OSError as error:
        raise DigitalTwinUniverseError(
            "state-unreadable",
            f"The record for {id}, {path}, cannot be read: {error.strerror or error}.",
            _inspect_remedy(id, path),
            universe_id=id,
        ) from error
    if record.id != id:
        raise DigitalTwinUniverseError(
            "state-identity-mismatch",
            f"The record at {path} names {record.id!r}, not {id}.",
            _inspect_remedy(id, path),
            universe_id=id,
        )
    record._root = root()
    return record


def _inspect_remedy(id: str, path: Path) -> str:
    return (
        f"`digital-twin-universe destroy --id {id}` removes its Docker resources and {path.parent}; when the record "
        "cannot give its Docker endpoint, add `--docker-host URI` with the endpoint it was launched against. To "
        f"inspect it first: `docker ps -a --filter label=com.docker.compose.project={id}`."
    )


def salvaged_host(id: str) -> str | None:
    """The Docker endpoint an unreadable record still names, when it is a JSON object that names this universe.

    A record that only fails validation keeps its endpoint; any other damage leaves nothing to trust.
    """
    try:
        data = json.loads((root() / checked_id(id) / RECORD_FILE).read_bytes())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("id") != id:
        return None
    host = data.get("docker_host")
    return host if isinstance(host, str) and host else None


def read_all() -> list[UniverseRecord]:
    """Every record that can be read, oldest first."""
    return read_recorded()[0]


def read_recorded() -> tuple[list[UniverseRecord], list[UnreadableUniverse]]:
    """Every record that can be read, oldest first, and each universe whose record cannot be read."""
    records: list[UniverseRecord] = []
    unreadable: list[UnreadableUniverse] = []
    for id in recorded_ids():
        try:
            records.append(read(id))
        except DigitalTwinUniverseError as error:
            # Only a damaged record names a universe. Any other code is a directory no launch made, or one
            # destroyed since it was found.
            if error.code not in ("state-unreadable", "state-identity-mismatch"):
                continue
            unreadable.append(
                UnreadableUniverse(
                    id=id, state_path=root() / id, code=error.code, reason=error.message, remedy=error.remedy
                )
            )
    return sorted(records, key=lambda record: record.created_at), unreadable


def recorded_ids() -> list[str]:
    if not root().is_dir():
        return []
    return sorted(path.name for path in root().iterdir() if (path / RECORD_FILE).is_file())


def _not_found_remedy(id: str) -> str:
    known = recorded_ids()
    prefixes = [candidate for candidate in known if id.startswith(f"{candidate}-")]
    if prefixes:
        return (
            f"{id!r} looks like an image or container name; the universe id is {prefixes[-1]!r}, the id launch printed."
        )
    if known:
        return f"Use the id launch printed. Universes launched from this machine: {', '.join(known)}."
    return "Use the id launch printed. No universe has been launched from this machine."


@contextmanager
def lifecycle_lock(id: str) -> Generator[None]:
    checked_id(id)
    with path_lock(root() / ".locks" / f"{id}.lock", id):
        yield


@contextmanager
def path_lock(path: Path, identity: str) -> Generator[None]:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        with FileLock(path, timeout=0):
            yield
    except Timeout as error:
        raise DigitalTwinUniverseError(
            "operation-busy",
            f"Another operation owns {identity}.",
            "Inspect its status and retry after that operation settles; do not launch a replacement.",
            universe_id=identity if identity.startswith("dtu-") else None,
        ) from error


def cleanup_receipt(id: str) -> tuple[str | None, Destroyed] | None:
    """The Docker endpoint and result a completed destroy of `id` retained, or None when no destroy completed.

    The endpoint is None for a legacy record, which never had one, so a repeat needs the explicit endpoint again.
    """
    path = root() / ".destroyed" / f"{checked_id(id)}.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        result = Destroyed.model_validate(data["result"])
        if data["record"] is None:
            # A universe destroyed from an unreadable record leaves only the endpoint it was destroyed on.
            record_id, docker_host = id, data["docker_host"]
            if docker_host is not None and not isinstance(docker_host, str):
                raise ValueError("Cleanup receipt endpoint is not a string")
        else:
            record = UniverseRecord.model_validate(data["record"])
            record_id, docker_host = record.id, record.docker_host
    except (ValueError, KeyError, TypeError, OSError) as error:
        raise DigitalTwinUniverseError(
            "state-unreadable",
            f"Cleanup receipt for {id} cannot be read.",
            "Inspect the retained receipt before repeating cleanup.",
            universe_id=id,
        ) from error
    if record_id != id or result.id != id:
        raise DigitalTwinUniverseError(
            "state-identity-mismatch",
            f"Cleanup receipt does not belong to {id}.",
            "Preserve the receipt for inspection.",
            universe_id=id,
        )
    return docker_host, result


def remember_cleanup(record: UniverseRecord, result: Destroyed) -> None:
    data = {"record": record.model_dump(mode="json"), "result": result.model_dump(mode="json")}
    atomic_text(root() / ".destroyed" / f"{record.id}.json", json.dumps(data))


def remember_unreadable_cleanup(id: str, docker_host: str | None, result: Destroyed) -> None:
    """Retain the result of destroying a universe whose record cannot be read, with the endpoint it was on."""
    data = {"record": None, "docker_host": docker_host, "result": result.model_dump(mode="json")}
    atomic_text(root() / ".destroyed" / f"{checked_id(id)}.json", json.dumps(data))


def remove(id: str) -> None:
    shutil.rmtree(root() / checked_id(id), ignore_errors=True)


def now() -> datetime:
    return datetime.now(UTC)
