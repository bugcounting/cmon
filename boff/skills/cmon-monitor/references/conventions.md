# Monitor style conventions

The house style the shipped monitors follow. Match it: a monitor that reads like the others is
one a maintainer can pick up without re-learning anything.

## Docstrings

Follow PEP 257, in a light Google variant.

- Open with a one-line imperative summary on the same line as the opening quotes, ending in a
  period. For a longer docstring, add a blank line and then the details.
- Document intent and edge cases, never the obvious. Skip the docstring that would only echo
  the name.
- Do not repeat the type hints in prose: the annotations already state the types.
- A module docstring is a summary line, a blank line, and a bulleted list of the choices behind
  the module: what it reads, how it keeps identity stable, what it tolerates, and what it
  deliberately splits apart.
- Structured sections use Google headers, with `Attrs:` for a dataclass and `Args:` and
  `Raises:` for a function. Indent the entries by four spaces, with a hanging indent for a
  continuation:

  ```python
  Attrs:
      over_since: when the value first reached the threshold, or None below it.
      last_notify: when the last notification was sent, pacing ``repeat_every``; None
          when none has been sent.
  ```

- Mark up code in a docstring with reStructuredText double backticks (` ``over_since`` `), and
  introduce a literal block with `::`. Single backticks and Markdown belong in the `.md` files.
- A `__str__` docstring states the format it renders, so a reader knows the shape without
  running it.
- An `__init__` docstring is one line beginning with a verb: "Configure the thresholds and the
  timing."

## Comments

Comment density is high, and every comment gives a reason. A comment that restates the code is
noise.

- `#` above a line, or trailing a constant or enum member, for ordinary explanation.
- `##` for the narrative inside a long `step`: `#` marks the top-level branch and `##` its
  sub-cases.
- Number the branches of a state machine, so the flow can be followed from the comments alone:

  ```python
  # 1. The value is at or above the threshold.
  if worst.over:
      ## 1.1 First alert, once the value has held long enough.
      if not st.alerting:
          ...
  ```

- Justify a `continue` or an early return on the same line: `continue  # process exited`.
- Justify every constant where it is declared, especially a bound or a magic value.
- State the domain fact a test pins, not what the assertion does:
  `# The kernel renumbers md4 to md127 on a reassembly; the UUID is unchanged.`

## Naming

| Thing | Convention | Example |
| --- | --- | --- |
| Project folder | `<name>-monitor` | `temperature-monitor` |
| Package folder | short, a valid identifier | `temp`, `mdraid` |
| Probe module | `check_<short>.py` | `check_temps.py` |
| Test module | `test_check_<short>.py` | `test_check_temps.py` |
| Runbook | `<name>-monitor.md` | `temperature-monitor.md` |
| Reading dataclass | `<Thing>Reading`, `<Thing>Sample` | `TempReading`, `TempSample` |
| State dataclass | `<Thing>State` | `TempState` |
| Monitor class | `<Thing>Monitor` | `TempMonitor` |
| Defaults | `DEFAULT_<KEY>`, `Final` | `DEFAULT_HIGH_SUSTAIN` |

Pure parsers are `parse_*` or a named conversion; I/O wrappers are `read_*`, with the private
ones `_read_*`. The split is what makes the parser testable without the real hardware.

## Typing

Target Python 3.12 and type everything public.

- `Final` on every module constant, with the concrete type: `Final[float]`, `Final[Path]`,
  `Final[frozenset[str]]`.
- Modern syntax throughout: `X | None`, `tuple[str, ...]`, `Mapping[str, Any]`,
  `Sequence[str] | None`.
- `StrEnum` for events and severity levels. A `StrEnum` compares as text, so an ordered
  severity needs an explicit rank map, documented as such.
- Frozen dataclasses for probe readings, a mutable dataclass for state.
- Write timing defaults as arithmetic: `5 * 60`, not `300`.

## Rendering

- Label the lines of a rendered block, `Title: value`, and align the values when there are only
  a few.
- Render an unset timestamp with a word, not an empty string: `never`, `none`, `n/a`,
  `not currently down`.
- Render an empty collection explicitly and in parentheses: `(no readable sensors)`.
- Render a boolean setting as `on`/`off`, and an unset selection as `all`.
- Render every duration through `human_duration` or `ago` from `cmon.duration`.

## Notifications

- Titles are short noun phrases, with no trailing period: "Temperature still high", "Relay
  tunnel back up".
- Messages are complete sentences ending in a period, and carry the number and the duration
  that justify the alert.
- The priority ladder in use: `urgent` when data is at risk or unreachable, `high` for a
  degraded state or a warning, `default` for a recovery.
- Tags are ntfy emoji shortcuts: `warning`, `fire`, `rotating_light`, `thermometer`,
  `floppy_disk`, and `white_check_mark` for every recovery.

## Lint

- Line length is 88. Split a long f-string across implicit concatenation, and wrap a long
  return in parentheses.
- Suppress a warning at the line that fires it, naming the specific rule and stating why:
  `# noqa: BLE001 - report any spec import failure uniformly`.
- A test script opts out of docstring rules once, at the top, with the reason:
  `# ruff: noqa: D101, D102, D103, D107  # a test script: method names document the cases`.

## Documentation

- Prefer the active voice and lead with the point.
- Prefer a colon over a dash to introduce an explanation or a list. Reserve the en-dash for a
  numeric range and the em-dash for a strong aside, used rarely.
- Use an arrow only for a sequence or a hierarchy, never as shorthand for a chain of reasoning.
- Keep emoji out of the code and out of the monitor's `.md`.
