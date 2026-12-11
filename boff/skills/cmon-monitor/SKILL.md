---
name: cmon-monitor
description: "Write, test, and document a cmon monitor spec: a standalone probe module, monitor.py, a stdlib-only test script, and an install runbook. Use when creating a new cmon monitor, changing an existing one, or reviewing a monitor against cmon's contract."
---

# cmon monitor spec

Build a monitor as a self-contained folder: a probe that also runs on its own, a spec that
turns observations into notifications, a test script that needs nothing but the standard
library, and a runbook that tells a user how to install it. Run the steps in order, and
report what you created and how you verified it.

## 1. Load the contract

The API is small and stable, but read it rather than recall it:

- Inside a `cmon` checkout, read `MONITORS.md` and `src/cmon/spec.py`.
- Otherwise read [`references/contract.md`](./references/contract.md), which distils both.
- When the monitor needs something neither covers, fetch the current source from the public
  repository, which is always the authority:
  `https://raw.githubusercontent.com/bugcounting/cmon/main/MONITORS.md` and
  `https://raw.githubusercontent.com/bugcounting/cmon/main/src/cmon/spec.py`.

Read [`references/conventions.md`](./references/conventions.md) before writing any code: it
holds the docstring, comment, naming, and typing style the shipped monitors follow.

## 2. Scope the monitor

Answer three questions before writing code, and ask the user when the request leaves one
open:

- What single fact does the probe read, and from where?
- Which events warrant a notification, and at what priority?
- What must the monitor remember between polls so it does not repeat itself?

Prefer the smallest state that answers the third question. A monitor that alerts once, repeats
on a cadence, and clears on recovery needs little more than a flag and two timestamps.

## 3. Lay out the folder

```
thing-monitor/              the monitor's own project folder
├── thing-monitor.md        the install runbook
└── thing/                  the cmon package spec: short name, a valid identifier
    ├── monitor.py          the entry module; the name is fixed by cmon
    ├── check_thing.py      the probe
    └── test_check_thing.py the tests
```

- `cmon add <dir>/` requires the entry module to be named `monitor.py`. Everything else in
  the folder is copied alongside it.
- For a very simple monitor, fold the probe into `monitor.py` (renamed to `thing.py`), but keep
  the folder, the test script, and the runbook.
- Copy the four files in [`templates/`](./templates/) as the starting point and rename
  `thing` throughout. They form a loadable spec as they stand, so they can be run and tested
  before the domain logic replaces the placeholders.

## 4. Write the probe

The probe reads the world and returns a value. Nothing else.

- Import only the standard library, and never import `cmon`: the probe must run on a host
  where `cmon` is not installed.
- Open with `#!/usr/bin/env python3`, then a module docstring: an imperative summary line, a
  blank line, and a bulleted list of the choices behind the probe (what it reads, how it keeps
  identity stable, what it tolerates, and that parsing is split from I/O).
- Give every module constant a `Final` annotation and a comment saying why the value is what
  it is.
- Model readings as frozen dataclasses. Each gets a `__str__` whose docstring states the
  format it renders. Wrap the collection in a container dataclass offering both a terse
  one-line summary and a full multi-line `__str__`, and render the empty case explicitly, for
  example `(no readable things)`.
- Degrade, never raise. Catch narrowly (`except (OSError, ValueError)`), return `None` or a
  documented default, and say in the docstring why a missing value is normal. Raise only when
  a degraded answer would actively mislead, and document what the runner does with it.
- Keep parsing pure and separate from I/O, so the parser is testable without the real source.
- End with `main(argv: Sequence[str] | None = None) -> int` so tests can call `main([])`, an
  `argparse` parser whose `description` is the docstring's first line, a `--verbose`/`-v` flag
  that prints the full `str(obs)` instead of the summary, exit code 0 for healthy and 1 for a
  problem, and `if __name__ == "__main__": sys.exit(main())`.

## 5. Write monitor.py

- Module docstring: an imperative summary ending `— cmon monitor spec`, a bulleted statement
  of the alerting policy, then a literal `Configuration keys and defaults:` block naming every
  key with its default and unit.
- Import the probe relatively (`from .check_thing import ...`) and reuse its `DEFAULT_*`
  constants instead of redefining them. Declare timing and policy defaults here as `Final`,
  written as arithmetic (`5 * 60`, not `300`).
- Declare an `Event(StrEnum)` naming every notification the monitor can send, one trailing
  inline comment per member.
- Declare the state dataclass: mutable, flat, every field a primitive or an `Enum` with a
  default, documented with an `Attrs:` block and the sentence that says it round-trips through
  JSON. Give it a `describe(now)` that renders timestamps as elapsed durations, and a
  `__str__` that calls `describe(time.time())`. `describe` takes the clock as an argument so it
  stays deterministic under test.
