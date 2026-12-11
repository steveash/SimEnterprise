"""``[thread_facts]``: deciding facts stated only in a reply in someone else's thread.

See :mod:`enterprise_sim.facts.thread_facts`. At its default nothing is planted, and the
section is not even a key of the stored config, so no world id moves.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["ThreadFactsConfig"]


class ThreadFactsConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    count: int = Field(
        default=0,
        ge=0,
        le=60,
        description=(
            "Channel threads, each started by one member asking a fact's question and "
            "answered by a second member in a reply. The reply is the only artifact "
            "that states the fact."
        ),
    )
