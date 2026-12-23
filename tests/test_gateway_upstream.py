"""Gateway upstream proxy chaining, internal-service bypass, and fail-closed URL validation."""

from collections.abc import Mapping
import importlib.util
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from typing import Any, Self

import pytest
import yaml

from digital_twin_universe.capabilities.universe import overlay
from digital_twin_universe.capabilities.universe.profile import Profile, Repository, Rewrite, XDtu
from digital_twin_universe.capabilities.universe.state import UniverseRecord

GATEWAY_TEMPLATE = overlay.TEMPLATES / "gateway.py"


class _FakeOptions:
    def __init__(self) -> None:
        self.mode: list[str] = ["regular"]
        self.upstream_auth: str | None = None
        self.updates: list[dict[str, object]] = []

    def update(self, **kwargs: object) -> None:
        self.updates.append(dict(kwargs))
        for key, value in kwargs.items():
            setattr(self, key, value)


class _FakeServer:
    def __init__(self, address: tuple[str, int] | None, via: tuple[str, tuple[str, int]] | None = None) -> None:
        self.address = address
        self.via = via
        self.connected = False


class _FakeHttpUpstreamProxy:
    def __init__(self, conn: _FakeServer) -> None:
        self.conn = conn


class _FakeNextLayer:
    def __init__(self, server: _FakeServer, layers: list[object]) -> None:
        self.context = SimpleNamespace(server=server, layers=layers)
        self.layer: object | None = None


class _FakeResponse:
    def __init__(self, status_code: int, content: bytes, headers: dict[str, str]) -> None:
        self.status_code = status_code
        self.content = content
        self.headers = headers

    @classmethod
    def make(cls, status_code: int, content: bytes, headers: dict[str, str]) -> Self:
        return cls(status_code, content, headers)


class _FakeRequest:
    def __init__(
        self,
        scheme: str,
        host: str,
        port: int,
        path: str,
        headers: dict[str, str] | None = None,
        authority: str = "",
        is_http2: bool = False,
        is_http3: bool = False,
    ) -> None:
        self.scheme = scheme
        self.host = host
        self.port = port
        self.path = path
        self.headers = dict(headers or {})
        self.authority = authority
        self.is_http2 = is_http2
        self.is_http3 = is_http3

    @property
    def pretty_host(self) -> str:
        return self.host

    @property
    def url(self) -> str:
        return f"{self.scheme}://{self.host}:{self.port}{self.path}"


class _FakeFlow:
    def __init__(
        self,
        request: _FakeRequest,
        server_conn: _FakeServer | None = None,
    ) -> None:
        self.request = request
        self.server_conn = server_conn or _FakeServer((request.host, request.port))
        self.response: _FakeResponse | None = None


class _MitmproxyModule(ModuleType):
    connection: Any
    ctx: Any
    http: Any
    proxy: Any


class _LayerModule(ModuleType):
    NextLayer: Any


class _UpstreamProxyModule(ModuleType):
    HttpUpstreamProxy: Any


class _HttpLayersModule(ModuleType):
    _upstream_proxy: Any


class _LayersModule(ModuleType):
    http: Any


class _ProxyModule(ModuleType):
    layer: Any
    layers: Any


