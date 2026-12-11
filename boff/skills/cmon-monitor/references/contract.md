# The cmon monitor contract

Everything a monitor spec must implement, distilled from `src/cmon/spec.py`,
`src/cmon/notify.py`, and `src/cmon/state.py`. Verify against the live source when something
here does not match what you see: the public repository is the authority, and the links at
the bottom point at it.

## What a spec is

A monitor spec is a Python file, or a directory whose entry module is `monitor.py`, that
defines either a module-level `MONITOR` instance or a `build(config)` factory returning one.
`build` wins when both exist.

A monitor is a state machine: `observe` reads the world, `step` folds the observation into
persisted state and fires notifications, and `test_cases` declares self-tests that exercise
`step`.

## Monitor

```python
class Monitor(ABC):
    interval: str = "5m"        # default poll cadence, overridable at `cmon add` time
    State: type = NoState       # the dataclass describing what is remembered between polls

    @abstractmethod
    def observe(self) -> Any: ...
    @abstractmethod
    def step(self, ctx: Context) -> None: ...

    def test_cases(self) -> list[Case]: ...          # defaults to []
    def render_observe(self, obs: Any, state: Any) -> str: ...
```

- `observe()`: read the world and return an observation. It must not change stored state, and
  it must keep every side effect out: `cmon observe` calls it on its own for a dry run.
- `step(ctx)`: advance `ctx.state` by one poll, calling `ctx.notify` where warranted.
- `test_cases()`: the self-tests `cmon test` runs. Optional, but write them: they are the only
  automated check of the state machine.
- `render_observe(obs, state)`: the dry-run report. The default is
  `f"observation: {obs}\nstate:       {state}"`; override it for a richer view.
- Only `observe` and `step` are abstract. A stateless monitor may omit `State` and
  `test_cases`.

## Context

What `step` is handed for one poll:

| Field | Type | Meaning |
| --- | --- | --- |
| `now` | `float` | the poll's timestamp, in seconds since the epoch |
| `obs` | `Any` | whatever `observe()` returned |
| `state` | `Any` | a mutable instance of the monitor's `State`, persisted after `step` returns |
| `notify` | `Callable[[Notification], bool]` | delivers a notification; returns whether it was sent |
| `log` | `Callable[[str], None]` | writes a line to cmon's log |
| `config` | `Mapping[str, Any]` | the registered config, also passed to `build` |
| `testing` | `bool` | true under `cmon test` |

`notify` reports delivery so a monitor can advance its notification bookkeeping only on
success. A send can fail exactly when the alert matters most, so gate the state change on the
return value.

`testing` is true when `cmon test` is exercising `step` in isolation. Guard any real side
effect that is not `notify` or `log` (a subprocess call, a file write) behind
`if not ctx.testing`.

## Case

```python
@dataclass
class Case:
    obs: Any                                     # the observation to feed step()
    expect: list[str] = field(default_factory=list)   # the ordered notification TITLES
    pre: Any = None                              # a State instance; None means State()
    now: float = 0.0                             # sets ctx.now
    label: str = ""                              # names the case in test output
```

`expect` lists notification *titles*, in order. An empty `expect` asserts that nothing fires.
`cmon test` never calls `observe()`: it runs `step` on the `obs` you supply, with a capturing
`notify` that always reports success.

Express elapsed time by setting timestamps in `pre` relative to `now`, for example
`now - 600`.

## Notification

```python
@dataclass(frozen=True)
class Notification:
    title: str
    message: str
    priority: str = "default"   # ntfy scale: min, low, default, high, urgent
    tags: str = ""              # comma-separated ntfy emoji shortcuts, e.g. "warning,fire"
    identity: str = ""          # sender label, prepended to the title as "[identity]"
```

Leave `identity` unset unless one monitor must speak for several hosts: cmon's notifier fills
in the scope's default.

## State and persistence

cmon stores the state dataclass as a JSON blob after every successful `step`, and rebuilds it
on the next poll.

- Keep it **flat**: only the top level is reconstructed into the dataclass, so a nested
  dataclass comes back as a plain dict. Use primitives and `Enum`s.
- Give **every field a default**: the state is built from `{}` on the first run.
- `Enum`-typed fields are coerced back automatically, including through `X | None`.
- The loader is deliberately forgiving: it drops unknown keys and leaves missing ones at their
  defaults, so a state written by an older version still loads.
- A non-serializable field fails the save. Never store a `Path`, a `Connection`, or a probe
  dataclass.
- A `step` that raises leaves the previous state untouched and records the run as an error.

## Configuration

```python
def build(config: Mapping[str, Any]) -> ThingMonitor:
    """Construct the monitor from its registered config."""
    return ThingMonitor(threshold=float(config.get("threshold", DEFAULT_THRESHOLD)))
```

- A `--config KEY=VALUE` value is parsed as JSON when it can be, and kept as a string
  otherwise. So `threshold=90` arrives as an `int`, `enabled=true` as a `bool`, and
  `things=md4` as a `str`.
- Supply a default for every key, and coerce every value explicitly.
- A single list value arrives as a bare string. Accept both a comma-separated string and a
  real list.

## The command-line loop

```bash
cmon add --name thing --config threshold=90 thing/   # register; also validates the spec
cmon test thing                                      # run test_cases() against step()
cmon test --send thing                               # ... and really send the notifications
cmon observe thing                                   # run observe() + render_observe()
cmon poll thing                                      # force one real poll now
cmon state thing                                     # show the stored state
cmon list                                            # all registered monitors
cmon remove thing                                    # unregister and delete the copy
```

- `cmon add` takes a `.py` file or a package directory, plus `--interval`, `--name`, and
  repeatable `--config KEY=VALUE`. It loads the spec immediately, so a broken spec is rejected
  at registration rather than at the next tick.
- `cmon add` **copies** the spec into cmon's own monitors directory. Editing the source
  afterwards changes nothing: `remove` then `add` again.
- `--system` acts on `/var/lib/cmon` and `/etc/cmon`; `--user` on the invoking user's data
  root, which is the default when not root. A monitor that must act as root (a shutdown, a
  privileged read) needs the system scope.
- The system dispatcher's sandbox hides `/home`, `/root`, and `/run/user`. A probe that reads
  there under the system scope needs `cmon add --read-path DIR` for each directory: a
  read-only grant that `cmon remove` revokes. `cmon observe` from a shell does not run in the
  sandbox, so it passes while every tick fails without the grant.
- Intervals parse as `30s`, `5m`, `6h`, `2d`, `1w`, or a compound like `1h30m`. A bare integer
  is seconds.

## Helpers worth reusing

From `cmon.duration`:

- `human_duration(seconds)` renders a span as `"2d 3h 40m"`.
- `ago(now, ts)` renders `"3h 20m ago"`.

Use both in notification messages and in the state's `describe(now)`, so no monitor writes its
own duration formatting.

## Source

- Authoring guide: <https://github.com/bugcounting/cmon/blob/main/MONITORS.md>
- Contract: <https://github.com/bugcounting/cmon/blob/main/src/cmon/spec.py>
- Notifications: <https://github.com/bugcounting/cmon/blob/main/src/cmon/notify.py>
- Persistence: <https://github.com/bugcounting/cmon/blob/main/src/cmon/state.py>
- Simple example: <https://github.com/bugcounting/cmon/blob/main/monitors/disk.py>
- Package example: <https://github.com/bugcounting/cmon/tree/main/monitors/load>
