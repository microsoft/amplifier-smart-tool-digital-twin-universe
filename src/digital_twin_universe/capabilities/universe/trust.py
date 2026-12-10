"""The CA bundle a universe mounts into every service and hands to every build, and to the gateway when it has one.

It holds certifi's public roots and only the extra CA certificates named explicitly: the PEM files a profile lists
in `x-dtu.ca`, and the PEM files the host names in `DIGITAL_TWIN_UNIVERSE_CA`, separated by `os.pathsep`. Host
trust stores and host CA variables are never read, so a universe does not inherit everything its host trusts.
Validation and the bundle list and load these files through the same functions, so they cannot disagree.
"""

import os
from pathlib import Path
import re
import ssl
from typing import NamedTuple

import certifi

from digital_twin_universe.capabilities.universe.profile import X_DTU, XDtu
from digital_twin_universe.schemas import DigitalTwinUniverseError

CA_VARIABLE = "DIGITAL_TWIN_UNIVERSE_CA"
PROFILE_CA = f"{X_DTU}.ca"
BEGIN = "-----BEGIN CERTIFICATE-----"
CERTIFICATE = re.compile(rf"{BEGIN}\s+.*?-----END CERTIFICATE-----", re.DOTALL)
MALFORMED = "malformed certificate"


class CaSource(NamedTuple):
    """One CA file a universe is asked to trust, and where it was named, such as `x-dtu.ca[0]`."""

    location: str
    path: Path


def sources(profile_path: Path, x_dtu: XDtu) -> list[CaSource]:
    """Every extra CA file, in bundle order: `x-dtu.ca`, then `DIGITAL_TWIN_UNIVERSE_CA`.

    An empty entry adds nothing. A profile entry is labelled by its index in `x-dtu.ca`, empty entries included,
    and a relative one is relative to the profile's directory. A variable entry is labelled by its index among the
    variable's non-empty segments and used as the host gives it.
    """
    found: list[CaSource] = []
    for index, entry in enumerate(x_dtu.ca):
        if entry:
            path = Path(entry)
            path = path if path.is_absolute() else (profile_path.parent / path).resolve()
            found.append(CaSource(f"{PROFILE_CA}[{index}]", path))
    segments = [segment for segment in os.environ.get(CA_VARIABLE, "").split(os.pathsep) if segment]
    found.extend(CaSource(f"{CA_VARIABLE}[{index}]", Path(segment)) for index, segment in enumerate(segments))
    return found


def load(source: CaSource) -> list[bytes]:
    """The certificates in one CA file, as DER, and nothing else from it.

    Raises:
        DigitalTwinUniverseError: `ca-trust-invalid`, naming the location, the path, and what is wrong: the file is
            not found, not readable, or not UTF-8, or holds no PEM certificate, a malformed one, or data after one.
    """
    try:
        text = source.path.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise _invalid(source, "file not found") from error
    except OSError as error:
        raise _invalid(source, "not readable") from error
    except UnicodeError as error:
        raise _invalid(source, "not UTF-8") from error
    if BEGIN not in text:
        raise _invalid(source, "no PEM certificate")
    certificates = CERTIFICATE.findall(text)
    if len(certificates) != text.count(BEGIN):
        raise _invalid(source, "a PEM certificate with no end line")
    # Never carry keys, comments, or other data from a caller's file into a public build context.
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata="\n".join(certificates))
        # Converted one by one rather than read back with get_ca_certs, which omits a self-signed leaf without CA
        # basicConstraints even though OpenSSL accepts it as a trust anchor.
        return [_certificate_der(certificate) for certificate in certificates]
    except ssl.SSLError as error:
        raise _invalid(source, MALFORMED) from error
    except ValueError as error:
        raise _invalid(source, str(error)) from error


def bundle(extra: list[CaSource]) -> str:
    """Certifi's public roots, then the certificates in `extra`, as PEM, each certificate once.

    `extra` is what `sources` returned. It is taken rather than read again, since the host environment it comes
    from can change between deciding to mount a bundle and writing one.

    Raises:
        DigitalTwinUniverseError: `ca-trust-invalid` from `load`, for the first file that cannot be loaded.
    """
    public = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    public.load_verify_locations(cafile=certifi.where())
    certificates = public.get_ca_certs(binary_form=True)
    for source in extra:
        certificates.extend(load(source))
    return "".join(ssl.DER_cert_to_PEM_cert(certificate) for certificate in dict.fromkeys(certificates))


def _certificate_der(certificate: str) -> bytes:
    """The DER of one PEM block, raising `ValueError` with the reason `load` reports when it is not exactly one."""
    try:
        der = ssl.PEM_cert_to_DER_cert(certificate)
    except ValueError as error:
        raise ValueError(MALFORMED) from error
    if len(der) < 2 or der[0] != 0x30:
        raise ValueError(MALFORMED)
    length = der[1]
    header = 2
    if length & 0x80:
        size = length & 0x7F
        if not size or size > len(der) - header:
            raise ValueError(MALFORMED)
        header += size
        length = int.from_bytes(der[2:header], "big")
        if der[2] == 0 or length < 0x80:
            raise ValueError(MALFORMED)
    if header + length > len(der):
        raise ValueError(MALFORMED)
    # OpenSSL accepts bytes after the X.509 sequence, including private-key DER in the same PEM block.
    if header + length < len(der):
        raise ValueError("data after the certificate")
    return der


def _invalid(source: CaSource, reason: str) -> DigitalTwinUniverseError:
    if source.location.startswith(PROFILE_CA):
        leave_out = f"remove the entry from `{PROFILE_CA}`"
    else:
        leave_out = f"remove it from `{CA_VARIABLE}`"
    return DigitalTwinUniverseError(
        "ca-trust-invalid",
        f"Cannot load CA certificates from {source.path}, named by {source.location}: {reason}.",
        f"Point it at a readable UTF-8 PEM file of well-formed certificates, or {leave_out}.",
    )
