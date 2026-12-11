# Writing a cmon monitor

A monitor is a Python file (or a small package) that tells `cmon` how to watch one thing
and when to notify about it. This guide shows how to write one. Copy `monitors/disk.py` to
start from a working example; read `monitors/load/` for an advanced one that splits its
probe into a separate module.

## What a monitor is

A monitor is a small **state machine with notification triggers**:

- It **observes** the world in each poll and gets back one value.
- It **folds** that value into persisted **state** and decides whether to **notify**.

`cmon` handles the rest: scheduling the poll, storing the state, delivering the
notification, and recording the run. Your file supplies two things: a `Monitor` object,
and how to construct it.

## The contract at a glance

A monitor subclasses `cmon.spec.Monitor`. Only `observe` and `step` are required.

| Member | Required | Purpose |
|---|---|---|
| `observe()` | yes | Read the world, return one observation. Must not change state. |
| `step(ctx)` | yes | Fold `ctx.obs` into `ctx.state` and call `ctx.notify` when warranted. |
| `State` | no | The dataclass of what to remember between polls. Defaults to empty. |
| `test_cases()` | no | Self-tests `cmon test` runs against `step`. Defaults to none. |
| `render_observe(obs, state)` | no | The dry-run report `cmon observe` prints. Has a default. |
| `interval` | no | Default poll cadence, e.g. `"5m"`. Overridable at `add` time. |

`step` receives a `Context` with everything it needs for one poll:

| Field | What it is |
|---|---|
| `ctx.now` | The current time, as a Unix timestamp (float). |
| `ctx.obs` | Whatever `observe()` returned this poll. |
| `ctx.state` | The mutable state instance. `cmon` persists it after `step` returns. |
| `ctx.notify(n)` | Deliver a `Notification`. Returns `True` on a successful send. |
| `ctx.log(msg)` | Write a line to the monitor's log. |
| `ctx.config` | The registered `--config` values, as a mapping. |
| `ctx.testing` | `True` while `cmon test` runs `step` in isolation. Guard non-notify side effects behind `if not ctx.testing`. |

## A minimal monitor

The smallest useful spec implements only `observe` and `step`, and exports a
module-level `MONITOR`:

```python
from cmon.notify import Notification
from cmon.spec import Context, Monitor


class HeartbeatMonitor(Monitor):
    """Notify on every poll: the simplest possible monitor."""

    def observe(self) -> float:
        return 1.0  # nothing to probe; a real monitor reads the world here

    def step(self, ctx: Context) -> None:
        ctx.notify(Notification(title="Still alive", message="cmon polled me"))


MONITOR = HeartbeatMonitor()
```

This monitor keeps no state and defines no sample notifications, so it omits both. Most
real monitors need both, as the next section shows.

## A realistic monitor

`monitors/disk.py` is the reference. It alerts once when a filesystem crosses a usage
threshold and once when it recovers. Read it alongside these notes.

### `observe`: read one number, change nothing

```python
def observe(self) -> float:
    usage = shutil.disk_usage(self.path)
    return usage.used / usage.total * 100
```

Keep `observe` side-effect free. `cmon observe` runs it on its own for a dry run, so a
probe that mutated state or sent a notification would do so every time you inspected the
monitor. Put all side effects in `step`.

### `State`: a flat dataclass

```python
@dataclass
class DiskState:
    alerted: bool = False
```

`alerted` defines only two states: it flips `true` when the alert goes
out and `false` on recovery, so each event fires once per crossing
rather than on every poll while usage stays over the line. Give every
field a default: `cmon` needs to build the state from nothing on the
first run.

**Keep every field JSON-serializable.** `cmon` stores the state as a JSON blob after each
poll, so use primitives and Enums only. Do not store a `Unit`, a `Connection`, or any
other object: keep an identifier such as an inode instead. A non-serializable field fails
the save, and a nested object comes back as a plain dict rather than its class.

### `step`: decide and notify

```python
def step(self, ctx: Context) -> None:
    st: DiskState = ctx.state
    percent: float = ctx.obs

    if percent >= self.threshold:
        if not st.alerted and ctx.notify(self._compose(Event.FULL, percent)):
            st.alerted = True
    elif st.alerted and ctx.notify(self._compose(Event.RECOVERED, percent)):
        st.alerted = False
```

Note the rule: **advance bookkeeping only when `ctx.notify` returns `True`.** A send can
fail (the network is down, exactly when an outage alert matters most). Flipping `alerted`
only on a delivered send means a failed notification is retried next poll instead of
being silently lost.

### `test_cases`: self-tests for `step`

```python
def test_cases(self) -> list[Case]:
    over = self.threshold + 3
    return [
        Case(obs=over, pre=DiskState(alerted=False), expect=["Disk almost full"]),
        Case(obs=over, pre=DiskState(alerted=True), expect=[]),  # no repeat
    ]
```

Each `Case` runs `step` from a chosen prior state (`pre`) on a chosen observation (`obs`)
and asserts which notifications fire, by title: `expect` is the ordered list of titles,
and an empty list asserts that nothing fires. `now` sets `ctx.now`; express elapsed time by
setting state timestamps relative to it (e.g. `down_since = now - 600`).

Because a case feeds the observation directly and captures notifications in memory, it
exercises the real state machine without touching stored state, the database, or the world:
`observe()` is never called. `cmon test <name>` runs every case and reports `ok`/`FAIL`,
exiting non-zero on any mismatch. `cmon test <name> --send` also delivers the notifications
the cases produced through the real backend, so you can confirm routing and formatting.

### `render_observe`: a readable dry run

