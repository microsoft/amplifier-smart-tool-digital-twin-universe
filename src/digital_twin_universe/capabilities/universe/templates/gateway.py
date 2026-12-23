"""The universe's gateway: rewrite what the profile redirects, refuse what it does not allow, pass the rest through.

A mitmproxy addon. The rules arrive as JSON in the environment so this file is the same in every universe, and
every decision it makes is printed, so `docker compose logs gateway` says why a request went where it did.
When container proxy variables (`HTTPS_PROXY` / `HTTP_PROXY`) are present, mitmproxy chains external traffic to
that upstream proxy while routing rewritten internal services and `NO_PROXY` hosts directly.
"""

from collections.abc import Mapping
import ipaddress
import json
import os
import re
import sys
from typing import NamedTuple
from urllib.parse import ParseResult, unquote, urlparse

from mitmproxy import connection, ctx, http
from mitmproxy.proxy import layer
from mitmproxy.proxy.layers.http import _upstream_proxy

RULES = json.loads(os.environ.get("DTU_RULES", "[]"))
ALLOW = [host.lower() for host in json.loads(os.environ.get("DTU_ALLOW", "[]"))]
INTERNAL_HOSTS = frozenset(
    {
        "localhost",
        "127.0.0.1",
        "::1",
        *(host.lower() for host in json.loads(os.environ.get("DTU_INTERNAL_HOSTS", "[]"))),
    }
)
GIT_SUFFIX = ".git"
DEFAULT_PORTS = {"http": 80, "https": 443}
HOST_LABEL_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9_-]*[a-z0-9])?$", re.IGNORECASE)


class UpstreamProxy(NamedTuple):
    mode_spec: str
    via: tuple[str, tuple[str, int]]
    auth: str | None


class UpstreamConfig(NamedTuple):
    primary: UpstreamProxy
    http_proxy: UpstreamProxy | None
    https_proxy: UpstreamProxy | None

    def for_scheme(self, scheme: str) -> UpstreamProxy:
        if scheme.lower() == "http":
            return self.http_proxy or self.primary
        return self.https_proxy or self.primary


UPSTREAM: UpstreamConfig | None = None
NO_PROXY_ENTRIES: tuple[str, ...] = ()
_UPSTREAM_CONFIGURED = False


def _has_control_or_space(value: str) -> bool:
    return any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _is_valid_host(host: str) -> bool:
    if not host or len(host) > 255:
        return False
    if ":" in host:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return False
        return True
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    labels = host.split(".")
    if all(label.isdigit() for label in labels):
        return False
    return all(HOST_LABEL_PATTERN.match(label) is not None for label in labels)


def _parse_upstream_auth(var_name: str, parsed_netloc: str, username: str | None, password: str | None) -> str | None:
    if "@" not in parsed_netloc:
        return None
    if parsed_netloc.count("@") > 1:
        raise ValueError(f"invalid upstream proxy in {var_name}: invalid userinfo")
    if not username:
        raise ValueError(f"invalid upstream proxy in {var_name}: empty username")
    decoded_user = unquote(username)
    decoded_password = unquote(password or "")
    if (
        not decoded_user
        or ":" in decoded_user
        or _has_control_or_space(decoded_user)
        or _has_control_or_space(decoded_password)
    ):
        raise ValueError(f"invalid upstream proxy in {var_name}: invalid credentials")
    return f"{decoded_user}:{decoded_password}"


def _parse_port(var_name: str, parsed: ParseResult, scheme: str) -> int:
    try:
        port = parsed.port
    except ValueError:
        raise ValueError(f"invalid upstream proxy in {var_name}: invalid port") from None
    resolved_port = DEFAULT_PORTS[scheme] if port is None else port
    if not (1 <= resolved_port <= 65535):
        raise ValueError(f"invalid upstream proxy in {var_name}: port out of range")
    return resolved_port


def _parse_upstream_proxy(var_name: str, raw: str) -> UpstreamProxy:
    """Validate an upstream HTTP/HTTPS proxy URL without ever including credentials in error messages."""
    if _has_control_or_space(raw):
        raise ValueError(f"invalid upstream proxy in {var_name}: contains whitespace or control characters")
    try:
        parsed = urlparse(raw)
    except ValueError:
        raise ValueError(f"invalid upstream proxy in {var_name}: malformed URL") from None
    scheme = parsed.scheme.lower()
    if scheme not in DEFAULT_PORTS:
        raise ValueError(f"invalid upstream proxy in {var_name}: scheme must be http or https")
    if parsed.path not in {"", "/"} or parsed.params or parsed.query or parsed.fragment:
        raise ValueError(f"invalid upstream proxy in {var_name}: path, query, and fragment are not allowed")
    auth = _parse_upstream_auth(var_name, parsed.netloc, parsed.username, parsed.password)
    host = parsed.hostname
    if not host or not _is_valid_host(host):
        raise ValueError(f"invalid upstream proxy in {var_name}: missing or invalid host")
    resolved_port = _parse_port(var_name, parsed, scheme)
    formatted_host = f"[{host}]" if ":" in host else host
    return UpstreamProxy(
        mode_spec=f"upstream:{scheme}://{formatted_host}:{resolved_port}",
        via=(scheme, (host, resolved_port)),
        auth=auth,
    )