- Subclass `Monitor`: class attributes `interval` and `State` first, then a keyword-only
  `__init__` whose parameters all default to the `DEFAULT_*` constants and whose body is plain
  assignments.
- Keep the method order `observe`, `step`, `test_cases`, `render_observe`, private helpers.
- `observe` delegates to the probe in a line or two, and its docstring names anything it may
  raise.
- `step` opens with the three annotated locals that put types on `Context`'s `Any` fields:

  ```python
  st: ThingState = ctx.state
  obs: ThingSample = ctx.obs
  now = ctx.now
  ```

  Advance bookkeeping only when a send succeeds, by folding the call into the condition
  (`... and ctx.notify(...)`) so the state mutation sits inside the `if`. A failed send is then
  retried on the next poll instead of being dropped. Guard every side effect that is not
  `notify` or `log` behind `if not ctx.testing`.
- `test_cases` returns `list[Case]`, its docstring is a numbered `scenario -> expectation`
  table, and every expected title comes from `self._title(...)` or `self._compose(...).title`.
  Express thresholds relative to the configured values (`self.threshold + 1`) and elapsed time
  through state timestamps relative to `now`, so the cases survive any `--config`. Give each
  case a short lowercase `label`. Cover the negative cases too: too brief to alert, inside the
  repeat window, steady and normal.
- `render_observe(obs, state)` reuses the two `__str__` methods and adds the effective
  configuration. It must change nothing.
- `_compose(event, ...)` returns the `Notification` for an event through one `match` with a
  `case` per member and no default, so the enum stays exhaustive. `_title(event)` is a thin
  wrapper over it that exists for `test_cases`.
- End with a module-level `build(config)` that coerces every value explicitly around
  `config.get(key, DEFAULT_X)`: `--config` values arrive as JSON when they parse and as raw
  strings otherwise.

## 6. Write the test script

The test covers the probe: its parsing, its tolerance of a broken source, its rendering, and
its exit code. The state machine is covered by `test_cases()` through `cmon test`.

- Use `unittest` from the standard library. Import neither `cmon` nor pytest nor anything
  third-party, so the suite runs anywhere.
- Put `# ruff: noqa: D101, D102, D103, D107` above the module docstring, with the reason on the
  same line. The docstring states what the tests cover and how to run them.
- Bootstrap the import path so the file runs directly, and mark the imports that follow with
  `# noqa: E402`.
- Drive shared cases from a table with a column-legend comment, iterated with `subTest` so a
  failure names the scenario.
- Build a fake source tree under `tempfile.TemporaryDirectory`, and assert outside the `with`.
- Pin the CLI exit code by patching the read function and calling `main([])`.
- Name methods as full sentences and leave them undocumented: the name is the documentation.
  Use comments inside a test only to state the domain fact being pinned.
- Close with `if __name__ == "__main__": unittest.main()`.

## 7. Write the runbook

`<name>-monitor.md` is a numbered install runbook, not API documentation. Follow
[`templates/thing-monitor.md`](./templates/thing-monitor.md): a title, an intro naming the
package folder and the polling cadence, then the steps to run the probe standalone with `-v`,
install `cmon`, configure the notifier, `cmon add` the monitor, check it with
`cmon list`/`state`/`observe`, and run `cmon test`. Document every `--config` key together with
the reason for its default. If the probe reads under a user's home and the monitor may run in
the system scope, include `--read-path` in the system `cmon add` command. Add `##` discussion sections after the runbook for anything a user
would otherwise get wrong: what counts as a problem, a known limitation, or how the monitor
relates to an existing tool.

## 8. Verify

Run these and report the output. Never claim a monitor works without them:

```bash
python3 thing/test_check_thing.py     # the probe's own tests, stdlib only
python3 thing/check_thing.py -v       # the probe standalone; check the exit code
```

Where `cmon` is installed, register into the user scope and exercise the spec end to end:

```bash
cmon add --name thing-test thing/
cmon test thing-test                  # runs test_cases() against step()
cmon observe thing-test               # runs render_observe() on a live observation
cmon remove thing-test
```

`cmon add` copies the spec into cmon's own directory, so editing the source afterwards changes
nothing: `remove` and `add` again to pick up an edit. Also run the project's linter, formatter,
and type checker if the monitor's folder has them configured.

## Guardrails

- Never import `cmon` from the probe or from the test script.
- Keep every side effect out of `observe`, and guard anything beyond `notify` and `log` in
  `step` behind `if not ctx.testing`.
- Every state field must be a primitive or an `Enum`, must be flat, and must have a default:
  cmon builds the state from `{}` on the first run and persists it as JSON.
- Derive the titles in `test_cases` from `_compose` or `_title`, never from a literal.
- Do not edit a registered copy under `/etc/cmon/monitors` or `~/.config/cmon/monitors`: edit
  the source and re-register.
