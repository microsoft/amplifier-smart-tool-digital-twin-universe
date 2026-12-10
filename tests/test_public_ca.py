"""The universe trust bundle: certifi plus explicitly named CA files, public, and readable without widening state."""

import base64
import os
from pathlib import Path
import ssl
import stat
from types import SimpleNamespace
from typing import Any
from urllib.error import URLError
from urllib.request import urlopen

from ca_fakes import certificate, https_server
import certifi
from fakes import MakeRepository, universe_record
from pydantic import ValidationError
import pytest
import yaml

from digital_twin_universe.capabilities.universe import overlay, state, trust
from digital_twin_universe.capabilities.universe.profile import Profile, Repository, XDtu
from digital_twin_universe.schemas import DigitalTwinUniverseError

SOURCES = [trust.PROFILE_CA, trust.CA_VARIABLE]


def test_exported_public_ca_is_readable_under_private_umask(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    previous = os.umask(0o077)
    try:
        assets = tmp_path / "assets"
        ca = overlay._ca_path(assets)
        private_key = assets / "private-key.pem"
        private_key.write_text("PRIVATE KEY MUST STAY PRIVATE")
        ca.write_text("PUBLIC ROOTS")

        def copy_public(source: str, destination: Path) -> None:
            assert source == overlay.MITM_CA
            destination.write_text("PUBLIC GATEWAY CERTIFICATE")

        gateway = SimpleNamespace(copy_from=copy_public)
        monkeypatch.setattr(overlay, "project_containers", lambda identity: [gateway])
        monkeypatch.setattr(overlay, "service_name", lambda container: overlay.GATEWAY_SERVICE)
        record = state.UniverseRecord(
            id="dtu-public-ca-test",
            name="public-ca-test",
            description=None,
            profile_path=tmp_path / "compose.yaml",
            twin_machine="box",
            created_at=state.now(),
        )

        overlay.export_ca(record, overlay.Overlay(None, [overlay.GATEWAY_SERVICE], ca, []))

        assert ca.read_text() == "PUBLIC ROOTS\nPUBLIC GATEWAY CERTIFICATE"
        assert stat.S_IMODE(ca.stat().st_mode) == 0o644
        assert stat.S_IMODE(ca.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(assets.stat().st_mode) == 0o700
        assert stat.S_IMODE(private_key.stat().st_mode) == 0o600
        assert private_key.read_text() == "PRIVATE KEY MUST STAY PRIVATE"
        assert not ca.with_suffix(".minted").exists()
    finally:
        os.umask(previous)


@pytest.fixture(autouse=True)
def no_host_ca(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(trust.CA_VARIABLE, raising=False)


def _profile(directory: Path, ca: list[str] | None = None, environment: dict[str, Any] | None = None) -> Profile:
    return Profile(
        path=directory / "compose.yaml",
        name="trust",
        description=None,
        twin_machine="box",
        services=["box"],
        x_dtu=XDtu(allow=["example.com"], ca=ca or []),
        config={"services": {"box": {"environment": environment} if environment is not None else {}}},
    )


def _bundle(profile: Profile) -> str:
    return trust.bundle(trust.sources(profile.path, profile.x_dtu))


def _configure(source: str, path: Path, directory: Path, monkeypatch: pytest.MonkeyPatch) -> Profile:
    """A profile that names `path` through `source`, the profile field or the host variable."""
    if source == trust.PROFILE_CA:
        return _profile(directory, [str(path)])
    monkeypatch.setenv(trust.CA_VARIABLE, str(path))
    return _profile(directory)


def _certifi() -> set[bytes]:
    return set(ssl.create_default_context(cafile=certifi.where()).get_ca_certs(binary_form=True))


def _ders(bundle: str) -> list[bytes]:
    return [ssl.PEM_cert_to_DER_cert(pem) for pem in trust.CERTIFICATE.findall(bundle)]


@pytest.mark.parametrize("source", SOURCES)
def test_extra_certificates_are_added_without_private_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    cert, key = certificate(tmp_path / "authority")
    configured = tmp_path / "configured.pem"
    configured.write_text(cert.read_text() + key.read_text() + "PRIVATE COMMENT")

    bundle = _bundle(_configure(source, configured, tmp_path, monkeypatch))

    assert cert.read_text() in bundle
    assert "PRIVATE" not in bundle
    assert set(_ders(bundle)) == _certifi() | {ssl.PEM_cert_to_DER_cert(cert.read_text())}


def test_a_relative_profile_entry_is_relative_to_the_profile_and_an_absolute_one_is_used_as_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "profile").mkdir()
    beside, _ = certificate(tmp_path / "profile" / "certs")
    elsewhere, _ = certificate(tmp_path / "elsewhere")
    monkeypatch.chdir(tmp_path / "elsewhere")

    bundle = _bundle(_profile(tmp_path / "profile", ["./certs/ca.pem", str(elsewhere)]))

    assert _ders(bundle)[-2:] == [
        ssl.PEM_cert_to_DER_cert(beside.read_text()),
        ssl.PEM_cert_to_DER_cert(elsewhere.read_text()),
    ]


@pytest.mark.parametrize("variable", [None, ""])
def test_empty_entries_and_an_empty_or_unset_variable_leave_only_certifi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str | None
) -> None:
    if variable is not None:
        monkeypatch.setenv(trust.CA_VARIABLE, variable)

    ders = _ders(_bundle(_profile(tmp_path, ["", ""])))

    assert len(ders) == len(set(ders))
    assert set(ders) == _certifi()


@pytest.mark.parametrize("variable", [*overlay.CA_ENVIRONMENT, "SSL_CERT_DIR"])
def test_host_ca_variables_are_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str) -> None:
    cert, _ = certificate(tmp_path / "host")
    hashed = tmp_path / "hashed"
    hashed.mkdir()
    (hashed / "12345678.0").write_text(cert.read_text())
    monkeypatch.setenv(variable, str(hashed if variable == "SSL_CERT_DIR" else cert))

    bundle = _bundle(_profile(tmp_path))

    assert cert.read_text() not in bundle
    assert set(_ders(bundle)) == _certifi()


