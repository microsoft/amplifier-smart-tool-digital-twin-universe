"""Top level entry point for the Digital Twin Universe library."""

from pathlib import Path

from mcp.server import MCPServer

from digital_twin_universe.adapters import mcp as mcp_adapter
from digital_twin_universe.capabilities.check import check as check_module
from digital_twin_universe.capabilities.create_profile import create as create_module
from digital_twin_universe.capabilities.dashboard import server as dashboard_module
from digital_twin_universe.capabilities.install import install as install_module
from digital_twin_universe.capabilities.universe import destroy as destroy_module
from digital_twin_universe.capabilities.universe import execute as execute_module
from digital_twin_universe.capabilities.universe import export as export_module
from digital_twin_universe.capabilities.universe import files as files_module
from digital_twin_universe.capabilities.universe import launch as launch_module
from digital_twin_universe.capabilities.universe import repository_snapshot, state
from digital_twin_universe.capabilities.universe import status as status_module
from digital_twin_universe.capabilities.universe import stop as stop_module
from digital_twin_universe.capabilities.universe import validate as validate_module
from digital_twin_universe.capabilities.universe.runtime import configured
from digital_twin_universe.core import manifest
from digital_twin_universe.core import skill as skill_module
from digital_twin_universe.intelligence.interface import Intelligence
from digital_twin_universe.schemas import (
    DEFAULT_INTELLIGENCE_REASONING_EFFORT,
    AgentProvider,
    BackendConfig,
    CreatedProfile,
    Dashboard,
    Destroyed,
    DigitalTwinUniverseError,
    ExecResult,
    FileArchive,
    HostReport,
    InstallReport,
    LaunchTerminalWitness,
    Manifest,
    ProfileReport,
    ReasoningEffort,
    RepositorySnapshot,
    Stopped,
    Transfer,
    Universe,
    UniverseList,
)


def load_manifest() -> Manifest:
    """The tool's manifest as structured data, read from the SMART_TOOL.md shipped inside the package."""
    return manifest.load_manifest()


def skill(capability: str | None = None) -> str:
    """The tool's skill, or one capability's skill when named, wrapped so a reader knows where its files are."""
    return skill_module.skill(capability)


def version() -> str:
    """The installed package's version, from its metadata."""
    return skill_module.version()


def check(config: BackendConfig | None = None) -> HostReport:
    """Whether this host can run a universe: the Docker CLI, a reachable daemon, and the Compose plugin."""
    with configured(config):
        return check_module.check()


def export_repository_snapshot(source: Path, destination: Path) -> RepositorySnapshot:
    """Export a stable selected source tree to a new private tar archive, without Docker or a model provider."""
    return repository_snapshot.export_archive(source, destination)


def install(
    apply: bool = False,
    accept_license: bool = False,
    agent_provider: AgentProvider | None = None,
    model: str | None = None,
    reasoning_effort: ReasoningEffort = DEFAULT_INTELLIGENCE_REASONING_EFFORT,
    timeout_seconds: int = 1200,
    intelligence: Intelligence | None = None,
) -> InstallReport:
    """Get Docker working from official docs. Model-backed unless check passes; only apply=True changes the host.

    `agent_provider` is the first installed one when omitted, and `model` that agent provider's default.
    """
    return install_module.install(
        check,
        _verify_universe,
        apply,
        accept_license,
        agent_provider,
        model,
        reasoning_effort,
        timeout_seconds,
        intelligence,
    )


def _verify_universe() -> None:
    """After an install changed the host: launch the smallest shipped universe, run a command in it, destroy it."""
    universe = launch_module.launch(install_module.run.VERIFY_PROFILE, timeout_seconds=300)
    try:
        result = execute_module.execute(universe.id, "echo dtu-ok")
    finally:
        destroy_module.destroy(universe.id).require_removed()
    if "dtu-ok" not in result.stdout:
        raise DigitalTwinUniverseError(
            "verify-failed",
            f"`echo dtu-ok` in the twin exited {result.exit_code}: {result.stderr.strip() or 'no output'}",
            f"Run `digital-twin-universe launch --profile {install_module.run.VERIFY_PROFILE}` and `digital-twin-universe exec` by hand.",
        )


def create_profile(
    description: str,
    project: Path | None = None,
    name: str | None = None,
    verify: bool = True,
    keep: bool = False,
    overwrite: bool = False,
    max_attempts: int = 3,
    agent_provider: AgentProvider | None = None,
    model: str | None = None,
    reasoning_effort: ReasoningEffort = DEFAULT_INTELLIGENCE_REASONING_EFFORT,
    timeout_seconds: int = 1800,
    intelligence: Intelligence | None = None,
) -> CreatedProfile:
    """Write a profile from a description and prove it by launching it. Model-backed; needs Docker.

    `agent_provider` is the first installed one when omitted, and `model` that agent provider's default.
    """
    return create_module.create_profile(
        _universes(),
        check,
        description,
        project,
        name,
        verify,
        keep,
        overwrite,
        max_attempts,
        agent_provider,
        model,
        reasoning_effort,
        timeout_seconds,
        intelligence,
    )


def _universes() -> create_module.Universes:
    """The universe capabilities `create_profile` drives, bound late so the module functions here stay the source."""
    return create_module.Universes(
        validate=validate_profile,
        launch=launch,
        execute=lambda id, command, timeout_seconds: execute(id, command, timeout_seconds=timeout_seconds),
        destroy=destroy,
        list_under=status_module.list_under,
        recorded=_recorded_ids,
        relocate=_relocate,
    )


