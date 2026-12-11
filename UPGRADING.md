# Upgrading cmon

cmon warns you when the installed binary and an existing data root disagree on the on-disk
format, so a significant update never silently misreads old data. This page explains the
warning, the downgrade guard, and how to clear both.

## The short version

1. Reinstall the binary: `uv tool install <source> --reinstall`.
2. Run any command. If nothing changed on disk, you see no warning: you are done.
3. If you see a "data format" warning, review your config and monitors, then run
   `cmon --<scope> setup --upgrade` to acknowledge and clear it.

## How the check works

cmon stamps a single integer, the **data format version**, into each data root when
`setup` provisions it. Every command compares that stamp against the version the running
binary expects:

- **Stamp matches:** silent. This is the common case: most releases do not change any
  on-disk format.
- **Binary is newer than the data root** (you upgraded cmon): cmon prints a warning and
  continues. The readers tolerate the older layout, but you should adopt any new config
  options and revise monitors as the release notes describe, then restamp.
- **Binary is older than the data root** (you downgraded, or run an old binary against data
  a newer cmon wrote): cmon refuses and exits, because the old binary may misread the newer
  format. Install a newer cmon, or pass `--force` to override at your own risk:
  `cmon --<scope> --force list`.

The data format version is deliberately coarse: maintainers bump it only when an on-disk
format actually changes (see below), so ordinary upgrades produce no noise.

## Clearing the warning: `setup --upgrade`

After you have reviewed your config and monitors, restamp the data root:

```bash
cmon --user setup --upgrade     # user scope
sudo cmon setup --upgrade       # system scope
```

`setup --upgrade`:

- Restamps the data root to the installed binary's data format version, silencing the
  warning.
- Writes the current config skeleton next to your live config as `config.toml.dist`. Diff
  it against your `config.toml` to spot new or renamed options: cmon never overwrites your
  `config.toml`.
- Refuses to lower the stamp. If the data root is at a newer format than the binary, it
  tells you to install a newer cmon instead.

`setup --upgrade` only touches the data root: it does not reinstall or re-enable the
systemd timer.

## When the dispatcher units change

Some releases change the systemd units, not the data format, so no warning appears. Rerun
`setup` (without `--upgrade`) to rewrite them. It keeps the per-monitor `--read-path` grants
in `cmon.service.d`:

```bash
sudo cmon setup
```

Since `--read-path` arrived, the system unit sets `ProtectHome=tmpfs` instead of
`ProtectHome=yes`. A system install whose unit is older ignores every grant until you rerun
`setup`, because systemd cannot bind a path under `/home` while `ProtectHome=yes` is set.

## When a format change is severe

The warning tells you to revise, not how far. For most bumps, editing `config.toml` and
adjusting a monitor spec is enough. When a release states that the change is incompatible
beyond repair, the clean path is to wipe and rebuild the scope:

```bash
cmon --user teardown --force --purge     # remove the data root and generated config
cmon --user setup --no-service           # provision fresh at the new format
# re-add your monitors and re-enter your config
```

Keep a copy of your monitor specs and `config.toml` first: `teardown` removes the data root
but never deletes a file you authored and left in a scope directory.

## For maintainers: when to bump the data format version

The version is `DATA_VERSION` in `src/cmon/db.py`. Bump it by one, in the same commit, when
you change any of these in a way an older binary cannot read:

- the config schema (`AppConfig` and `CONFIG_SKELETON` in `src/cmon/config.py`),
- the database schema (`_SCHEMA` in `src/cmon/db.py`),
- the monitor or state contract (`src/cmon/spec.py`, `src/cmon/state.py`).

Leave it unchanged for format-neutral releases. The package version in `pyproject.toml` is
separate: it moves every release, while `DATA_VERSION` moves only on a format break.
