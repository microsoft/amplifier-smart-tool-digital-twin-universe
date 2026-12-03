"""Status and list: what the tool knows about a universe, measured against Docker now."""

from pathlib import Path

from digital_twin_universe.capabilities.universe import state
from digital_twin_universe.capabilities.universe.compose import measure
from digital_twin_universe.schemas import Universe, UniverseList


def status(id: str) -> Universe:
    """One universe, measured now."""
    return measure(state.read(id))


def list_universes() -> UniverseList:
    """Every universe launched from this machine, oldest first, each measured now, and those that cannot be read."""
    records, unreadable = state.read_recorded()
    return UniverseList(universes=[measure(record) for record in records], unreadable=unreadable)


def list_under(directory: Path) -> list[Universe]:
    """Universes launched from a profile under `directory`, oldest first; no other universe is measured."""
    directory = directory.resolve()
    return [measure(record) for record in state.read_all() if record.profile_path.resolve().is_relative_to(directory)]