def _env_proxy(env: Mapping[str, str], upper: str, lower: str) -> tuple[str, str] | None:
    for name in (upper, lower):
        value = env.get(name)
        if value:
            return name, value
    return None


def _load_upstream(env: Mapping[str, str]) -> UpstreamConfig | None:
    https_entry = _env_proxy(env, "HTTPS_PROXY", "https_proxy")
    http_entry = _env_proxy(env, "HTTP_PROXY", "http_proxy")
    https_proxy = _parse_upstream_proxy(*https_entry) if https_entry is not None else None
    http_proxy = _parse_upstream_proxy(*http_entry) if http_entry is not None else None
    if https_proxy is None and http_proxy is None:
        return None
    if https_proxy is not None and http_proxy is not None and https_proxy.auth != http_proxy.auth:
        raise ValueError("invalid upstream proxy configuration: HTTP_PROXY and HTTPS_PROXY credentials differ")
    primary = https_proxy or http_proxy
    assert primary is not None
    return UpstreamConfig(primary=primary, http_proxy=http_proxy, https_proxy=https_proxy)


def _parse_no_proxy(env: Mapping[str, str]) -> tuple[str, ...]:
    raw = env.get("NO_PROXY") or env.get("no_proxy") or ""
    return tuple(entry.strip().lower() for entry in raw.split(",") if entry.strip())


def _normalize_host(host: str) -> str:
    lowered = host.strip().lower().rstrip(".")
    if lowered.startswith("[") and lowered.endswith("]"):
        return lowered[1:-1]
    return lowered


def _parse_entry_port(port_text: str) -> int | None:
    if not port_text or not port_text.isascii() or not port_text.isdigit():
        return None
    port = int(port_text)
    return port if 1 <= port <= 65535 else None


def _split_entry_host_port(entry: str) -> tuple[str, int | None] | None:
    if entry.startswith("["):
        end = entry.find("]")
        if end == -1:
            return None
        host, rest = entry[1:end], entry[end + 1 :]
        if not rest:
            return host, None
        if not rest.startswith(":"):
            return None
        port = _parse_entry_port(rest[1:])
        return (host, port) if port is not None else None
    if entry.count(":") == 1:
        host, _, port_text = entry.partition(":")
        port = _parse_entry_port(port_text)
        return (host, port) if port is not None else None
    return entry, None


def _entry_matches_host(
    entry: str,
    normalized: str,
    port: int | None,
    host_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None,
) -> bool:
    if entry == "*":
        return True
    if "/" in entry:
        if host_ip is None:
            return False
        try:
            return host_ip in ipaddress.ip_network(entry, strict=False)
        except ValueError:
            return False
    split = _split_entry_host_port(entry)
    if split is None:
        return False
    raw_host, entry_port = split
    if entry_port is not None and port != entry_port:
        return False
    bare = raw_host.rstrip(".").lstrip(".")
    if not bare:
        return False
    if host_ip is not None:
        try:
            return host_ip == ipaddress.ip_address(bare)
        except ValueError:
            return False
    return normalized == bare or normalized.endswith(f".{bare}")


def _matches_no_proxy(host: str, entries: tuple[str, ...], port: int | None = None) -> bool:
    normalized = _normalize_host(host)
    if not normalized or not entries:
        return False
    try:
        host_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = ipaddress.ip_address(normalized)
    except ValueError:
        host_ip = None
    return any(_entry_matches_host(entry, normalized, port, host_ip) for entry in entries)


def _bypass_upstream(
    host: str,
    port: int | None = None,
    internal_hosts: frozenset[str] = INTERNAL_HOSTS,
    no_proxy_entries: tuple[str, ...] | None = None,
) -> bool:
    normalized = _normalize_host(host)
    if not normalized:
        return False
    # Compose services and single-label internal names never route through an external upstream proxy.
    if normalized in internal_hosts or ("." not in normalized and ":" not in normalized):
        return True
    entries = NO_PROXY_ENTRIES if no_proxy_entries is None else no_proxy_entries
    return _matches_no_proxy(normalized, entries, port=port)


def _load_config(env: Mapping[str, str] | None = None) -> UpstreamConfig | None:
    global UPSTREAM, NO_PROXY_ENTRIES
    source = os.environ if env is None else env
    UPSTREAM = _load_upstream(source)
    NO_PROXY_ENTRIES = _parse_no_proxy(source)
    return UPSTREAM


