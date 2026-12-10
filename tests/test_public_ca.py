"""A public trust bundle stays readable without widening private state permissions."""

import base64
import os
from pathlib import Path
import ssl
import stat
from types import SimpleNamespace
from urllib.error import URLError
from urllib.request import urlopen

from ca_fakes import certificate, https_server
import certifi
import pytest

from digital_twin_universe.capabilities.universe import overlay, state, trust
from digital_twin_universe.capabilities.universe.profile import Profile, XDtu
from digital_twin_universe.schemas import DigitalTwinUniverseError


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


@pytest.fixture
def clean_trust(monkeypatch: pytest.MonkeyPatch) -> None:
    for variable in (*overlay.CA_ENVIRONMENT, "SSL_CERT_DIR"):
        monkeypatch.delenv(variable, raising=False)


@pytest.mark.parametrize("variable", overlay.CA_ENVIRONMENT)
def test_configured_public_certificates_are_added_without_private_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_trust: None, variable: str
) -> None:
    cert, key = certificate(tmp_path / "authority")
    configured = tmp_path / "configured.pem"
    configured.write_text(cert.read_text() + key.read_text() + "PRIVATE COMMENT")
    monkeypatch.setenv(variable, str(configured))

    roots = trust.public_roots()

    assert cert.read_text() in roots
    assert "PRIVATE" not in roots
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=roots)
    assert len(context.get_ca_certs()) > 1


def test_configured_ca_verifies_https_and_rejects_an_untrusted_certificate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_trust: None
) -> None:
    cert, key = certificate(tmp_path / "trusted")
    other, other_key = certificate(tmp_path / "untrusted")
    baseline = ssl.create_default_context(cadata=trust.public_roots())
    monkeypatch.setenv("SSL_CERT_FILE", str(cert))
    corrected = ssl.create_default_context(cadata=trust.public_roots())
    with https_server(cert, key) as port, https_server(other, other_key) as other_port:
        with pytest.raises(URLError, match="CERTIFICATE_VERIFY_FAILED"):
            urlopen(f"https://localhost:{port}", context=baseline)
        with urlopen(f"https://localhost:{port}", context=corrected) as response:
            assert response.read() == b"configured-ca-verified\n"
        with pytest.raises(URLError, match="CERTIFICATE_VERIFY_FAILED"):
            urlopen(f"https://localhost:{other_port}", context=corrected)


@pytest.mark.parametrize(
    "contents", [None, "not certificates", "-----BEGIN CERTIFICATE-----\nbroken\n-----END CERTIFICATE-----"]
)
def test_invalid_configured_trust_fails_explicitly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_trust: None, contents: str | None
) -> None:
    configured = tmp_path / "configured.pem"
    if contents is not None:
        configured.write_text(contents)
    monkeypatch.setenv("SSL_CERT_FILE", str(configured))

    with pytest.raises(DigitalTwinUniverseError) as raised:
        trust.public_roots()
    assert raised.value.code == "ca-trust-invalid"
    assert "SSL_CERT_FILE" in raised.value.message


def test_openssl_hashed_directory_certificates_are_exported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_trust: None
) -> None:
    cert, key = certificate(tmp_path / "authority")
    directory = tmp_path / "hashed"
    directory.mkdir()
    (directory / "12345678.0").write_text(cert.read_text())
    (directory / "unrelated-key.pem").write_text(key.read_text())
    monkeypatch.setenv("SSL_CERT_DIR", str(directory))

    roots = trust.public_roots()
    assert cert.read_text() in roots
    assert "PRIVATE" not in roots


@pytest.mark.parametrize("value", ["/explicit/ca.pem", "", None])
def test_explicit_profile_trust_takes_precedence(tmp_path: Path, value: str | None) -> None:
    explicit = dict.fromkeys((*overlay.CA_ENVIRONMENT, "UV_SYSTEM_CERTS", "UV_NATIVE_TLS"), value)
    profile = Profile(
        path=tmp_path / "compose.yaml",
        name="explicit",
        description=None,
        twin_machine="box",
        services=["box"],
        x_dtu=XDtu(allow=["example.com"]),
        config={"services": {"box": {"environment": explicit}}},
    )
    record = state.UniverseRecord(
        id="dtu-explicit",
        name="explicit",
        description=None,
        profile_path=profile.path,
        twin_machine="box",
        created_at=state.now(),
    )
    wiring = overlay._wiring("box", record, profile, tmp_path / "ca.crt", ["gateway"], "")
    assert not explicit.keys() & wiring["environment"].keys()
    assert wiring["environment"]["HTTPS_PROXY"] == "http://gateway:3128"


