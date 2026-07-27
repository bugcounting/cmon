# Writing cmon monitors

These invariants hold for every cmon monitor. Breaking one produces a spec that loads and
looks right but fails on a real host, in a test run, or on the first restart.

- **Never import `cmon` from the probe or from its test script.** The probe must run on a
  host where `cmon` is not installed, and the tests must run anywhere. Both are standard
  library only.
- **Keep `observe` free of side effects.** It reads the world and returns a value. Anything
  else belongs in `step`, and anything there beyond `ctx.notify` and `ctx.log` goes behind
  `if not ctx.testing`.
- **Advance bookkeeping only when a send succeeds.** Fold the call into the condition
  (`... and ctx.notify(...)`) so a failed send is retried on the next poll rather than
  silently dropped.
- **Every state field is a flat primitive or an `Enum`, with a default.** cmon builds the
  state from `{}` on the first run and persists it as JSON, so nested or non-serializable
  fields break the round trip.
- **Derive expected titles in `test_cases` from `_compose` or `_title`, never from a
  literal**, and express thresholds and elapsed times relative to the configured values so
  the cases survive any `--config`.
- **Degrade, never raise, in the probe.** Catch narrowly (`except (OSError, ValueError)`),
  return `None` or a documented default, and say in the docstring why a missing value is
  normal. Raise only when a degraded answer would actively mislead.
- **Never edit a registered copy** under `/etc/cmon/monitors` or `~/.config/cmon/monitors`.
  `cmon add` copies the spec, so edit the source and re-register with `cmon remove` and
  `cmon add`.

Run `python3 <pkg>/test_check_thing.py` and `python3 <pkg>/check_thing.py -v` before
reporting a monitor as working, and `cmon test` wherever `cmon` is installed.
