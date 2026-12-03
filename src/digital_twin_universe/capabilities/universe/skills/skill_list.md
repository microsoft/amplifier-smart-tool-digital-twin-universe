`list` reports every universe launched from this machine and not yet destroyed, oldest first,
each measured against Docker now. It changes nothing.

Use it to find an id you lost, to reuse a running universe instead of launching another, and
after any failure to see what is still up. It lists universes launched by anyone on this user
account, including other agents' work; destroy only the ones you launched.

```bash
digital-twin-universe list

# ids of the universes still running
digital-twin-universe list | jq -r '.universes[] | select(.state == "running") | .id'

# universes whose record cannot be read, with what to do
digital-twin-universe list | jq -r '.unreadable[] | "\(.id): \(.reason) \(.remedy)"'
```

```python
from digital_twin_universe.lib import list_universes

listed = list_universes()
[(universe.id, universe.state, universe.urls) for universe in listed.universes]
[(entry.id, entry.reason, entry.remedy) for entry in listed.unreadable]
```

A universe is listed for as long as its record exists under
`~/.digital-twin-universe/universes/<id>/`, which `destroy` removes. One whose containers were
removed some other way is still listed, as `stopped` with no services, until `destroy` clears
the record.

## Arguments

- `--docker-host URI`: the original Docker endpoint. Required for legacy records without a pinned endpoint.
  Library callers pass `config=BackendConfig(docker_host=...)`. This selects the endpoint for this call only;
  the record is not adopted or changed. An explicit endpoint that differs from a pinned record is refused.

## Result

`UniverseList` JSON on stdout, `{"universes": [...], "unreadable": [...]}`, exit 0.

- `universes`: one `Universe` per universe, oldest first, in the shape `launch` prints: `id`,
  `name`, `description`, `profile_path`, `twin_machine`, `state`, `services`, `urls`,
  `state_path`, and `created_at`. `state` is `running`, `starting`, `degraded`, or `stopped`;
  `digital-twin-universe launch --help` describes every field.
- `unreadable`: each universe whose `universe.json` cannot be read, so it cannot be measured or
  reached by `status`, `exec`, or `stop`. Each has `id`, which is also its Docker Compose project
  name, `state_path`, `code` (`state-unreadable` or `state-identity-mismatch`), `reason`, and
  `remedy`, which names `digital-twin-universe destroy --id <id>` to remove its Docker resources
  and state. Its containers may still be running: its Docker resources carry the label
  `com.docker.compose.project=<id>`.

A machine with no universes prints both lists empty without asking Docker.
