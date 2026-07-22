"""Serialize a monitor's state dataclass to and from JSON.

Each monitor defines its own flat state dataclass; cmon stores it as a JSON blob. This
module handles the conversion generically, including coercing Enum-typed fields back
from their stored values, so a monitor never has to write load/save boilerplate.

The loader is deliberately forgiving: it drops unknown keys and keeps missing ones at
their defaults, so a state file written by an older or newer monitor version still
loads. Losing a field costs at worst one duplicate notification; refusing to load costs
every alert.

Limitation: only the top level is reconstructed into the dataclass. Nested dataclasses
come back as plain dicts, so keep state flat (primitives and Enums), as the shipped
monitors do.
"""

import types
from dataclasses import fields, is_dataclass
from enum import Enum
from typing import Any, Union, get_args, get_origin, get_type_hints


def encode(value: Any) -> Any:
    """Convert a state value into JSON-serializable primitives.

    Recurses through dataclasses, lists, tuples, and dicts, and unwraps Enums to their
    stored value so the result round-trips through json.
    """
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: encode(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (list, tuple)):
        return [encode(item) for item in value]
    if isinstance(value, dict):
        return {key: encode(item) for key, item in value.items()}
    return value


def to_dict(state: object) -> dict[str, Any]:
    """Render a state dataclass instance as a JSON-serializable dict."""
    if not is_dataclass(state) or isinstance(state, type):
        raise TypeError(f"expected a dataclass instance, got {type(state)!r}")
    return {f.name: encode(getattr(state, f.name)) for f in fields(state)}


def from_dict[T](cls: type[T], data: dict[str, Any]) -> T:
    """Build a state dataclass from stored data, coercing Enum-typed fields.

    Unknown keys are dropped and absent fields fall back to their defaults.
    """
    if not is_dataclass(cls):
        raise TypeError(f"expected a dataclass type, got {cls!r}")
    hints = get_type_hints(cls)
    kwargs: dict[str, Any] = {}
    for field in fields(cls):
        if field.name not in data:
            continue
        value = data[field.name]
        enum_type = _enum_type(hints.get(field.name))
        if enum_type is not None and value is not None:
            value = enum_type(value)
        kwargs[field.name] = value
    return cls(**kwargs)


def _enum_type(hint: Any) -> type[Enum] | None:
    """Return the Enum subclass a field annotation resolves to, else None.

    Unwraps Optional/Union so that both `Health` and `Health | None` are recognized.
    """
    if isinstance(hint, type) and issubclass(hint, Enum):
        return hint
    if get_origin(hint) in (Union, types.UnionType):
        for arg in get_args(hint):
            if isinstance(arg, type) and issubclass(arg, Enum):
                return arg
    return None
