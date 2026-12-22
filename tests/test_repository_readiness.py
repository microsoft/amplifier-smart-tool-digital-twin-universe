"""Publication is ready only after every repository and all of its refs succeed."""

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys

import pytest
import yaml

from digital_twin_universe.capabilities.universe import overlay
from digital_twin_universe.capabilities.universe.profile import Repository

PACKAGE_ROOT = Path(__file__).parents[1] / "src" / "digital_twin_universe"
LOOPBACK_PATTERN = re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\])")
WGET_NO_PROXY_PATTERN = re.compile(r"""["']?-Y["']?,?\s+["']?off["']?""")


def test_repository_health_requires_completed_publication(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overlay.repository_snapshot, "export", lambda source, destination: None)
    service = overlay._git_service(
        tmp_path / "assets", tmp_path / "compose.yaml", [Repository(path=tmp_path / name) for name in ("a", "b")]
    )
    assert service["healthcheck"]["test"] == [
        "CMD-SHELL",
        "test -f /work/repositories-ready && HTTP_PROXY= http_proxy= wget -Y off -q -O /dev/null http://127.0.0.1:3000/api/healthz",
    ]


def _check_yaml_healthchecks(relative: str, text: str) -> bool:
    config = yaml.safe_load(text)
    services = config.get("services") if isinstance(config, dict) else None
    if not isinstance(services, dict):
        return False
    matched = False
    for service_name, service in services.items():
        healthcheck = service.get("healthcheck") if isinstance(service, dict) else None
        test = healthcheck.get("test") if isinstance(healthcheck, dict) else None
        if not isinstance(test, list):
            continue
        joined = " ".join(str(item) for item in test)
        if not (re.search(r"\bwget\b", joined) and LOOPBACK_PATTERN.search(joined)):
            continue
        if test and test[0] == "CMD-SHELL":
            assert WGET_NO_PROXY_PATTERN.search(joined), (
                f"{relative} service {service_name!r} healthcheck missing `-Y off`: {test}"
            )
        else:
            assert any(test[i : i + 2] == ["-Y", "off"] for i in range(len(test) - 1)), (
                f"{relative} service {service_name!r} healthcheck missing `['-Y', 'off']`: {test}"
            )
        matched = True
    return matched


def test_loopback_wget_probes_disable_proxy() -> None:
    checked_files: set[str] = set()
    for path in sorted(PACKAGE_ROOT.rglob("*")):
        if not path.is_file() or "static" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        relative = path.relative_to(PACKAGE_ROOT).as_posix()
        for line_number, line in enumerate(text.splitlines(), start=1):
            if not line.lstrip().startswith("#") and re.search(r"\bwget\b", line) and LOOPBACK_PATTERN.search(line):
                assert WGET_NO_PROXY_PATTERN.search(line), (
                    f"{relative}:{line_number} probes loopback with wget without BusyBox `-Y off`: {line.strip()}"
                )
                checked_files.add(relative)
        if path.suffix in {".yaml", ".yml"} and _check_yaml_healthchecks(relative, text):
            checked_files.add(relative)
    assert checked_files == {
        "capabilities/universe/overlay.py",
        "capabilities/universe/templates/serve-repositories.sh",
        "examples/web-site/compose.yaml",
        "examples/web-tester/compose.yaml",
    }


@pytest.mark.parametrize("failed_push", [0, 2, 3, 4])
def test_bootstrap_clears_stale_readiness_and_waits_for_every_ref(tmp_path: Path, failed_push: int) -> None:
    shell = shutil.which("sh")
    if shell is None:
        pytest.skip("Bootstrap executes inside a Linux container; this fixture requires a local POSIX shell")
    commands = tmp_path / "bin"
    commands.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    marker = work / "repositories-ready"
    marker.touch()
    for name in ("a", "b"):
        (tmp_path / "repos" / name).mkdir(parents=True)
    log = tmp_path / "pushes.jsonl"
    git = commands / "git"
    git.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "if 'symbolic-ref' in args:\n"
        "    print('main')\n"
        "elif 'push' in args:\n"
        "    assert not Path(os.environ['MARKER']).exists(), 'premature readiness'\n"
        "    log = Path(os.environ['PUSH_LOG'])\n"
        "    with log.open('a') as output:\n"
        "        output.write(json.dumps(args) + '\\n')\n"
        "    if len(log.read_text().splitlines()) == int(os.environ['FAIL_PUSH']):\n"
        "        sys.exit(3)\n"
    )
    git.chmod(0o755)
    for name in ("environment-to-ini", "chown", "su-exec"):
        command = commands / name
        command.write_text("#!/bin/sh\nexit 0\n")
        command.chmod(0o755)
    wget_log = tmp_path / "wget.json"
    wget = commands / "wget"
    wget.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "Path(os.environ['WGET_LOG']).write_text(\n"
        "    json.dumps({'args': sys.argv[1:], 'HTTP_PROXY': os.environ.get('HTTP_PROXY'), 'http_proxy': os.environ.get('http_proxy')})\n"
        ")\n"
    )
    wget.chmod(0o755)
    script = (overlay.TEMPLATES / overlay.BOOTSTRAP).read_text()
    for root in ("data", "repos", "work"):
        script = re.sub(rf"/{root}(?=/|\s|$)", lambda match, root=root: shlex.quote(str(tmp_path / root)), script)
    bootstrap = tmp_path / "bootstrap.sh"
    bootstrap.write_text(script)
    result = subprocess.run(
        [shell, str(bootstrap)],
        env={
            **os.environ,
            "PATH": f"{commands}{os.pathsep}{os.environ['PATH']}",
            "DTU_PASSWORD": "fixture-only",
            "HTTP_PROXY": "http://172.30.0.1:1080",
            "http_proxy": "http://172.30.0.1:1080",
            "MARKER": str(marker),
            "PUSH_LOG": str(log),
            "WGET_LOG": str(wget_log),
            "FAIL_PUSH": str(failed_push),
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == (3 if failed_push else 0), result.stderr
    wget_call = json.loads(wget_log.read_text())
    assert wget_call == {
        "args": ["-Y", "off", "-q", "-O", "/dev/null", "http://127.0.0.1:3000/api/healthz"],
        "HTTP_PROXY": "",
        "http_proxy": "",
    }
    pushes = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(pushes) == (failed_push or 4)
    assert pushes[0][-1] == "HEAD:refs/heads/main"
    assert pushes[1][-2:] == ["refs/heads/*:refs/heads/*", "refs/tags/*:refs/tags/*"]
    if not failed_push:
        assert "/repos/b" in pushes[2][0]
    assert marker.exists() == (failed_push == 0)
