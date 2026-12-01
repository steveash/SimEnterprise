"""The knowledge layer's ``roster`` (who was on which team, when) and ``settings``.

A shared document says who is on a team now. It cannot say who was on it on a past
date. The roster lists every person of the world with their team history. Each
membership is ``{team, from, to}``: ``from`` is the ``member_of`` edge's time, and
``to`` is its ``until``, else the person's ``left_at``, else null while it lasts. So a
set engine can ask who was on a team on a date. ``settings`` carries the knobs a set
engine needs to read a world: the distractor density and the rates it scales.
Both are read from the export alone, and the check recomputes them.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from enterprise_sim.worlds.knowledge import _Export

__all__ = ["roster_entries", "settings_entry"]


def roster_entries(ex: _Export) -> list[dict[str, Any]]:
    """Every person of the world with their team history, ordered by id."""
    teams: dict[str, list[dict[str, Any]]] = {}
    for e in ex.edges:
        if e["type"] != "member_of" or ex.nodes.get(e["dst"], {}).get("type") != "Team":
            continue
        teams.setdefault(e["src"], []).append(e)
    out: list[dict[str, Any]] = []
    for pid in sorted(p for p, n in ex.nodes.items() if n["type"] == "Person"):
        props = ex.nodes[pid]["props"]
        left = props.get("left_at")
        history = [_membership(e, left) for e in sorted(teams.get(pid, []), key=_order)]
        out.append(
            {
                "id": pid,
                "name": props.get("name"),
                "joined_at": props.get("joined_at"),
                "left_at": left,
                "teams": history,
            }
        )
    return out


_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


def _order(edge: dict[str, Any]) -> tuple[str, str]:
    return str(edge.get("created_at")), str(edge["dst"])


def _membership(edge: dict[str, Any], left: Any) -> dict[str, Any]:
    """``{team, from, to}`` of one ``member_of`` edge; a malformed time refuses.

    ``from`` must be a timestamp. ``until`` must be absent, null or a timestamp; an empty
    or malformed one is refused, never read as absent (the import check holds the same).
    """
    from enterprise_sim.worlds.knowledge import KnowledgeError

    start = edge.get("created_at")
    if not isinstance(start, str) or not _TIMESTAMP.fullmatch(start):
        raise KnowledgeError(f"{edge.get('id')}: a membership without a start time")
    until = (edge.get("props") or {}).get("until")
    if until is not None and (not isinstance(until, str) or not _TIMESTAMP.fullmatch(until)):
        raise KnowledgeError(f"{edge.get('id')}: a malformed until {until!r}")
    return {"team": edge["dst"], "from": start, "to": until if until is not None else left}


def settings_entry(config: dict[str, Any]) -> dict[str, Any]:
    """The world's distractor density and the rates it scales (each capped at 1)."""
    facts = config.get("facts") or {}
    density = float(facts.get("distractor_density", 1.0))
    stale = float(facts.get("stale_rate", 0.0))
    conflict = float(facts.get("conflict_rate", 0.0))
    return {
        "distractor_density": density,
        "stale_rate": stale,
        "conflict_rate": conflict,
        # rounded, so the layer never carries float noise (0.07500000000000001)
        "effective_stale_rate": round(min(1.0, stale * density), 6),
        "effective_conflict_rate": round(min(1.0, conflict * density), 6),
    }