def test_a_certificate_named_by_both_sources_appears_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cert, _ = certificate(tmp_path / "authority")
    monkeypatch.setenv(trust.CA_VARIABLE, str(cert))

    bundle = _bundle(_profile(tmp_path, [str(cert)]))

    assert bundle.count(cert.read_text()) == 1


def test_configured_ca_verifies_https_and_rejects_an_untrusted_certificate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cert, key = certificate(tmp_path / "trusted")
    other, other_key = certificate(tmp_path / "untrusted")
    baseline = ssl.create_default_context(cadata=_bundle(_profile(tmp_path)))
    corrected = ssl.create_default_context(cadata=_bundle(_profile(tmp_path, [str(cert)])))
    with https_server(cert, key) as port, https_server(other, other_key) as other_port:
        with pytest.raises(URLError, match="CERTIFICATE_VERIFY_FAILED"):
            urlopen(f"https://localhost:{port}", context=baseline)
        with urlopen(f"https://localhost:{port}", context=corrected) as response:
            assert response.read() == b"configured-ca-verified\n"
        with pytest.raises(URLError, match="CERTIFICATE_VERIFY_FAILED"):
            urlopen(f"https://localhost:{other_port}", context=corrected)


REASONS = {
    "missing": "file not found",
    "directory": "not readable",
    "latin-1": "not UTF-8",
    "no certificate": "no PEM certificate",
    "no end line": "a PEM certificate with no end line",
    "bad base64": "malformed certificate",
    "not DER": "malformed certificate",
}