def _load_gateway(
    monkeypatch: pytest.MonkeyPatch,
    env: Mapping[str, str] | None = None,
) -> tuple[ModuleType, _FakeOptions]:
    for key in (
        "DTU_RULES",
        "DTU_ALLOW",
        "DTU_INTERNAL_HOSTS",
        "HTTP_PROXY",
        "http_proxy",
        "HTTPS_PROXY",
        "https_proxy",
        "NO_PROXY",
        "no_proxy",
    ):
        monkeypatch.delenv(key, raising=False)
    for key, value in (env or {}).items():
        monkeypatch.setenv(key, value)

    options = _FakeOptions()
    mitmproxy_mod = _MitmproxyModule("mitmproxy")
    mitmproxy_mod.connection = SimpleNamespace(Server=_FakeServer)
    mitmproxy_mod.ctx = SimpleNamespace(options=options)
    mitmproxy_mod.http = SimpleNamespace(HTTPFlow=_FakeFlow, Response=_FakeResponse)

    layer_mod = _LayerModule("mitmproxy.proxy.layer")
    layer_mod.NextLayer = _FakeNextLayer
    upstream_proxy_mod = _UpstreamProxyModule("mitmproxy.proxy.layers.http._upstream_proxy")
    upstream_proxy_mod.HttpUpstreamProxy = _FakeHttpUpstreamProxy
    http_layers_mod = _HttpLayersModule("mitmproxy.proxy.layers.http")
    http_layers_mod._upstream_proxy = upstream_proxy_mod
    layers_mod = _LayersModule("mitmproxy.proxy.layers")
    layers_mod.http = http_layers_mod
    proxy_mod = _ProxyModule("mitmproxy.proxy")
    proxy_mod.layer = layer_mod
    proxy_mod.layers = layers_mod
    mitmproxy_mod.proxy = proxy_mod

    for name, mod in (
        ("mitmproxy", mitmproxy_mod),
        ("mitmproxy.proxy", proxy_mod),
        ("mitmproxy.proxy.layer", layer_mod),
        ("mitmproxy.proxy.layers", layers_mod),
        ("mitmproxy.proxy.layers.http", http_layers_mod),
        ("mitmproxy.proxy.layers.http._upstream_proxy", upstream_proxy_mod),
    ):
        monkeypatch.setitem(sys.modules, name, mod)

    spec = importlib.util.spec_from_file_location("dtu_gateway_under_test", GATEWAY_TEMPLATE)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, options


def _record(state_root: Path) -> UniverseRecord:
    return UniverseRecord(
        id="dtu-upstream-test",
        name="upstream-test",
        description=None,
        profile_path=state_root / "compose.yaml",
        twin_machine="box",
        created_at="2026-12-23T00:00:00Z",
    )


def _profile(directory: Path, x_dtu: XDtu, services: dict[str, Any] | None = None) -> Profile:
    defined = services or {"box": {"build": {"context": str(directory)}}, "mock.local": {"image": "alpine:3.20"}}
    return Profile(
        directory / "compose.yaml",
        "upstream-test",
        None,
        "box",
        list(defined),
        x_dtu,
        {"services": defined},
    )


def _clear_host_proxy_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(key, raising=False)
    docker_config = tmp_path / "docker-config"
    docker_config.mkdir(exist_ok=True)
    monkeypatch.setenv("DOCKER_CONFIG", str(docker_config))
    return docker_config


@pytest.mark.parametrize("ambient_env", [False, True])
def test_overlay_on_non_proxied_host_emits_only_uppercase_proxy_vars(
    tmp_path: Path, state_root: Path, monkeypatch: pytest.MonkeyPatch, ambient_env: bool
) -> None:
    _clear_host_proxy_config(tmp_path, monkeypatch)
    if ambient_env:
        monkeypatch.setenv("HTTP_PROXY", "http://172.30.0.1:1080")
        monkeypatch.setenv("HTTPS_PROXY", "http://172.30.0.1:1080")
    monkeypatch.setattr(overlay.repository_snapshot, "export", lambda source, destination: None)
    repo = tmp_path / "demo"
    repo.mkdir()
    x_dtu = XDtu(
        repositories=[Repository(path=repo, url="https://github.com/org/demo")],
        rewrites=[Rewrite(match="api.example.com", target="http://mock.local:8080")],
    )
    rendered = overlay.render(_record(state_root), _profile(tmp_path, x_dtu))
    assert rendered.path is not None
    services = yaml.safe_load(rendered.path.read_text(encoding="utf-8"))["services"]
    gateway = services[overlay.GATEWAY_SERVICE]

    assert json.loads(gateway["environment"]["DTU_INTERNAL_HOSTS"]) == ["box", "gateway", "git", "mock.local"]
    assert gateway["command"][0] == "mitmdump"
    assert "--mode" not in gateway["command"]
    assert "HTTP_PROXY" not in gateway["environment"]
    assert "HTTPS_PROXY" not in gateway["environment"]

    box_env = services["box"]["environment"]
    assert box_env["HTTP_PROXY"] == "http://gateway:3128"
    assert box_env["HTTPS_PROXY"] == "http://gateway:3128"
    assert box_env["NO_PROXY"] == overlay.NO_PROXY
    assert "http_proxy" not in box_env
    assert "https_proxy" not in box_env
    assert "no_proxy" not in box_env

    build_args = services["box"]["build"]["args"]
    assert build_args["HTTP_PROXY"] == build_args["HTTPS_PROXY"]
    assert build_args["NO_PROXY"] == "localhost,127.0.0.1,::1"
    assert "http_proxy" not in build_args
    assert "https_proxy" not in build_args
    assert "no_proxy" not in build_args