def _apply_upstream_options(env: Mapping[str, str] | None = None) -> UpstreamConfig | None:
    upstream = _load_config(env)
    if upstream is None:
        return None
    updates: dict[str, object] = {"mode": [upstream.primary.mode_spec]}
    auth = upstream.primary.auth or (upstream.http_proxy.auth if upstream.http_proxy is not None else None)
    if auth is not None:
        updates["upstream_auth"] = auth
    ctx.options.update(**updates)
    print(f"digital-twin-universe: chaining external traffic through {upstream.primary.mode_spec}", flush=True)
    return upstream


def load(loader: object) -> None:
    # Validate early so malformed proxy settings fail closed before the gateway mints a CA or listens.
    try:
        _load_config()
    except ValueError as error:
        print(f"digital-twin-universe: {error}", file=sys.stderr, flush=True)
        sys.exit(2)


def running() -> None:
    global _UPSTREAM_CONFIGURED
    if _UPSTREAM_CONFIGURED:
        return
    _UPSTREAM_CONFIGURED = True
    try:
        _apply_upstream_options()
    except ValueError as error:
        print(f"digital-twin-universe: {error}", file=sys.stderr, flush=True)
        sys.exit(2)


def http_connect(flow: http.HTTPFlow) -> None:
    if UPSTREAM is None:
        return
    if _bypass_upstream(flow.request.host, flow.request.port):
        flow.request.headers.pop("Proxy-Authorization", None)


def next_layer(data: layer.NextLayer) -> None:
    if UPSTREAM is None:
        return
    server = data.context.server
    address = server.address
    if not address or not _bypass_upstream(address[0], address[1]):
        return
    # Detach the upstream CONNECT tunnel layer before the child layer opens a socket so bypassed internal and
    # NO_PROXY hosts connect directly even when `--ignore-hosts` passes TLS through TCPLayer without `request()`.
    for proxy_layer in reversed(data.context.layers):
        if isinstance(proxy_layer, _upstream_proxy.HttpUpstreamProxy) and proxy_layer.conn is server:
            proxy_layer.conn = connection.Server(address=None)
            server.via = None
            break


def _route_upstream(flow: http.HTTPFlow) -> None:
    if UPSTREAM is None:
        return
    desired_via = (
        None if _bypass_upstream(flow.request.host, flow.request.port) else UPSTREAM.for_scheme(flow.request.scheme).via
    )
    if flow.server_conn.via != desired_via:
        if getattr(flow.server_conn, "connected", False):
            flow.server_conn = connection.Server(address=flow.server_conn.address)
        flow.server_conn.via = desired_via
    if desired_via is None or flow.request.scheme.lower() != "http":
        if not (flow.request.is_http2 or flow.request.is_http3):
            flow.request.authority = ""
        flow.request.headers.pop("Proxy-Authorization", None)


def _remainder(path: str, prefix: str) -> str | None:
    """What follows `prefix` in `path` when it ends at a boundary, else None.

    A repository is a unit: `/org/repo` matches `/org/repo`, `/org/repo/...`, and `/org/repo.git/...`, and never
    `/org/repo-extra`, however close the name. Case is ignored, as GitHub and a git server both do.
    """
    lowered, wanted = path.lower(), prefix.lower().rstrip("/")
    if not lowered.startswith(wanted):
        return None
    rest = path[len(wanted) :]
    if rest == "" or rest.startswith("/"):
        return rest
    if lowered[len(wanted) :].startswith(GIT_SUFFIX):
        after = rest[len(GIT_SUFFIX) :]
        if after == "" or after.startswith("/"):
            return after
    return None


def request(flow: http.HTTPFlow) -> None:
    host = flow.request.pretty_host.lower()
    path, _, query = flow.request.path.partition("?")
    for rule in RULES:
        if host != rule["host"]:
            continue
        rest = _remainder(path, rule["path"])
        if rest is None:
            continue
        target = urlparse(rule["target"])
        flow.request.scheme = target.scheme
        flow.request.host = target.hostname or host
        flow.request.port = target.port or DEFAULT_PORTS[target.scheme]
        flow.request.path = target.path.rstrip("/") + rest + (f"?{query}" if query else "")
        _route_upstream(flow)
        print(f"digital-twin-universe: {host}{path} -> {flow.request.url}", flush=True)
        return
    if ALLOW and host not in ALLOW:
        print(f"digital-twin-universe: refused {host}{path}: not in x-dtu.allow", flush=True)
        flow.response = http.Response.make(
            403,
            f"digital-twin-universe refused this request: {host} is not in x-dtu.allow.\n".encode(),
            {"Content-Type": "text/plain"},
        )
        return
    _route_upstream(flow)