Override `render_observe(obs, state)` to make `cmon observe` legible. The default prints the
raw observation and state; a good override labels what the reader is looking at:

```
path:      /
used:      33.2% (over 90% threshold)
state:     DiskState(alerted=False)
```

## Configuration

`cmon` builds your monitor one of two ways. It prefers a `build(config)` factory; failing
that it uses a module-level `MONITOR` variable.

Use `build` when the monitor takes a configuration:

```python
def build(config: Mapping[str, Any]) -> DiskMonitor:
    return DiskMonitor(
        path=str(config.get("path", DEFAULT_PATH)),
        threshold=float(config.get("threshold", DEFAULT_THRESHOLD)),
    )
```

`config` holds the `--config key=value` pairs from `cmon add`. Each value is parsed as
JSON when it can be, else kept as a string: `threshold=90` arrives as the integer `90`,
`path=/var` as the string `"/var"`. Coerce to the type you want (`float(...)` above) and
supply a default for every key, so a monitor added with no config still works.

## State and persistence

`cmon` stores state as a JSON blob and rebuilds your dataclass from it each poll. Two
rules follow:

- **Keep state flat**: primitives (`int`, `float`, `str`, `bool`, `None`) and `Enum`
  fields. Only the top level is reconstructed, so a nested dataclass comes back as a plain
  dict. `Enum`-typed fields are coerced back to the enum automatically.
- **The loader is forgiving**: it drops keys it does not recognize and leaves missing
  fields at their defaults. A state written by an older or newer version of the monitor
  still loads. This is deliberate: losing a field costs at worst one duplicate
  notification, while refusing to load would drop every alert.

## Notifications

A `Notification` (from `cmon.notify`) is backend-neutral:

| Field | Meaning |
|---|---|
| `title` | Short headline. |
| `message` | The body. |
| `priority` | ntfy scale: `min`, `low`, `default`, `high`, `urgent`. `default` sends no priority header. |
| `tags` | Comma-separated ntfy emoji shortcuts, e.g. `"warning,floppy_disk"`. |
| `identity` | Sender label, prepended to the title as `[identity]`. Usually left blank to inherit the scope's default (the hostname). |

Compose messages in a small helper (`_compose` in `disk.py`) so every branch of `step`
builds them the same way.

## Register, test, iterate

With the spec written, drive it through the CLI. These use the `disk` monitor in user
scope:

```bash
cmon --user add monitors/disk.py --config path=/ --config threshold=90
cmon --user observe disk     # run observe() and print render_observe; changes nothing
cmon --user test disk        # run the step() self-tests; --send also delivers them
cmon --user poll disk        # force one real poll: advances state, may notify
cmon --user state disk       # show the stored state and last run
```

`observe` and `test` need no notification backend, so reach for them first. Editing the
spec after `add` does not update the registered copy: `cmon` copies the file into its own
directory at `add` time. Re-register with `remove` then `add` to pick up changes.

A system-scope monitor whose probe reads under `/home`, `/root`, or `/run/user` fails at
every tick, because the dispatcher's sandbox hides those directories, even though `observe`
from your shell works. Register it with `--read-path` for each directory it reads, and say
so in its install runbook:

```bash
sudo cmon add --name fauxprez --read-path /home/me fauxprez/
```

## Splitting a monitor into a package

When a monitor grows past one file (a substantial `observe` probe is the usual reason),
make it a **package**: a directory whose `monitor.py` is the entry module, beside any
helper modules. `cmon add` takes the directory and installs the whole tree; the helpers
travel with the spec and load in the same process, so a root-scope monitor's probe runs as
root with no subprocess.

```
monitors/load/
  monitor.py    # the Monitor subclass and build(), exactly as a single-file spec
  observe.py    # the probe, imported by monitor.py
```

The entry module reaches its helpers by **relative import**:

```python
# monitors/load/monitor.py
from .observe import sample
```

Register the directory rather than a file; everything else is the same:

```bash
cmon --user add monitors/load/ --config threshold=2
```

`cmon` loads `monitor.py` as a package namespaced under the monitor's name, so helper
module names never clash between monitors. `remove` deletes the whole installed directory.

## Testing your monitor

Drive `step` directly with a hand-built `Context` and a `LogNotifier`, which records
notifications instead of sending them. This tests the state machine without touching the
real world:

```python
from cmon.notify import LogNotifier
from cmon.spec import Context


def test_alerts_once_when_over_threshold():
    monitor = DiskMonitor(path="/data", threshold=90.0)
    state = DiskState()
    notifier = LogNotifier()
    ctx = Context(
        now=1000.0, obs=95.0, state=state,
        notify=notifier.send, log=lambda _: None, config={},
    )
    monitor.step(ctx)
    assert [n.title for n in notifier.notifications] == ["Disk almost full"]
    assert state.alerted is True
```

`LogNotifier(sent=False)` reports every send as failed, which is how you test that
bookkeeping does not advance on a failed delivery. See `tests/test_disk_monitor.py` and
`tests/test_load_monitor.py` for the full pattern.

## References

- `src/cmon/spec.py`: the `Monitor` and `Context` definitions.
- `src/cmon/notify.py`: `Notification`, the notifier backends, and `LogNotifier`.
- `monitors/disk.py`: the simple worked example.
- `monitors/load/`: an advanced package example that reads `/proc/loadavg` and alerts on
  sustained per-core CPU saturation, with the probe split into `observe.py`.
- `boff/`: a Bun Off bundle whose skill packages this guide, the house conventions, and
  templates for a monitor's four files, plus a rule holding the invariants. Deploy it as
  described in `boff/README.md`.