def test_overlay_on_proxied_host_emits_both_proxy_cases(
    tmp_path: Path, state_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker_config = _clear_host_proxy_config(tmp_path, monkeypatch)
    (docker_config / "config.json").write_text(
        json.dumps({"proxies": {"default": {"httpProxy": "http://172.30.0.1:1080"}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(overlay.repository_snapshot, "export", lambda source, destination: None)
    repo = tmp_path / "demo"
    repo.mkdir()
    x_dtu = XDtu(repositories=[Repository(path=repo, url="https://github.com/org/demo")])
    rendered = overlay.render(_record(state_root), _profile(tmp_path, x_dtu))
    assert rendered.path is not None
    services = yaml.safe_load(rendered.path.read_text(encoding="utf-8"))["services"]

    box_env = services["box"]["environment"]
    assert box_env["HTTP_PROXY"] == box_env["http_proxy"] == "http://gateway:3128"
    assert box_env["HTTPS_PROXY"] == box_env["https_proxy"] == "http://gateway:3128"
    assert box_env["NO_PROXY"] == box_env["no_proxy"] == overlay.NO_PROXY

    build_args = services["box"]["build"]["args"]
    assert build_args["HTTP_PROXY"] == build_args["http_proxy"]
    assert build_args["HTTPS_PROXY"] == build_args["https_proxy"]
    assert build_args["NO_PROXY"] == build_args["no_proxy"] == "localhost,127.0.0.1,::1"


def test_regular_mode_unchanged_when_no_upstream_proxy_env_present(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway, options = _load_gateway(
        monkeypatch,
        {
            "DTU_RULES": json.dumps(
                [{"host": "github.com", "path": "/org/repo", "target": "http://git:3000/dtu/repo"}]
            ),
            "HTTP_PROXY": "",
            "HTTPS_PROXY": "",
        },
    )

    gateway.load(None)
    gateway.running()

    assert gateway.UPSTREAM is None
    assert options.mode == ["regular"]
    assert options.updates == []

    flow = _FakeFlow(_FakeRequest("https", "github.com", 443, "/org/repo/info/refs"))
    gateway.request(flow)
    assert flow.request.scheme == "http"
    assert flow.request.host == "git"
    assert flow.request.port == 3000
    assert flow.request.path == "/dtu/repo/info/refs"
    assert flow.server_conn.via is None


@pytest.mark.parametrize(
    ("env", "expected_mode", "expected_via", "expected_auth"),
    [
        (
            {"HTTPS_PROXY": "http://172.30.0.1:1080", "HTTP_PROXY": "http://172.30.0.1:1080"},
            "upstream:http://172.30.0.1:1080",
            ("http", ("172.30.0.1", 1080)),
            None,
        ),
        (
            {"http_proxy": "http://proxy.example.com"},
            "upstream:http://proxy.example.com:80",
            ("http", ("proxy.example.com", 80)),
            None,
        ),
        (
            {"https_proxy": "https://[fd00::1]:8443/"},
            "upstream:https://[fd00::1]:8443",
            ("https", ("fd00::1", 8443)),
            None,
        ),
        (
            {"HTTPS_PROXY": "http://alice:topsecret@172.30.0.1:1080"},
            "upstream:http://172.30.0.1:1080",
            ("http", ("172.30.0.1", 1080)),
            "alice:topsecret",
        ),
    ],
)
def test_upstream_proxy_mode_enabled_from_container_env(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    env: dict[str, str],
    expected_mode: str,
    expected_via: tuple[str, tuple[str, int]],
    expected_auth: str | None,
) -> None:
    gateway, options = _load_gateway(monkeypatch, env)

    gateway.load(None)
    gateway.running()

    assert options.mode == [expected_mode]
    assert options.upstream_auth == expected_auth
    assert gateway.UPSTREAM is not None
    assert gateway.UPSTREAM.primary.via == expected_via

    captured = capsys.readouterr()
    assert expected_mode in captured.out
    assert "topsecret" not in captured.out
    assert "alice" not in captured.out


def test_rewritten_internal_services_and_no_proxy_bypass_upstream_while_external_chains(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway, _ = _load_gateway(
        monkeypatch,
        {
            "HTTPS_PROXY": "http://172.30.0.1:1080",
            "HTTP_PROXY": "http://172.30.0.1:1081",
            "NO_PROXY": "localhost,127.0.0.1,.corp.internal,172.30.0.0/16",
            "DTU_INTERNAL_HOSTS": json.dumps(["box", "gateway", "git", "mock.local"]),
            "DTU_RULES": json.dumps(
                [
                    {"host": "github.com", "path": "/org/repo", "target": "http://git:3000/dtu/repo"},
                    {"host": "api.example.com", "path": "/local", "target": "http://mock.local:8080/local"},
                    {"host": "api.example.com", "path": "/ext", "target": "https://mirror.example.com/ext"},
                ]
            ),
        },
    )
    gateway.load(None)
    gateway.running()

    # Rewritten internal git:3000 flow bypasses upstream and strips Proxy-Authorization.
    git_server = _FakeServer(("github.com", 443), via=("http", ("172.30.0.1", 1080)))
    git_flow = _FakeFlow(
        _FakeRequest("https", "github.com", 443, "/org/repo/info/refs", {"Proxy-Authorization": "Basic secret"}),
        server_conn=git_server,
    )
    gateway.request(git_flow)
    assert git_flow.request.host == "git"
    assert git_flow.request.port == 3000
    assert git_flow.server_conn.via is None
    assert "Proxy-Authorization" not in git_flow.request.headers

    # Keep-alive non-rewritten external HTTPS request after a connected internal flow restores upstream
    # without mutating the already-connected internal Server object.
    connected_git = _FakeServer(("git", 3000), via=None)
    connected_git.connected = True
    ext_https = _FakeFlow(_FakeRequest("https", "github.com", 443, "/other-org/repo"), server_conn=connected_git)
    gateway.request(ext_https)
    assert connected_git.via is None
    assert ext_https.server_conn is not connected_git
    assert ext_https.server_conn.via == ("http", ("172.30.0.1", 1080))

    # Plain HTTP external request uses HTTP_PROXY when distinct from HTTPS_PROXY.
    ext_http = _FakeFlow(_FakeRequest("http", "example.com", 80, "/"))
    gateway.request(ext_http)
    assert ext_http.server_conn.via == ("http", ("172.30.0.1", 1081))

    # Dotted Compose service in DTU_INTERNAL_HOSTS bypasses upstream.
    dotted = _FakeFlow(
        _FakeRequest("https", "api.example.com", 443, "/local/health"),
        server_conn=_FakeServer(("api.example.com", 443), via=("http", ("172.30.0.1", 1080))),
    )
    gateway.request(dotted)
    assert dotted.request.host == "mock.local"
    assert dotted.server_conn.via is None

    # Rewrite to external public FQDN still routes through upstream proxy.
    external_rewrite = _FakeFlow(_FakeRequest("https", "api.example.com", 443, "/ext/data"))
    gateway.request(external_rewrite)
    assert external_rewrite.request.host == "mirror.example.com"
    assert external_rewrite.server_conn.via == ("http", ("172.30.0.1", 1080))

    # NO_PROXY domain suffix and CIDR bypass upstream, while non-matching private/metadata IPs stay chained.
    for bypassed_host in ("svc.corp.internal", "172.30.5.9"):
        flow = _FakeFlow(
            _FakeRequest("http", bypassed_host, 80, "/"),
            server_conn=_FakeServer((bypassed_host, 80), via=("http", ("172.30.0.1", 1081))),
        )
        gateway.request(flow)
        assert flow.server_conn.via is None

    for chained_host in ("192.168.1.50", "169.254.169.254"):
        flow = _FakeFlow(_FakeRequest("http", chained_host, 80, "/"))
        gateway.request(flow)
        assert flow.server_conn.via == ("http", ("172.30.0.1", 1081))


def test_refused_allowlist_request_returns_403_without_routing_upstream(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway, _ = _load_gateway(
        monkeypatch,
        {
            "HTTPS_PROXY": "http://172.30.0.1:1080",
            "DTU_ALLOW": json.dumps(["pypi.org"]),
        },
    )
    gateway.load(None)
    gateway.running()

    flow = _FakeFlow(_FakeRequest("https", "example.com", 443, "/"))
    gateway.request(flow)
    assert flow.response is not None
    assert flow.response.status_code == 403
    assert b"not in x-dtu.allow" in flow.response.content


@pytest.mark.parametrize(
    ("env", "secret"),
    [
        ({"HTTPS_PROXY": "socks5://alice:topsecret@172.30.0.1:1080"}, "topsecret"),
        ({"HTTP_PROXY": "ftp://proxy.example.com:21"}, None),
        ({"HTTPS_PROXY": "172.30.0.1:1080"}, None),
        ({"HTTPS_PROXY": "http://172.30.0.1:1080/path"}, None),
        ({"HTTPS_PROXY": "http://172.30.0.1:1080?x=1"}, None),
        ({"HTTPS_PROXY": "http://172.30.0.1:1080#frag"}, None),
        ({"HTTPS_PROXY": "http://bad host:1080"}, None),
        ({"HTTPS_PROXY": "http://172.30.0.1:1080\n"}, None),
        ({"HTTPS_PROXY": "   "}, None),
        ({"HTTPS_PROXY": "http://172.30.0.1:0"}, None),
        ({"HTTPS_PROXY": "http://172.30.0.1:70000"}, None),
        ({"HTTPS_PROXY": "http://172.30.0.1:notaport"}, None),
        ({"HTTPS_PROXY": "http://999.999.999.999:1080"}, None),
        ({"HTTPS_PROXY": "http://[not-ipv6]:1080"}, None),
        ({"HTTPS_PROXY": "http://alice:topsecret@[not-ipv6]:1080"}, "topsecret"),
        ({"HTTPS_PROXY": "http://:topsecret@172.30.0.1:1080"}, "topsecret"),
        ({"HTTPS_PROXY": "http://a@b:topsecret@172.30.0.1:1080"}, "topsecret"),
        ({"HTTPS_PROXY": "http://user%3Aname:topsecret@172.30.0.1:1080"}, "topsecret"),
        (
            {
                "HTTPS_PROXY": "http://alice:topsecret@172.30.0.1:1080",
                "HTTP_PROXY": "http://172.30.0.1:1080",
            },
            "topsecret",
        ),
    ],
)
def test_invalid_upstream_proxy_fails_closed_without_leaking_credentials(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    env: dict[str, str],
    secret: str | None,
) -> None:
    gateway, options = _load_gateway(monkeypatch, env)

    with pytest.raises(SystemExit) as exited:
        gateway.load(None)

    assert exited.value.code == 2
    assert options.mode == ["regular"]
    assert options.updates == []
    captured = capsys.readouterr()
    assert "invalid upstream proxy" in captured.err
    if secret is not None:
        assert secret not in captured.err
        assert secret not in captured.out


def test_port_qualified_no_proxy_matches_only_declared_port_including_ipv6(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway, _ = _load_gateway(
        monkeypatch,
        {
            "HTTPS_PROXY": "http://172.30.0.1:1080",
            "HTTP_PROXY": "http://172.30.0.1:1081",
            "NO_PROXY": (
                "example.com:8443,.corp.internal:8443,1.2.3.4:8443,[::1]:8443,[fd00::1]:8443,"
                "badport.example:notaport,zero.example:0,high.example:70000,[fd00::2]:bad,[fd00::3]extra"
            ),
        },
    )
    gateway.load(None)
    gateway.running()

    # Exact port-qualified bracketed IPv6 loopback check directly on _matches_no_proxy.
    assert gateway._matches_no_proxy("::1", gateway.NO_PROXY_ENTRIES, port=8443) is True
    assert gateway._matches_no_proxy("::1", gateway.NO_PROXY_ENTRIES, port=443) is False
    assert gateway._matches_no_proxy("::1", gateway.NO_PROXY_ENTRIES, port=80) is False

    # Matching destination port bypasses upstream.
    for host in ("example.com", "svc.corp.internal", "1.2.3.4", "fd00::1"):
        flow = _FakeFlow(
            _FakeRequest("https", host, 8443, "/"),
            server_conn=_FakeServer((host, 8443), via=("http", ("172.30.0.1", 1080))),
        )
        gateway.request(flow)
        assert flow.server_conn.via is None

    # Non-matching destination ports stay chained to upstream.
    for host in ("example.com", "svc.corp.internal", "1.2.3.4", "fd00::1"):
        for port, scheme, expected_via in (
            (443, "https", ("http", ("172.30.0.1", 1080))),
            (80, "http", ("http", ("172.30.0.1", 1081))),
        ):
            flow = _FakeFlow(_FakeRequest(scheme, host, port, "/"))
            gateway.request(flow)
            assert flow.server_conn.via == expected_via

    # Malformed port entries fail closed and never bypass.
    for host in ("badport.example", "zero.example", "high.example", "fd00::2", "fd00::3"):
        flow = _FakeFlow(_FakeRequest("https", host, 443, "/"))
        gateway.request(flow)
        assert flow.server_conn.via == ("http", ("172.30.0.1", 1080))


def test_bypassed_plain_http_clears_authority_and_https_rewrite_strips_proxy_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway, _ = _load_gateway(
        monkeypatch,
        {
            "HTTPS_PROXY": "http://alice:topsecret@172.30.0.1:1080",
            "HTTP_PROXY": "http://alice:topsecret@172.30.0.1:1080",
            "DTU_INTERNAL_HOSTS": json.dumps(["mock.local"]),
            "DTU_RULES": json.dumps(
                [{"host": "api.example.com", "path": "/ext", "target": "https://mirror.example.com/ext"}]
            ),
        },
    )
    gateway.load(None)
    gateway.running()

    # Bypassed plain HTTP/1 clears authority (origin-form) and strips Proxy-Authorization.
    internal_h1 = _FakeFlow(
        _FakeRequest(
            "http",
            "mock.local",
            8080,
            "/hello",
            headers={"Proxy-Authorization": "Basic secret"},
            authority="mock.local:8080",
        ),
        server_conn=_FakeServer(("mock.local", 8080), via=("http", ("172.30.0.1", 1080))),
    )
    gateway.request(internal_h1)
    assert internal_h1.server_conn.via is None
    assert internal_h1.request.authority == ""
    assert "Proxy-Authorization" not in internal_h1.request.headers

    # Bypassed HTTP/2 and HTTP/3 keep :authority intact while still stripping Proxy-Authorization.
    for flag in ("is_http2", "is_http3"):
        h23 = _FakeFlow(
            _FakeRequest(
                "http",
                "mock.local",
                8080,
                "/hello",
                headers={"Proxy-Authorization": "Basic secret"},
                authority="mock.local:8080",
                is_http2=(flag == "is_http2"),
                is_http3=(flag == "is_http3"),
            ),
            server_conn=_FakeServer(("mock.local", 8080), via=("http", ("172.30.0.1", 1080))),
        )
        gateway.request(h23)
        assert h23.server_conn.via is None
        assert h23.request.authority == "mock.local:8080"
        assert "Proxy-Authorization" not in h23.request.headers

    # Plain HTTP/1 rewritten to external HTTPS keeps upstream via, clears authority, and strips Proxy-Authorization
    # so upstream proxy credentials never leak to the origin over TLS.
    rewritten_https = _FakeFlow(
        _FakeRequest(
            "http",
            "api.example.com",
            80,
            "/ext/data",
            headers={"Proxy-Authorization": "Basic secret"},
            authority="api.example.com",
        ),
    )
    gateway.request(rewritten_https)
    assert rewritten_https.request.scheme == "https"
    assert rewritten_https.request.host == "mirror.example.com"
    assert rewritten_https.server_conn.via == ("http", ("172.30.0.1", 1080))
    assert rewritten_https.request.authority == ""
    assert "Proxy-Authorization" not in rewritten_https.request.headers

    # External plain HTTP/1 going directly through upstream proxy retains authority and Proxy-Authorization.
    external_h1 = _FakeFlow(
        _FakeRequest(
            "http",
            "example.com",
            80,
            "/",
            headers={"Proxy-Authorization": "Basic secret"},
            authority="example.com",
        ),
    )
    gateway.request(external_h1)
    assert external_h1.server_conn.via == ("http", ("172.30.0.1", 1080))
    assert external_h1.request.authority == "example.com"
    assert external_h1.request.headers["Proxy-Authorization"] == "Basic secret"


def test_https_connect_bypasses_upstream_for_internal_and_no_proxy_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway, _ = _load_gateway(
        monkeypatch,
        {
            "HTTPS_PROXY": "http://172.30.0.1:1080",
            "NO_PROXY": "internal.example:8443,[fd00::1]:8443",
            "DTU_INTERNAL_HOSTS": json.dumps(["mock.local"]),
        },
    )
    gateway.load(None)
    gateway.running()

    upstream_via = ("http", ("172.30.0.1", 1080))

    # Internal and matching NO_PROXY CONNECT tunnels strip Proxy-Authorization in http_connect (leaving via intact
    # until HttpUpstreamProxy is constructed) and detach the upstream tunnel in next_layer before any socket opens.
    for host, port in (("git", 3000), ("mock.local", 8443), ("internal.example", 8443), ("fd00::1", 8443)):
        server = _FakeServer((host, port), via=upstream_via)
        connect_flow = _FakeFlow(
            _FakeRequest("", host, port, "", headers={"Proxy-Authorization": "Basic secret"}),
            server_conn=server,
        )
        gateway.http_connect(connect_flow)
        assert "Proxy-Authorization" not in connect_flow.request.headers
        assert server.via == upstream_via

        tunnel = _FakeHttpUpstreamProxy(conn=server)
        nl = _FakeNextLayer(server=server, layers=[object(), tunnel, object()])
        gateway.next_layer(nl)
        assert server.via is None
        assert tunnel.conn is not server
        assert tunnel.conn.address is None

    # External and non-matching NO_PROXY ports keep HttpUpstreamProxy attached and route through the upstream proxy.
    for host, port in (("example.com", 443), ("internal.example", 443), ("fd00::1", 443)):
        server = _FakeServer((host, port), via=upstream_via)
        connect_flow = _FakeFlow(
            _FakeRequest("", host, port, "", headers={"Proxy-Authorization": "Basic secret"}),
            server_conn=server,
        )
        gateway.http_connect(connect_flow)
        assert connect_flow.request.headers["Proxy-Authorization"] == "Basic secret"
        assert server.via == upstream_via

        tunnel = _FakeHttpUpstreamProxy(conn=server)
        nl = _FakeNextLayer(server=server, layers=[object(), tunnel, object()])
        gateway.next_layer(nl)
        assert server.via == upstream_via
        assert tunnel.conn is server
