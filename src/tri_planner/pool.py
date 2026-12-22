"""The athlete's pool: its length, whole lengths of it, and yards.

Swims are kept in metres and their paces in seconds per 100 m everywhere (`workouts.Step.distance_m`,
`Settings.swim_css_s_per_100m`, synced activities), whatever the pool. A set is written in the pool's own unit
("4 × 200") and rounded to whole lengths here; a yard pool's distances and paces are turned into yards, and back, here
only. Pure.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

M_PER_YARD = 0.9144
# How far an even number of lengths (finishing where it started) may be from what a set asks for, as a share of it,
# before an odd one that is nearer is swum instead: 50 m in a 50 m pool is one length, not two.
EVEN_REACH = 0.25


class PoolUnit(StrEnum):
    METRES = "m"
    YARDS = "yd"


class Pool(BaseModel):
    model_config = ConfigDict(frozen=True)

    # In the pool's own unit: 25 m, 50 m, 25 yd, 33.33 m.
    length: float = Field(default=25, ge=10, le=100)
    unit: PoolUnit = PoolUnit.METRES

    @field_validator("length")
    @classmethod
    def _to_the_centimetre(cls, value: float) -> float:
        return round(value, 2)

    @property
    def yards(self) -> bool:
        return self.unit is PoolUnit.YARDS

    @property
    def length_m(self) -> float:
        return self.metres(self.length)

    def __str__(self) -> str:
        return f"{self.length:g} {self.unit.value}"

    # Distances: metres to the pool's unit and back.

    def metres(self, distance: float) -> float:
        """A distance in the pool's unit, in metres to the centimetre (a whole number stays an int)."""
        metres = round(distance * M_PER_YARD if self.yards else distance, 2)
        return int(metres) if metres == int(metres) else metres

    def exact(self, metres: float) -> float:
        """Metres in the pool's unit, to the hundredth: what a watch is told."""
        return round(metres / M_PER_YARD, 2) if self.yards else round(metres, 2)

    def shown(self, metres: float) -> int:
        """Metres in the pool's unit, as a page writes them."""
        return round(self.exact(metres))

    def distance_text(self, metres: float) -> str:
        """ "1,500 m", or "1,500 yd" in a yard pool."""
        return f"{self.shown(metres):,} {self.unit.value}"

    # Whole lengths. ``distance`` is in the pool's unit, the answer in metres.

    def fit(self, distance: float) -> float:
        """The whole lengths nearest ``distance``: an even number, unless that is over `EVEN_REACH` away."""
        pair = 2 * self.length
        even = pair * max(1, round(distance / pair))
        if abs(even - distance) <= distance * EVEN_REACH:
            return self.metres(even)
        return self.metres(self.length * max(1, round(distance / self.length)))

    def rounded(self, distance: float, hundreds_from: int) -> float:
        """``distance`` as a pool set writes it, in even lengths: to about 50, or 100 from ``hundreds_from``."""
        pair = 2 * self.length
        step = pair * max(1, int((50 if distance < hundreds_from else 100) / pair))
        return self.metres(max(pair, round(distance / step) * step))

    def lengths(self, metres: float) -> float:
        """Metres swum, to the nearest length."""
        return self.metres(round(self.exact(metres) / self.length) * self.length)

    # Paces: seconds per 100 m to seconds per 100 of the pool's unit and back.

    @property
    def pace_unit(self) -> str:
        return f"/100 {self.unit.value}"

    def pace_shown(self, s_per_100m: float) -> float:
        return s_per_100m * M_PER_YARD if self.yards else s_per_100m

    def pace_stored(self, shown: float) -> float:
        return shown / M_PER_YARD if self.yards else shown

    # The swim test: two time trials, about 400 and 200 of the pool's unit in whole lengths.

    @property
    def test_distances(self) -> tuple[float, float]:
        return self.fit(400), self.fit(200)


DEFAULT_POOL = Pool()