def _recorded_ids() -> list[str]:
    return recorded_ids()


def recorded_ids(config: BackendConfig | None = None) -> list[str]:
    """Ids of every universe with a record on this machine, read without Docker and cheap enough to poll."""
    with configured(config):
        return state.recorded_ids()


def _relocate(id: str, profile_path: Path) -> None:
    """Point a universe's record at the profile's new location after a rename, so `list` tells the truth."""
    with state.lifecycle_lock(id):
        record = state.read(id)
        record.profile_path = profile_path
        state.write(record)


def validate_profile(profile: str | Path, config: BackendConfig | None = None) -> ProfileReport:
    """Whether a profile can be launched, and what would be unrealistic about it if it were."""
    with configured(config):
        return validate_module.validate_profile(profile)


def launch(
    profile: str | Path,
    timeout_seconds: int = 600,
    operation_id: str | None = None,
    config: BackendConfig | None = None,
) -> Universe:
    """From a profile to a running, ready universe: validated, recorded, brought up, and waited on."""
    with configured(config):
        return launch_module.launch(profile, timeout_seconds, operation_id)


def list_universes(config: BackendConfig | None = None) -> UniverseList:
    """Every universe launched from this machine, oldest first, each measured against Docker now.

    A universe whose record cannot be read is named in `unreadable`, with why and what to do, rather than left out.
    """
    with configured(config):
        return status_module.list_universes()


def status(id: str, config: BackendConfig | None = None) -> Universe:
    """One universe, measured against Docker now."""
    with configured(config):
        return status_module.status(id)


def execute(
    id: str,
    command: str,
    user: str | None = None,
    workdir: str | None = None,
    timeout_seconds: int = 300,
    max_output_bytes: int = 1048576,
    config: BackendConfig | None = None,
) -> ExecResult:
    """Run one command in the twin through a login shell. A non-zero exit is a result, not a failure."""
    with configured(config):
        return execute_module.execute(id, command, user, workdir, timeout_seconds, max_output_bytes)


def shell(id: str, user: str | None = None, workdir: str | None = None, config: BackendConfig | None = None) -> int:
    """An interactive shell in the twin, attached to this terminal; returns its exit code."""
    with configured(config):
        return execute_module.shell(id, user, workdir)


def push_files(id: str, source: Path, destination: str, config: BackendConfig | None = None) -> Transfer:
    """Copy a host file or directory into the twin with `docker cp` semantics, owned by the twin's user."""
    with configured(config):
        return files_module.push_files(id, source, destination)


def pull_files(id: str, source: str, destination: Path, config: BackendConfig | None = None) -> Transfer:
    """Copy a file or directory out of the twin onto the host with `docker cp` semantics."""
    with configured(config):
        return files_module.pull_files(id, source, destination)


def destroy(id: str, config: BackendConfig | None = None) -> Destroyed:
    """Take a universe down and observe residue. Forget its state only after verified removal. Images stay."""
    with configured(config):
        return destroy_module.destroy(id)


def serve_dashboard(port: int | None = None, host: str = "127.0.0.1") -> Dashboard:
    """Serve the dashboard from background threads and return where it is; it lives until the process exits.

    The page is a minimal MCP Apps host, compiled and shipped with the package, that renders the MCP App view of
    `mcp_server`, whose tools wrap `list_universes`, `status`, and `destroy`. It serves that MCP server at `/mcp` too,
    so the dashboard adds no capability of its own.

    Args:
        port: The port to bind; a free one is chosen when omitted.
        host: The interface to bind. The default keeps the server off the local network.
    """
    return dashboard_module.serve_dashboard(mcp_server(), port, host)


def mcp_server() -> MCPServer:
    """The MCP server: tools that list, measure, and destroy universes, and the dashboard as an MCP App view.

    Its tools `list_universes`, `universe_status`, and `destroy_universe` call `list_universes`, `status`, and
    `destroy` here, and `open_dashboard` returns `list_universes` rendered as the view in hosts that support MCP Apps.
    Serve it over any MCP transport: `run("stdio")`, or mount `streamable_http_app()` in an ASGI app, as
    `serve_dashboard` does. Raises `dashboard-not-compiled` when the view is missing from the package.
    """
    return mcp_adapter.create_server(list_universes, status, destroy)


def launch_id(operation_id: str, config: BackendConfig | None = None) -> str:
    """Resolve a caller-owned launch id without Docker or side effects."""
    with configured(config):
        return state.new_id("launch", operation_id)


def launch_terminal_witness(operation_id: str, config: BackendConfig | None = None) -> LaunchTerminalWitness | None:
    """Read a v1 launch witness for the exact attempt, or None when settlement is unknown. Never contacts Docker."""
    with configured(config):
        return state.launch_terminal_witness(operation_id)


def stop(id: str, config: BackendConfig | None = None, timeout_seconds: int = 10) -> Stopped:
    """Stop container work while retaining the environment and its data; report observed completion."""
    with configured(config):
        return stop_module.stop(id, timeout_seconds)


def export_files(
    id: str,
    source: str,
    destination: Path,
    max_bytes: int = 268435456,
    timeout_seconds: int = 60,
    config: BackendConfig | None = None,
) -> FileArchive:
    """Export a bounded archive from a running or stopped owned container without extracting it."""
    with configured(config):
        return export_module.export_files(id, source, destination, max_bytes, timeout_seconds)
