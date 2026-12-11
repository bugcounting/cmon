# C'Mon: A system monitor 🖥️👀

A small, reusable monitoring app. A **monitor** is a state machine — persisted state plus
update rules — with **triggers** that react to state, send notifications, and record that
they fired. Register many monitors in a database and let one systemd timer poll them all,
instead of hand-writing a service and timer for each.

## How it works ⚙️

- A monitor is a Python **spec** file implementing the `Monitor` contract: an `observe()`
  probe reads the world, `step(ctx)` folds the observation into state and fires triggers,
  and `test_cases()` declares self-tests that exercise `step`.
- Monitors live in a per-scope **SQLite database**, each with its own poll interval.
- One **dispatcher** — a single systemd timer per scope — runs `cmon tick` every minute,
  which runs whichever monitors are due. Adding a monitor is a database row, not a new
  unit.

## Scopes: one binary, two data roots 🗂️

`cmon` serves two scopes, selected with `--system` or `--user` (default: `system` when
run as root, else `user`). They share the binary but keep separate data:

| Scope  | Database              | Config & specs             |
|--------|-----------------------|----------------------------|
| system | `/var/lib/cmon`       | `/etc/cmon`                |
| user   | `$XDG_STATE_HOME/cmon`| `$XDG_CONFIG_HOME/cmon`    |

Several users on one host each get an isolated `cmon` by running as themselves. To
administer another user's monitors, run as them: `sudo -u alice cmon --user state`.

**Which scope do you need?** Prefer `user`: it installs entirely in your home, runs under a
`systemctl --user` timer, and needs no root, so you can skip the `sudo` install below.
Choose `system` only when a monitor's probe itself needs root privileges: reading other
users' processes, root-owned files, or host-wide state. The system dispatcher runs as root
under a hardened sandbox (`ProtectHome=tmpfs`) that cannot see any user's home, so it cannot
run a `cmon` binary installed there: that is why the system-wide install puts the binary in a
root-owned location.

**A system monitor that reads a user's home.** When a probe needs files under `/home`, `/root`,
or `/run/user`, such as a tool installed in a user's home, grant that monitor read-only access
when you register it, instead of relaxing the sandbox for every monitor:

```bash
sudo cmon add --name fauxprez --read-path /home/me fauxprez/
systemctl cat cmon.service    # shows the grant as a drop-in, cmon.service.d/monitor-fauxprez.conf
```

The grant binds the path read-only into the dispatcher (`BindReadOnlyPaths=`) and takes effect
at the next tick. `cmon remove` revokes it. Every monitor shares the dispatcher's sandbox, so
the other monitors can read a granted path too: grant the narrowest directory that works.

## Install from scratch 📦