def _write(path: Path, case: str) -> None:
    """A CA file that is wrong in the way `case` names."""
    if case == "directory":
        path.mkdir()
    elif case == "latin-1":
        path.write_bytes(b"\xff\xfe\x00certificate")
    elif case == "no certificate":
        path.write_text("not certificates")
    elif case == "no end line":
        path.write_text(f"{trust.BEGIN}\nAAAA\n")
    elif case == "bad base64":
        path.write_text(f"{trust.BEGIN}\nbroken\n-----END CERTIFICATE-----\n")
    elif case == "not DER":
        path.write_text(ssl.DER_cert_to_PEM_cert(b"not a certificate"))


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("case", list(REASONS))
def test_an_invalid_file_fails_naming_its_location_path_and_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str, case: str
) -> None:
    configured = tmp_path / "configured.pem"
    _write(configured, case)

    with pytest.raises(DigitalTwinUniverseError) as raised:
        _bundle(_configure(source, configured, tmp_path, monkeypatch))

    assert raised.value.code == "ca-trust-invalid"
    assert raised.value.message == (
        f"Cannot load CA certificates from {configured}, named by {source}[0]: {REASONS[case]}."
    )
    assert f"`{source}`" in raised.value.remedy


def test_the_variable_names_several_files_separated_by_the_path_separator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, _ = certificate(tmp_path / "first")
    second, _ = certificate(tmp_path / "second")
    monkeypatch.setenv(trust.CA_VARIABLE, os.pathsep.join(["", str(first), "", "", str(second), ""]))

    bundle = _bundle(_profile(tmp_path))

    assert _ders(bundle)[-2:] == [
        ssl.PEM_cert_to_DER_cert(first.read_text()),
        ssl.PEM_cert_to_DER_cert(second.read_text()),
    ]


def test_sources_are_labelled_by_profile_index_and_by_index_among_non_empty_variable_segments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(trust.CA_VARIABLE, os.pathsep.join(["", "relative.pem", "", "/absolute.pem"]))

    found = trust.sources(tmp_path / "compose.yaml", XDtu(ca=["", "./beside.pem"]))

    assert found == [
        trust.CaSource("x-dtu.ca[1]", (tmp_path / "beside.pem").resolve()),
        trust.CaSource("DIGITAL_TWIN_UNIVERSE_CA[0]", Path("relative.pem")),
        trust.CaSource("DIGITAL_TWIN_UNIVERSE_CA[1]", Path("/absolute.pem")),
    ]


def test_a_self_signed_trust_anchor_without_ca_constraints_is_kept(tmp_path: Path) -> None:
    cert, key = certificate(tmp_path / "self-signed", is_ca=False)

    bundle = _bundle(_profile(tmp_path, [str(cert)]))

    assert cert.read_text() in bundle
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=bundle)
    with https_server(cert, key) as port, urlopen(f"https://localhost:{port}", context=context) as response:
        assert response.status == 200


@pytest.mark.parametrize("is_ca", [True, False])
def test_private_key_der_appended_inside_a_certificate_block_is_rejected(tmp_path: Path, is_ca: bool) -> None:
    cert, key = certificate(tmp_path / "authority", is_ca=is_ca)
    private_der = base64.b64decode("".join(key.read_text().splitlines()[1:-1]))
    with_private_data = ssl.DER_cert_to_PEM_cert(ssl.PEM_cert_to_DER_cert(cert.read_text()) + private_der)
    accepted = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    accepted.load_verify_locations(cadata=with_private_data)
    cert.write_text(with_private_data)

    with pytest.raises(DigitalTwinUniverseError) as raised:
        _bundle(_profile(tmp_path, [str(cert)]))
    assert raised.value.code == "ca-trust-invalid"
    assert raised.value.message.endswith(": data after the certificate.")


def test_x_dtu_takes_ca_and_still_rejects_unknown_keys() -> None:
    assert XDtu.model_validate({"ca": ["./internal-root.pem", ""]}).ca == ["./internal-root.pem", ""]
    with pytest.raises(ValidationError):
        XDtu.model_validate({"ca": [], "trust": ["./internal-root.pem"]})


