# Changelog

## Unreleased

## 0.8.6 (2026-12-23)

- Chain the `mitmproxy` gateway to `HTTPS_PROXY`/`HTTP_PROXY` when container proxy variables are set, while bypassing the upstream proxy for internal Compose services and `NO_PROXY` hosts (including port-qualified entries and tunnelled HTTPS `CONNECT` flows), stripping proxy credentials and absolute-form authority on direct/HTTPS origin traffic, and failing closed on malformed upstream proxy URLs.
- Override lowercase proxy variables (`http_proxy`, `https_proxy`, `no_proxy`) in the gateway overlay's service environments and build args when host or Docker client proxy defaults are configured, while leaving non-proxied hosts unchanged.

## 0.8.5 (2026-12-22)

- Disable HTTP proxying (`-Y off`, plus clearing `HTTP_PROXY`/`http_proxy` in shell probes) on all Alpine BusyBox `wget` loopback healthchecks and readiness polls (`web-site`, `web-tester`, and Gitea repository bootstrap/healthcheck), because BusyBox `wget` ignores `NO_PROXY`.

## 0.8.4 (2026-12-18)

- Updated dependencies and agent SDKs.

## 0.8.3 (2026-12-14)

- Supports `gpt-6.3-astra` on the `codex` agent provider and `openai/gpt-6.3-astra` on `amplifier-agent`.
- Updated the Codex SDK to 0.177.4.
- Updated Amplifier Agent to 0.31.3.

## 0.8.2 (2026-12-11)

- Dashboard improvements for error messages and sorting unreadable universes.

## 0.8.1 (2026-12-10)

- Dashboard improvements for small screens and keyboard use.

## 0.8.0 (2026-12-10)

- A universe can trust extra CAs, such as the root of a network that inspects TLS. List PEM files in the new profile field `x-dtu.ca`, or name them on the host in `DIGITAL_TWIN_UNIVERSE_CA`, separated by `:` (`;` on Windows). The gateway, builds through the `dtu-ca` context, and running services trust them along with the public roots. Host trust stores and host CA variables such as `SSL_CERT_FILE` are not read.
- A profile without a gateway gets the CA bundle, and no proxy, when a CA file is named.
- A service that sets a CA variable, `UV_SYSTEM_CERTS`, or `UV_NATIVE_TLS` in its own `environment` keeps its value.
- `validate-profile` reports a missing or malformed CA file as `ca-trust-invalid` and says what is wrong, so `launch` refuses it before starting anything.
- An empty list in `x-dtu`, such as `allow: []`, is accepted with Compose 2, which reports it as null.

## 0.7.2 (2026-12-08)

- Requires `python-liquid` 3.x instead of 2.x.
- Updated Amplifier Agent to 0.31.2.
- Updated dependencies and agent SDKs.

## 0.7.1 (2026-12-07)

- Updated Amplifier Agent to 0.31.1.

## 0.7.0 (2026-12-03)

- Breaking: `list_universes` returns a `UniverseList` with `universes` and `unreadable`, the universes whose record it cannot read. `list` prints it as a JSON object instead of an array, and the MCP tools `list_universes` and `open_dashboard` return the same object.
- Breaking: `adapters.mcp.create_server` takes the functions its tools call, and `adapters.mcp.run_stdio` is removed. Use `lib.mcp_server()`.
- Breaking: the `copilot` extra installs `microsoft-copilot-sdk` 2.x. It replaces `github-copilot-sdk` 1.x, which is deprecated. The two SDKs cannot be in one environment: both install with no error, and one of them stops working.
  - Most installs need no action. `uv tool install` replaces the old SDK. Amplifier Agent with OpenAI or Anthropic models uses neither SDK.
  - A project that needs the old SDK, such as one that installs `amplifier-agent[github-copilot]`, has three options:
    - Use digital-twin-universe as a tool (`uv tool install`), which keeps it in an environment of its own.
    - Install digital-twin-universe without the `copilot` extra, and name the agent provider on each model-backed call, for example `--agent-provider amplifier-agent`.
    - Stay on digital-twin-universe 0.6.13.
- Breaking: `install --yes` refuses a saved plan made through another agent provider with `install-provider-changed`, before any step runs, instead of applying it without a repair round. The remedy gives the commands to apply it with that provider or to plan again.
- `lib.mcp_server()` returns the MCP server, to serve over any MCP transport.
- `destroy` and `stop` results carry `complete` in their JSON. The dashboard reads it instead of deciding on its own.
- `validate-profile` and `launch` fail with `docker-unavailable` and its remedy when Docker is not installed, instead of a traceback.
- `git-missing` tells the caller to install Git.
- `profile-rejected` names the draft directory that `create-profile` leaves.
- `file-pull` with a `--source` that ends in `/.` reports the directory the contents went into.
- `destroy` removes a universe whose record cannot be read, the ones `list` reports as `unreadable`. It needs `--docker-host` when the record cannot give its Docker endpoint, and it never rewrites the record.
- `state-unreadable` and `state-identity-mismatch` name the record and point to `destroy`. A record that is not UTF-8 is `state-unreadable` instead of a traceback.
- `--help` leaves the tool's own install and upgrade commands to the README and the Agent Skill.
- The default model is `gpt-6.2-sol` on `copilot` and `codex`, and `openai/gpt-6.2-sol` on `amplifier-agent`, instead of `gpt-6.1-sol`.
- Updated Amplifier Agent to 0.31.0.
- Updated docs.

## 0.6.13 (2026-11-30)

- Updated dependencies and docs.

## 0.6.12 (2026-11-25)

- Retain a read-only library witness for settled foreground launches at supported local Docker endpoints.
  Ambiguous failures and interrupted launches remain unknown; no automatic rollback or replay is added.

## 0.6.11 (2026-11-19)

- Updated dependencies, agent SDKs, and docs.

## 0.6.10 (2026-11-17)

- The default reasoning effort is `medium` instead of `high`.
- Updated dependencies, agent SDKs, and docs.

## 0.6.9 (2026-11-03)

- Initial tag.
