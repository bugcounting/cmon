"""The probe half of the pkg_counter package fixture.

Exists so the package fixture exercises a sibling module reached by a relative import.
"""


def probe() -> int:
    """Return the fixed observation the counter monitor folds in each poll."""
    return 1
