"""``[window_reuse]``: a Slack window whose content is reused downstream, with every dependent.

See :mod:`enterprise_sim.facts.window_reuse`. At its default nothing is planted, and the
section is not even a key of the stored config, so no world id moves.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["WindowReuseConfig"]


class WindowReuseConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    count: int = Field(
        default=0,
        ge=0,
        le=30,
        description=(
            "Conversation windows, each one author's messages in a channel. A note reuses "
            "the window's fact, a later version revises the note, and an answer cites the "
            "later version. Another member states the fact independently, and a second "
            "answer cites them. The author's next window is untouched."
        ),
    )
