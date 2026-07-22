"""Tests for generic state serialization with enum coercion."""

from dataclasses import dataclass, field
from enum import StrEnum

from cmon import state


class Color(StrEnum):
    RED = "red"
    BLUE = "blue"


@dataclass
class Sample:
    count: int = 0
    ratio: float | None = None
    color: Color = Color.RED
    maybe: Color | None = None
    tags: list[str] = field(default_factory=list)


def test_round_trip_preserves_values_and_enum_types() -> None:
    original = Sample(count=3, ratio=1.5, color=Color.BLUE, maybe=Color.RED, tags=["a"])
    restored = state.from_dict(Sample, state.to_dict(original))
    assert restored == original
    assert isinstance(restored.color, Color)  # coerced back from its stored string
    assert isinstance(restored.maybe, Color)  # Optional[Enum] is coerced too


def test_to_dict_unwraps_enums_to_json_primitives() -> None:
    color = Color.BLUE
    assert state.to_dict(Sample(color=color))["color"] == color.value


def test_from_dict_drops_unknown_keys() -> None:
    # A field a newer monitor version added, unknown to this one, must not crash load.
    restored = state.from_dict(Sample, {"count": 1, "gone": "ignored"})
    assert restored.count == 1


def test_from_dict_fills_absent_fields_with_defaults() -> None:
    restored = state.from_dict(Sample, {"count": 7})
    assert restored.count == 7
    assert restored.color is Color.RED  # absent field keeps its default
    assert restored.maybe is None


def test_optional_enum_none_stays_none() -> None:
    assert state.from_dict(Sample, {"maybe": None}).maybe is None
