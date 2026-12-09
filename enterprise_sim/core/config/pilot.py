"""``[pilot]``: a team that decides in chat and records decisions in a spec repository.

See :mod:`enterprise_sim.assembly.spec_repo` and :mod:`enterprise_sim.facts.contradiction`.
At its default every part is off and the section is not even a key of the stored config,
so no world id moves.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = ["PilotConfig"]


class PilotConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    slack_only: bool = Field(
        default=False,
        description=(
            "Every deliverable renders only as its team-channel thread: no documents, so "
            "the team's knowledge is in chat and in its spec repository."
        ),
    )
    spec_repo: bool = Field(
        default=False,
        description=(
            "Each project commits a spec repository: AGENTS.md, one ADR per decision or "
            "policy fact that holds one value, and the commit log (fixed commit shas)."
        ),
    )
    contradictions: int = Field(
        default=0,
        ge=0,
        le=60,
        description=(
            "Channel messages planted against an ADR, cycled over three resolutions: the "
            "message is mistaken, the spec is updated, or the two are distinct."
        ),
    )

    @model_validator(mode="after")
    def _needs_specs(self) -> PilotConfig:
        if self.contradictions and not self.spec_repo:
            raise ValueError("[pilot] contradictions need spec_repo = true")
        return self