def test_the_gateway_verifies_upstreams_with_the_bundle_it_shares_with_builds_and_services(
    tmp_path: Path, state_root: Path
) -> None:
    cert, _ = certificate(tmp_path / "authority")

    rendered = overlay.render(universe_record(), _profile(tmp_path, [str(cert)]))

    assert rendered.path is not None
    assert rendered.ca_path is not None
    assert cert.read_text() in rendered.ca_path.read_text()
    assert stat.S_IMODE(rendered.ca_path.stat().st_mode) == 0o644
    services = yaml.safe_load(rendered.path.read_text())["services"]
    gateway = services[overlay.GATEWAY_SERVICE]
    assert f"{rendered.ca_path}:{overlay.CA_MOUNT}:ro" in gateway["volumes"]
    assert f"ssl_verify_upstream_trusted_ca={overlay.CA_MOUNT}" in gateway["command"]
    assert services["box"]["volumes"] == [f"{rendered.ca_path}:{overlay.CA_MOUNT}:ro"]


def _without_gateway(directory: Path, x_dtu: XDtu, environment: dict[str, Any] | None = None) -> Profile:
    """A twin that builds and a service from an image, in a profile that asks for no gateway."""
    services: dict[str, Any] = {
        "box": {"build": {"context": str(directory)}, "environment": environment or {}},
        "mock": {"image": "python:3.12-alpine"},
    }
    return Profile(directory / "compose.yaml", "plain", None, "box", list(services), x_dtu, {"services": services})


PROXY = ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "NODE_USE_ENV_PROXY", "UV_NO_GITHUB_FAST_PATH")


def test_without_a_gateway_or_extra_ca_nothing_is_rendered(tmp_path: Path, state_root: Path) -> None:
    rendered = overlay.render(universe_record(), _without_gateway(tmp_path, XDtu(ca=["", ""])))

    assert rendered == overlay.Overlay(path=None, bootstrap=[], ca_path=None, gateway_builds=[])


