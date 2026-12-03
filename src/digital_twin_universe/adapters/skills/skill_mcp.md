`mcp` runs the tool's MCP server over stdio: four tools that list, measure, and destroy the
universes on this machine, and the dashboard as an MCP App view that hosts supporting MCP Apps
render in the chat. It reads and writes MCP messages on stdin and stdout until the client
disconnects.

Use it to give an MCP client, such as VS Code, the universe tools, or to show a person their
universes inside that client. Configure the client to launch the command
`digital-twin-universe` with the single argument `mcp`; the client owns the process. Do not run
it yourself in a terminal: it waits for an MCP client on stdin. For a client that connects by
URL, use the `mcp_url` that `digital-twin-universe dashboard` prints, which serves the same
server over streamable HTTP. Launching, `exec`, and file transfer are not exposed; use the CLI
or library for those.

```bash
# what an MCP client runs; stdin and stdout are the MCP channel
digital-twin-universe mcp

# check it starts: with stdin closed it exits 0 at once, or 1 with the cause
digital-twin-universe mcp < /dev/null
```

The command serves `mcp_server()` from the library on stdio. A library caller gets the same
server and serves it over any MCP transport:

```python
from digital_twin_universe.lib import mcp_server

server = mcp_server()
server.run("stdio")  # or mount server.streamable_http_app() in an ASGI app
```

## Arguments

None. The command takes no options beyond `-h` and `--help`, and `mcp_server()` takes no
arguments. The view it serves as `ui://digital-twin-universe/dashboard` is
`adapters/static/mcp_app.html` in the package, read once when the server is created.

## Result

Nothing but MCP messages on stdout. The MCP SDK logs to stderr, including a line per failed
tool call. The process runs until the client closes stdin.

The server is named `Digital Twin Universe`, at the tool's version, and its instructions tell
the model to call `open_dashboard` only when the user wants to see universes. Its tools return
the same JSON as the CLI command each wraps:

- `open_dashboard(id?)`: every universe, as `list` returns them, rendered as the dashboard view
  in hosts that support MCP Apps. `id` opens the view with that universe selected and must
  name an existing universe. Read-only, and visible to the model only.
- `list_universes()`: every universe launched from this machine, as `list` returns them:
  `universes`, oldest first and measured now, and `unreadable`, each universe whose record
  cannot be read with its `id`, `state_path`, `code`, `reason`, and `remedy`. Both are empty
  when there are none. Read-only.
- `universe_status(id)`: one universe measured now, as `status` returns it: `id`, `name`,
  `description`, `profile_path`, `twin_machine`, `state` (`starting`, `running`,
  `degraded`, or `stopped`), `services`, `urls`, `state_path`, and `created_at`. Read-only.
- `destroy_universe(id)`: takes the universe down as `destroy` does and returns the same
  `Destroyed` JSON: `id`, `removed`, `outcome`, `remaining`, `errors`, `state_removed`, and
  `complete`, true only when cleanup was observed complete. Built images stay. Destructive and
  annotated idempotent: repeating a completed destroy returns its retained receipt.

The one resource is `ui://digital-twin-universe/dashboard`, `text/html;profile=mcp-app`: the
dashboard view, which lists every universe with its state and URLs, and each unreadable one
with its reason and remedy, and offers a destroy button, calling the tools above. It may write to the clipboard. Closing it destroys nothing.
