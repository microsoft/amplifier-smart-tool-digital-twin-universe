`exec` runs a command in the twin, the profile's twin machine, as the twin's own user, the way
a person at that machine's terminal would. With `--command` it runs one command and prints what
it produced. Without `--command` it attaches an interactive shell to this terminal, for a
person.

Use it to install, run, and check the software under test inside a universe that `launch`
printed the id of. An agent wants `--command`: the interactive shell needs a terminal and fails
without one. To move files, use `file-push` and `file-pull` rather than `cat` through `exec`.

```bash
digital-twin-universe exec --id dtu-hello-1a2b --command 'echo dtu-ok'

# exits with the command's own code, so it composes with && and ||
digital-twin-universe exec --id dtu-my-app-1a2b --command 'curl -sf localhost:8000/health' \
  && echo healthy

# as root, somewhere else, with more time
digital-twin-universe exec --id dtu-hello-1a2b \
  --command 'apk add --no-cache curl' \
  --user root \
  --workdir /tmp \
  --timeout-seconds 900

# a person's interactive shell
digital-twin-universe exec --id dtu-hello-1a2b
```

```python
from digital_twin_universe.lib import execute, shell

result = execute("dtu-hello-1a2b", "echo dtu-ok", timeout_seconds=60)
result.exit_code, result.stdout, result.stderr

code = shell("dtu-hello-1a2b")  # needs a terminal on stdin and stdout
```

## How the command runs

`--command` is passed to `sh -lc` in the twin through `docker compose exec`, with no TTY and
stdin empty. `sh` is a login shell, so `PATH` changes an installer made in `~/.profile` apply,
but it is `sh`, not bash: wrap bash syntax as `bash -lc '...'` when the image has bash. Quote
the whole command once for the host shell.

The interactive shell is `bash -l` when the twin has bash and `sh -l` otherwise.

Without `--user` the command runs as the twin's own user: the service's `user:` in the profile,
else the image's `USER`. Without `--workdir` it runs in the service's `working_dir:`, else the
image's `WORKDIR`, else `/`.

## Arguments

- `--docker-host URI`: the original Docker endpoint. Required for legacy records without a pinned endpoint.
  Library callers pass `config=BackendConfig(docker_host=...)`. This selects the endpoint for this call only;
  the record is not adopted or changed. An explicit endpoint that differs from a pinned record is refused.

- `--id ID`: the universe id `launch` printed, such as `dtu-hello-1a2b`. Required. A container
  or image name that starts with an id is refused with `universe-not-found`, and the remedy
  names the id.
- `--command TEXT`: the shell command to run. Omit it for the interactive shell.
- `--user USER`: run as this user, a name or uid in the twin, instead of the twin's own.
- `--workdir PATH`: run in this directory in the twin instead of the twin's own.
- `--timeout-seconds N`: how long `--command` may run before the tool gives up on it. Defaults
  to 300. Ignored for the interactive shell. Less than 1 is refused with `execution-limit-invalid`
  before the command starts. On timeout the command is abandoned, not killed: whatever it
  started keeps running in the twin. For anything long,
  start it in the background (`nohup ... &`) and poll it with further `exec` calls.
- `max_output_bytes`, library only: how many bytes of stdout, and of stderr, the result keeps.
  Defaults to 1048576. 1 to 16777216, else `execution-limit-invalid`. The CLI has no flag for it
  and keeps 1048576.
- Library: `execute(id, command, user=None, workdir=None, timeout_seconds=300,
  max_output_bytes=1048576, config=None)` and `shell(id, user=None, workdir=None, config=None)`,
  which returns the shell's exit code.

## Result

With `--command`, `ExecResult` JSON on stdout, whatever the exit code, and nothing streams
while the command runs:

- `exit_code`: the command's exit code.
- `stdout`: what the command wrote to stdout, up to `max_output_bytes`.
- `stderr`: what the command wrote to stderr, up to `max_output_bytes`.
- `stdout_truncated` and `stderr_truncated`: true when that stream passed `max_output_bytes` and
  the rest was dropped. The output is then incomplete: redirect the stream to a file in the twin
  (`cmd > /tmp/out.log 2>&1`) and `file-pull` it, or, for a command safe to repeat, run it again
  from the library with a higher `max_output_bytes`.

The CLI exits with `exit_code`. A non-zero code is a result, not a failure: `execute` returns
it and raises nothing. When Docker cannot start the command, its own message is the result too:
an unknown `--user` gives `exit_code` 1 with the reason in `stderr`, an absent `--workdir`
gives 127 with the reason in `stdout`.

Without `--command`, nothing is printed; the shell is attached to this terminal and the CLI
exits with the shell's exit code.
