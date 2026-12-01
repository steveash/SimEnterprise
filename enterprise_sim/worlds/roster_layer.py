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
        history = [
            {
                "team": e["dst"],
                "from": e.get("created_at"),
                "to": (e.get("props") or {}).get("until") or left,
            }
            for e in sorted(teams.get(pid, []), key=lambda e: (str(e.get("created_at")), e["dst"]))
        ]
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
