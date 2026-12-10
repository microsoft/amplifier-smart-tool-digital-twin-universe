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
    public: list[bytes] = []
    for path in files:
        public.extend(_load_certificates(context, path, "public/system CA file"))
    for variable in CA_ENVIRONMENT:
        if value := os.environ.get(variable):
            public.extend(_load_certificates(context, Path(value), variable))
    for directory in defaults.openssl_capath.split(os.pathsep):
        if directory and Path(directory).is_dir():
            public.extend(_load_directory(context, Path(directory), "OpenSSL system CA directory"))
    if value := os.environ.get("SSL_CERT_DIR"):
        for directory in value.split(os.pathsep):
            if directory:
                public.extend(_load_directory(context, Path(directory), "SSL_CERT_DIR"))
    roots = dict.fromkeys([*context.get_ca_certs(binary_form=True), *public])
    return "".join(ssl.DER_cert_to_PEM_cert(cert) for cert in roots)


def _load_directory(context: ssl.SSLContext, directory: Path, variable: str) -> list[bytes]:
    try:
        paths = sorted(directory.iterdir())
    except OSError as error:
        raise _invalid(variable, str(directory)) from error
    certificates: list[bytes] = []
    for path in paths:
        if HASHED_CERTIFICATE.fullmatch(path.name):
            certificates.extend(_load_certificates(context, path, variable))
    return certificates


def _load_certificates(context: ssl.SSLContext, path: Path, variable: str) -> list[bytes]:
    try:
        text = path.read_text(encoding="utf-8")
        certificates = CERTIFICATE.findall(text)
        if not certificates or len(certificates) != text.count("-----BEGIN CERTIFICATE-----"):
            raise ValueError("missing or incomplete PEM certificates")
        # Never carry keys, comments, or other data from a caller's file into a public build context.
        context.load_verify_locations(cadata="\n".join(certificates))
        # get_ca_certs omits accepted trust anchors without CA basicConstraints, such as system snakeoil certs.
        return [_certificate_der(cert) for cert in certificates]
    except (OSError, UnicodeError, ValueError, ssl.SSLError) as error:
        raise _invalid(variable, str(path)) from error


def _certificate_der(certificate: str) -> bytes:
    der = ssl.PEM_cert_to_DER_cert(certificate)
    if len(der) < 2 or der[0] != 0x30:
        raise ValueError("not a DER certificate sequence")
    length = der[1]
    header = 2
    if length & 0x80:
        size = length & 0x7F
        if not size or size > len(der) - header:
            raise ValueError("invalid DER certificate length")
        header += size
        length = int.from_bytes(der[2:header], "big")
        if der[2] == 0 or length < 0x80:
            raise ValueError("non-DER certificate length")
    # OpenSSL accepts bytes after the X.509 sequence, including private-key DER in the same PEM block.
    if header + length != len(der):
        raise ValueError("trailing or incomplete DER certificate data")
    return der


def _invalid(variable: str, path: str) -> DigitalTwinUniverseError:
    return DigitalTwinUniverseError(
        "ca-trust-invalid",
        f"Cannot load public CA certificates from {variable}={path}.",
        "Provide readable PEM CA certificates (OpenSSL hashed directories for CA directories); fix or unset configured CA settings.",
    )