def test_no_extra_ca_keeps_public_and_system_roots(clean_trust: None) -> None:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=trust.public_roots())
    original = ssl.create_default_context()
    public = ssl.create_default_context(cafile=certifi.where())
    actual = set(context.get_ca_certs(binary_form=True))
    assert set(original.get_ca_certs(binary_form=True)) <= actual
    assert set(public.get_ca_certs(binary_form=True)) <= actual


@pytest.mark.parametrize("variable", ["UV_SYSTEM_CERTS", "UV_NATIVE_TLS"])
@pytest.mark.parametrize("value", ["false", "", None])
def test_either_explicit_uv_alias_suppresses_both_defaults(tmp_path: Path, variable: str, value: str | None) -> None:
    profile = Profile(
        path=tmp_path / "compose.yaml",
        name="explicit",
        description=None,
        twin_machine="box",
        services=["box"],
        x_dtu=XDtu(allow=["example.com"]),
        config={"services": {"box": {"environment": {variable: value}}}},
    )
    record = state.UniverseRecord(
        id="dtu-explicit",
        name="explicit",
        description=None,
        profile_path=profile.path,
        twin_machine="box",
        created_at=state.now(),
    )
    wiring = overlay._wiring("box", record, profile, tmp_path / "ca.crt", ["gateway"], "")
    assert "UV_SYSTEM_CERTS" not in wiring["environment"]
    assert "UV_NATIVE_TLS" not in wiring["environment"]


def test_default_openssl_hashed_directory_roots_are_exported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_trust: None
) -> None:
    cert, _ = certificate(tmp_path / "authority")
    directory = tmp_path / "system-hashed"
    directory.mkdir()
    (directory / "12345678.0").write_text(cert.read_text())
    defaults = ssl.get_default_verify_paths()._replace(
        openssl_cafile=str(tmp_path / "absent.pem"),
        openssl_capath=str(directory),
    )
    monkeypatch.setattr(trust.ssl, "get_default_verify_paths", lambda: defaults)

    assert cert.read_text() in trust.public_roots()


@pytest.mark.parametrize("source", ["SSL_CERT_FILE", "system-directory"])
def test_valid_self_signed_trust_anchor_without_ca_constraints_is_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_trust: None, source: str
) -> None:
    cert, key = certificate(tmp_path / "self-signed", is_ca=False)
    if source == "SSL_CERT_FILE":
        monkeypatch.setenv(source, str(cert))
    else:
        directory = tmp_path / "system-hashed"
        directory.mkdir()
        (directory / "12345678.0").write_text(cert.read_text())
        defaults = ssl.get_default_verify_paths()._replace(openssl_capath=str(directory))
        monkeypatch.setattr(trust.ssl, "get_default_verify_paths", lambda: defaults)
    roots = trust.public_roots()
    assert cert.read_text() in roots
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=roots)
    with https_server(cert, key) as port, urlopen(f"https://localhost:{port}", context=context) as response:
        assert response.status == 200


@pytest.mark.parametrize("is_ca", [True, False])
def test_private_key_der_appended_inside_a_certificate_block_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_trust: None, is_ca: bool
) -> None:
    cert, key = certificate(tmp_path / "authority", is_ca=is_ca)
    private_der = base64.b64decode("".join(key.read_text().splitlines()[1:-1]))
    with_private_data = ssl.DER_cert_to_PEM_cert(ssl.PEM_cert_to_DER_cert(cert.read_text()) + private_der)
    accepted = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    accepted.load_verify_locations(cadata=with_private_data)
    cert.write_text(with_private_data)
    monkeypatch.setenv("SSL_CERT_FILE", str(cert))

    with pytest.raises(DigitalTwinUniverseError) as raised:
        trust.public_roots()
    assert raised.value.code == "ca-trust-invalid"