@pytest.mark.parametrize("source", SOURCES)
def test_without_a_gateway_extra_ca_mounts_the_bundle_with_no_proxy(
    tmp_path: Path, state_root: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    cert, _ = certificate(tmp_path / "authority")
    x_dtu = XDtu(ca=[str(cert)])
    if source == trust.CA_VARIABLE:
        monkeypatch.setenv(trust.CA_VARIABLE, str(cert))
        x_dtu = XDtu()

    rendered = overlay.render(universe_record(), _without_gateway(tmp_path, x_dtu))

    assert rendered.path is not None
    assert rendered.ca_path is not None
    assert rendered.bootstrap == []
    assert rendered.gateway_builds == []
    assert not rendered.has_gateway
    assert set(_ders(rendered.ca_path.read_text())) == _certifi() | {ssl.PEM_cert_to_DER_cert(cert.read_text())}
    assert stat.S_IMODE(rendered.ca_path.stat().st_mode) == 0o644
    services = yaml.safe_load(rendered.path.read_text())["services"]
    assert set(services) == {"box", "mock"}
    for name in ("box", "mock"):
        environment = services[name]["environment"]
        assert {variable: environment[variable] for variable in overlay.CA_ENVIRONMENT} == dict.fromkeys(
            overlay.CA_ENVIRONMENT, overlay.CA_MOUNT
        )
        assert environment["UV_SYSTEM_CERTS"] == environment["UV_NATIVE_TLS"] == "true"
        assert not set(PROXY) & environment.keys()
        assert services[name]["volumes"] == [f"{rendered.ca_path}:{overlay.CA_MOUNT}:ro"]
        assert "depends_on" not in services[name]
        assert "image" not in services[name]
    assert services["box"]["build"] == {"additional_contexts": {overlay.CA_CONTEXT: str(rendered.ca_path.parent)}}
    assert "build" not in services["mock"]


def test_served_repositories_without_a_gateway_get_the_bundle_beside_the_git_service(
    tmp_path: Path, state_root: Path, make_repository: MakeRepository
) -> None:
    cert, _ = certificate(tmp_path / "authority")
    repository = make_repository("probe", {"README.md": "probe\n"})
    x_dtu = XDtu(repositories=[Repository(path=repository)], ca=[str(cert)])

    rendered = overlay.render(universe_record(), _without_gateway(tmp_path, x_dtu))

    assert rendered.path is not None
    assert rendered.bootstrap == [overlay.GIT_SERVICE]
    assert not rendered.has_gateway
    services = yaml.safe_load(rendered.path.read_text())["services"]
    assert overlay.GIT_SERVICE in services
    assert overlay.GATEWAY_SERVICE not in services
    assert services["box"]["depends_on"] == {overlay.GIT_SERVICE: {"condition": "service_healthy"}}
    assert services["box"]["volumes"] == [f"{rendered.ca_path}:{overlay.CA_MOUNT}:ro"]
    assert services["box"]["environment"]["SSL_CERT_FILE"] == overlay.CA_MOUNT
    assert not set(PROXY) & services["box"]["environment"].keys()


def test_without_a_gateway_the_rendered_bundle_is_final(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ca = tmp_path / "ca.crt"
    ca.write_text("PUBLIC ROOTS")

    def no_containers(identity: str) -> list[Any]:
        raise AssertionError("a universe without a gateway has no minted authority to look for")

    monkeypatch.setattr(overlay, "project_containers", no_containers)

    overlay.export_ca(universe_record(), overlay.Overlay(tmp_path / "dtu.yaml", [overlay.GIT_SERVICE], ca, []))

    assert ca.read_text() == "PUBLIC ROOTS"


def test_explicit_service_trust_takes_precedence_without_a_gateway(tmp_path: Path, state_root: Path) -> None:
    explicit = dict.fromkeys((*overlay.CA_ENVIRONMENT, "UV_NATIVE_TLS"), "/explicit/ca.pem")
    profile = _without_gateway(tmp_path, XDtu(ca=[str(certificate(tmp_path / "authority")[0])]), explicit)

    rendered = overlay.render(universe_record(), profile)

    assert rendered.path is not None
    environment = yaml.safe_load(rendered.path.read_text())["services"]["box"]["environment"]
    assert environment == {}


@pytest.mark.parametrize("value", ["/explicit/ca.pem", "", None])
def test_explicit_profile_trust_takes_precedence(tmp_path: Path, value: str | None) -> None:
    explicit = dict.fromkeys((*overlay.CA_ENVIRONMENT, "UV_SYSTEM_CERTS", "UV_NATIVE_TLS"), value)
    profile = _profile(tmp_path, environment=explicit)
    wiring = overlay._wiring("box", universe_record(), profile, tmp_path / "ca.crt", ["gateway"], "")
    assert not explicit.keys() & wiring["environment"].keys()
    assert wiring["environment"]["HTTPS_PROXY"] == "http://gateway:3128"


@pytest.mark.parametrize("variable", ["UV_SYSTEM_CERTS", "UV_NATIVE_TLS"])
@pytest.mark.parametrize("value", ["false", "", None])
def test_either_explicit_uv_alias_suppresses_both_defaults(tmp_path: Path, variable: str, value: str | None) -> None:
    profile = _profile(tmp_path, environment={variable: value})
    wiring = overlay._wiring("box", universe_record(), profile, tmp_path / "ca.crt", ["gateway"], "")
    assert "UV_SYSTEM_CERTS" not in wiring["environment"]
    assert "UV_NATIVE_TLS" not in wiring["environment"]
    assert wiring["environment"]["SSL_CERT_FILE"] == overlay.CA_MOUNT
