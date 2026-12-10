"""Public certificates carried by the gateway's build context and runtime mount."""

import os
from pathlib import Path
import re
import ssl

import certifi

from digital_twin_universe.schemas import DigitalTwinUniverseError

CA_ENVIRONMENT = (
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "GIT_SSL_CAINFO",
    "NODE_EXTRA_CA_CERTS",
    "PIP_CERT",
    "CURL_CA_BUNDLE",
)
CERTIFICATE = re.compile(r"-----BEGIN CERTIFICATE-----\s+.*?-----END CERTIFICATE-----", re.DOTALL)
HASHED_CERTIFICATE = re.compile(r"[0-9a-fA-F]{8}\.\d+")


def public_roots() -> str:
    """Add configured trust to public/system roots, exporting certificates rather than source files."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    defaults = ssl.get_default_verify_paths()
    files = [Path(certifi.where())]
    if Path(defaults.openssl_cafile).is_file():
        files.append(Path(defaults.openssl_cafile))
    for path in files:
        context.load_verify_locations(cafile=str(path))
    for variable in CA_ENVIRONMENT:
        if value := os.environ.get(variable):
            _load_certificates(context, Path(value), variable)
    for directory in defaults.openssl_capath.split(os.pathsep):
        if directory and Path(directory).is_dir():
            _load_directory(context, Path(directory), "OpenSSL system CA directory")
    if value := os.environ.get("SSL_CERT_DIR"):
        for directory in value.split(os.pathsep):
            if directory:
                _load_directory(context, Path(directory), "SSL_CERT_DIR")
    return "".join(ssl.DER_cert_to_PEM_cert(cert) for cert in context.get_ca_certs(binary_form=True))


def _load_directory(context: ssl.SSLContext, directory: Path, variable: str) -> None:
    try:
        paths = sorted(directory.iterdir())
    except OSError as error:
        raise _invalid(variable, str(directory)) from error
    for path in paths:
        if HASHED_CERTIFICATE.fullmatch(path.name):
            _load_certificates(context, path, variable)


def _load_certificates(context: ssl.SSLContext, path: Path, variable: str) -> None:
    try:
        text = path.read_text(encoding="utf-8")
        certificates = CERTIFICATE.findall(text)
        if not certificates or len(certificates) != text.count("-----BEGIN CERTIFICATE-----"):
            raise ValueError("missing or incomplete PEM certificates")
        configured = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        configured.load_verify_locations(cadata="\n".join(certificates))
        if not configured.get_ca_certs():
            raise ValueError("no CA certificates")
        # Never carry keys, comments, or other data from a caller's file into a public build context.
        context.load_verify_locations(cadata="\n".join(certificates))
    except (OSError, UnicodeError, ValueError, ssl.SSLError) as error:
        raise _invalid(variable, str(path)) from error


def _invalid(variable: str, path: str) -> DigitalTwinUniverseError:
    return DigitalTwinUniverseError(
        "ca-trust-invalid",
        f"Cannot load public CA certificates from {variable}={path}.",
        "Provide readable PEM CA certificates (OpenSSL hashed directories for CA directories); fix or unset configured CA settings.",
    )
