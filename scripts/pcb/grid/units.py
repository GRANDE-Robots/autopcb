"""units.py: exact conversion between millimetres and integer nanometres.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from decimal import Decimal
from decimal import InvalidOperation


NM_PER_MM = 1_000_000


class Millimetres:
    """Converts millimetre values to exact integer nanometres."""

    def __call__(self, value: object) -> int:
        """Convert finite millimetres to exact integer nanometres."""
        if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
            raise ValueError("Millimetre values must be numbers")
        try:
            result = Decimal(str(value)) * NM_PER_MM
        except InvalidOperation as exc:
            raise ValueError("Invalid millimetre value") from exc
        if not result.is_finite() or result != result.to_integral_value():
            raise ValueError(
                "Coordinates must be finite and have at most nanometre precision"
            )
        return int(result)


mm = Millimetres()


class ToMillimetres:
    """Converts integer nanometres to millimetres."""

    def __call__(self, value: int) -> float:
        """Convert a length from nanometres to millimetres.

        Inputs:
            value: Length in nanometres.
        Outputs:
            The same length in millimetres.
        """
        return value / NM_PER_MM


to_mm = ToMillimetres()
