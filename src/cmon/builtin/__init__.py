"""Monitor specs bundled with cmon and installable with ``cmon add --builtin``.

A built-in spec ships inside the wheel, so ``cmon add --builtin heartbeat`` works no
matter how cmon was installed: from a repo checkout, or straight from GitHub with
``uv tool install`` where no ``monitors/`` tree is on disk. The spec source of truth
stays under the repo's ``monitors/`` directory; a hatch ``force-include`` copies it into
this package at build time (see ``pyproject.toml``).
"""

import importlib.resources as resources
from pathlib import Path

from cmon.config import ConfigError

# name -> (filename as shipped in this package, source path under a repo checkout).
# The two differ because the spec is force-included into the wheel, not stored in src/.
BUILTINS: dict[str, tuple[str, str]] = {
    "heartbeat": ("heartbeat.py", "monitors/heartbeat.py"),
}


def builtin_names() -> list[str]:
    """Return the names of the bundled monitor specs, sorted."""
    return sorted(BUILTINS)


def resolve_builtin(name: str) -> Path:
    """Return a filesystem path to the bundled spec ``name``.

    Prefers the copy shipped inside this package (present in an installed wheel) and
    falls back to the source under the repo's ``monitors/`` tree, so the command works
    both from an install and from a source checkout run via ``uv run``.

    Raises ConfigError for an unknown name or a spec that is neither shipped nor found
    in the checkout.
    """
    try:
        shipped, dev_relpath = BUILTINS[name]
    except KeyError:
        available = ", ".join(builtin_names())
        raise ConfigError(
            f"unknown built-in monitor {name!r}; available: {available}"
        ) from None

    # Installed wheel: shipped alongside this package by the force-include.
    packaged = resources.files(__name__).joinpath(shipped)
    if packaged.is_file():
        return Path(str(packaged))

    # Source checkout: the spec's source of truth under the repo root.
    # __file__ is src/cmon/builtin/__init__.py, so parents[3] is the repo root.
    example = Path(__file__).resolve().parents[3] / dev_relpath
    if example.is_file():
        return example

    raise ConfigError(f"built-in monitor {name!r} is not available in this install")
