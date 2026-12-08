"""``[dense_duplicates]``: superseded values repeated by many near-duplicate notes.

See :mod:`enterprise_sim.facts.dense`. At its default (no tiers) the section is not
even a key of the stored config, so no world id moves.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

__all__ = ["DenseDuplicatesConfig"]


class DenseDuplicatesConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tiers: dict[int, int] = Field(
        default_factory=dict,
        description=(
            "Copies per item -> how many items: for each, one owner-team note states a "
            "superseded value and that many near-duplicate copies repeat it, before a "
            "later correction (for example N = 10, 50 and 200)."
        ),
    )
    formal_per_tier: int = Field(
        default=1,
        ge=0,
        description=(
            "Per tier, how many corrections are formal (the announcement states the old "
            "value); the rest are informal (it states only the new value)."
        ),
    )

    @field_validator("tiers")
    @classmethod
    def _check(cls, tiers: dict[int, int]) -> dict[int, int]:
        for copies, items in tiers.items():
            if not 1 <= copies <= 500 or not 0 <= items <= 100:
                raise ValueError(f"[dense_duplicates] tier {copies} = {items} is out of range")
        return tiers