On a fresh server with no development tools, `cmon` needs only [uv](https://docs.astral.sh/uv/),
which manages its own Python — nothing else has to be installed system-wide.

```bash
# 1. Install uv (single static binary, no root needed).
curl -LsSf https://astral.sh/uv/install.sh | sh
source "$HOME/.local/bin/env"        # put uv on PATH for this shell

# 2. Get the code.
git clone <repository-url> cmon && cd cmon

# 3a. Install for the current user (binary lands in ~/.local/bin).
uv tool install .
uv tool update-shell                 # ensure ~/.local/bin is on PATH, then restart the shell

# 3b. OR install once, system-wide, so root and every user share one binary.
sudo env "PATH=$HOME/.local/bin:$PATH" \
     UV_TOOL_BIN_DIR=/usr/local/bin UV_TOOL_DIR=/opt/cmon \
     uv tool install .

# 4. Verify.
cmon --help
```

`uv` downloads a suitable Python automatically, so `python`, `pip`, and a compiler are not
required. To upgrade later, re-run the same `uv tool install .` with `--reinstall`. When an
upgrade changes an on-disk format, `cmon` warns you on the next run: see
[UPGRADING.md](UPGRADING.md) for what the warning means and how to clear it.

Installing only places the binary: it does not create any data root. Run `cmon setup`
next to provision the scope's directories and write the config skeleton. For the system
scope that means `/etc/cmon` (config and specs) and `/var/lib/cmon` (database); until you
run setup, `/etc/cmon` does not exist. The Quick start below shows the exact commands.

### Install directly from GitHub 📥

`cmon` is a public repository, so `uv` installs it straight from GitHub over HTTPS: no
manual clone, no SSH key, and no credentials.

```bash
# Current user (binary in ~/.local/bin).
uv tool install git+https://github.com/bugcounting/cmon.git

# OR system-wide, shared by root and every user.
sudo env "PATH=$HOME/.local/bin:$PATH" \
     UV_TOOL_BIN_DIR=/usr/local/bin UV_TOOL_DIR=/opt/cmon \
     uv tool install git+https://github.com/bugcounting/cmon.git
```

Pin a tag or branch by appending `@<ref>`, e.g. `...cmon.git@v0.1.0`. Upgrade later
by re-running the command with `--reinstall`.

Built-in monitors like `heartbeat` ship inside the package, so `cmon add --builtin
heartbeat` works even from this install, where no `monitors/` tree is on disk.

## Quick start (user scope) 🚀

```bash
cmon --user setup --no-service      # create the database, dirs, and config skeleton
$EDITOR ~/.config/cmon/config.toml  # set the notify command (and its env file)
cmon --user add --builtin heartbeat --config at="mon 13:00"  # bundled: check everything works
cmon --user observe heartbeat       # dry run: what the probe sees, no changes
cmon --user test heartbeat          # run its step() self-tests (add --send to deliver)
cmon --user setup                   # write and enable the dispatcher timer
systemctl --user list-timers        # confirm cmon.timer is armed
```

The first monitor to register is the [heartbeat](#heartbeat-your-first-monitor-):
it is bundled with `cmon`, so `--builtin heartbeat` works on any install, and its first
send confirms the whole path end to end before you rely on it for real alerts.

The first `setup --no-service` provisions the data root only, so you can set the notify
config and register monitors before anything polls. The final `setup` (no flag) then
writes and enables the timer, starting the dispatcher. Running `setup` twice is safe: it
never overwrites an existing config or database.

For the system scope, run the same steps as root (root defaults to `--system`, so the flag
is optional). This creates `/etc/cmon` and `/var/lib/cmon`:

```bash
sudo cmon setup --no-service        # create /etc/cmon, /var/lib/cmon, and the config skeleton
sudoedit /etc/cmon/config.toml      # set the notify command (and its env file)
sudo cmon add --builtin heartbeat --config at="mon 13:00"
sudo cmon setup                     # write and enable the dispatcher timer
systemctl list-timers cmon.timer    # confirm it is armed
```

## Heartbeat: your first monitor 🫀

The `heartbeat` monitor sends an unconditional notification on a schedule. Install it
first on every host: silence from a monitor is ambiguous, since no alerts can mean all is
well *or* that polling or notifications have quietly broken. A periodic ping resolves that
ambiguity, so a regular heartbeat is a simple, continuous check that `cmon` and its
notification path still work.

It ships bundled, so `cmon add --builtin heartbeat` works no matter how cmon was installed:

```bash
# Match cmon's own scope. --user shown; drop it (or use sudo) for a system install.
cmon --user add --builtin heartbeat --config at="mon 13:00"
```

- `at` is the schedule: a local time of day with an optional weekday list, for example
  `"mon 13:00"` (weekly), `"13:00"` (daily), or `"mon,thu 13:00"` (twice a week).
  Default: `"mon 13:00"`.
- `priority` (optional) sets the `ntfy` priority, so a routine ping can be routed quietly.

The monitor sends once immediately on registration, confirming the path at install time,
then once per scheduled slot. A failed send stays owed and is retried on the next poll,
and the message reports any delay. cmon checks whether a heartbeat is due every hour
(independently of the schedule), so a due one goes out within about an hour of its slot.

## Commands 🛠️

| Command | Purpose |
|---|---|
| `setup [--no-enable] [--no-service] [--upgrade]` | provision the data root, then write and enable the dispatcher timer (`--no-service`: data root only; `--no-enable`: write units without enabling; `--upgrade`: restamp an existing data root to this cmon's format, see [UPGRADING.md](UPGRADING.md)) |
| `teardown [--force] [--purge]` | reverse `setup`: remove the timer and data root (`--force`: proceed even with monitors registered; `--purge`: also delete the generated `config.toml`). Never deletes a user-authored file left in a scope dir |
| `add (<spec.py> \| --builtin <name>) [--interval 5m] [--name N] [--config k=v ...]` | register a monitor from a spec file/package path, or a bundled builtin like `heartbeat` |
| `remove`/`disable <name>` | unregister or pause a registered monitor |
| `enable <name> [--reset]` | re-enable a monitor; `--reset` also clears its state and history and reschedules it to run now |
| `list` | list monitors with cadence, next due, and last status |
| `state [<name>]` | show stored state for one or all monitors |
| `observe <name>` | run observe() and print what it sees, changing nothing |
| `poll <name>` | force one poll now (advances state, sends notifications) |
| `tick` | run all due monitors: the dispatcher entry point the timer calls, not usually run by hand |
| `test <name> [--send]` | run the monitor's step() self-tests (`--send`: also deliver the produced notifications through the real backend) |

The systemd timer that `setup` installs runs `tick` every minute, so you rarely invoke it
directly: it is the service's job to poll whatever is due. To force a single monitor by hand,
reach for `poll <name>` instead.

This one-minute tick is the dispatcher's fixed polling granularity, not a per-monitor
cadence. It bounds how late an alert can be (up to about one tick) and sets the finest
interval a monitor can actually reach: a monitor's own `--interval` is the real cadence, and
the tick only samples it, so an interval below a minute still runs at most once per tick. The
value is deliberately not configurable: a coarser tick would buy nothing, since per-monitor
thresholds already gate execution, and sub-minute polling falls outside this dispatcher's
design.

## Checking the dispatcher logs 📜

Each tick prints a one-line summary and logs every notification it sends, so the
dispatcher's output is worth watching when an alert misfires. `systemd` captures it in the
journal:

```bash
# System scope: past runs, then follow live.
journalctl -u cmon.service
journalctl -u cmon.service -f

# User scope.
journalctl --user -u cmon.service -f
```

Add `--since "1 hour ago"` to narrow the window, or swap `cmon.service` for `cmon.timer`
to inspect the timer's own scheduling.

## Notifications 🔔

cmon delivers every notification by handing a JSON payload to an external command on its
stdin, so one notifier setup serves cmon and everything else on the host. Point
`notify.command` in `config.toml` at the whole invocation line, including the flag that
makes the command read stdin: an [ntfy](https://ntfy.sh) `ntfy.sh` uses `-M`, as in
`command = "/home/me/scripts/ntfy.sh -M"`. cmon shlex-splits it, runs it, and reports
delivery from its exit code (a non-zero exit is retried next poll).

`setup` writes a self-documenting `config.toml` skeleton with the `[notify]` table:
`command`, an optional `env_file`, and an optional `identity`. Each field carries an inline
comment, so edit that file rather than following a schema copied here. The command's
server, channel, and access token come from `env_file`: a `KEY=value` file cmon overlays on
the command's environment. It is optional (a public ntfy topic needs no token); keep it
`0600` so the token stays private. The payload carries `message` always, plus `title`,
`priority`, `tags`, and `identity` when set.

**System scope: keep the command and `env_file` out of `/home`.** The system dispatcher
runs under the hardened sandbox described above, so it cannot see any user's home: a
`notify.command` or `env_file` under `/home` is invisible to it and every tick fails.
`--read-path` grants belong to monitors, not to the notifier. Put them in a system location instead:

```bash
sudo install -m 0755 -o root -g root "$HOME/notify.command" /usr/local/bin/
sudo install -m 0600 -o root -g root "$HOME/env_file" /etc/cmon/
```

## Writing a monitor ✍️

See [MONITORS.md](MONITORS.md) for the guide. A spec is a Python file that subclasses
`Monitor` (implementing at least `observe` and `step`) and exposes either a `MONITOR`
instance or a `build(config)` factory. Start from `monitors/disk.py`, the simple
root-free example; `monitors/load/` is an advanced, multi-file one.

If you write monitors with a coding agent, deploy the [`cmon-monitor`](boff/) bundle: it
carries the contract, the house conventions, and templates for the probe, the spec, the
tests, and the runbook. It installs with [Bun Off](https://github.com/atom-sw/bun-off), which
covers Claude Code, OpenCode, and the Antigravity CLI:

```bash
uvx --from 'bun-off>=0.3.1' boff deploy https://github.com/bugcounting/cmon/boff --platform claude
```

See [boff/README.md](boff/README.md).

## Development ✅

The project uses `uv`. Run the checks with:

```bash
uv run pytest        # tests
uv run ruff check    # lint
uv run pyright       # type check
```
