"""The knowledge layer's ``corrections``: a value corrected after someone had used it.

A shared document states the current value. It cannot say who already acted on the
old one. A correction entry names a fact version that was later corrected, when and
where it was corrected, and every use of the old value before that: the documents that
stated it while it stood, with their authors and times. Two kinds:

* ``retraction``: the version was found to be an error (``retracted_at``,
  ``retracted_in``); it is corrected to the version true at that time;
* ``supersession``: a later version replaced it (the next item's ``valid_from``, and
  the documents announcing the change).

Read from the layer's own items and the export's ``authored`` edges only, so it needs no
world change. :func:`correction_entries` is the one function the layer and its check
both call. A correction no one used before it took effect has no entry.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from enterprise_sim.worlds.knowledge import _Export

__all__ = ["correction_entries"]


def _true_at(items: dict[str, dict[str, Any]], fact: str, at: str) -> str | None:
    """The item of ``fact`` in force at ``at`` (an ISO time), or ``None``."""
    for item in items.values():
        if item["fact"] != fact:
            continue
        start = str(item.get("valid_from") or "")
        end = item.get("valid_to")
        if start <= at and (end is None or at < str(end)):
            return str(item["id"])
    return None


def correction_entries(
    ex: _Export, items: dict[str, dict[str, Any]], supersessions: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The corrections of the world, ordered by item and kind (empty when none was used)."""
    artifact_of: dict[str, str] = {}
    for aid, n in ex.nodes.items():
        if n["type"] == "Artifact":
            path = ex.path_of(aid)
            if path is not None:
                artifact_of[path] = aid
    authors: dict[str, list[str]] = {}
    for e in ex.edges:
        if e["type"] == "authored":
            authors.setdefault(e["dst"], []).append(e["src"])
    announced = {str(e["new"]): list(e["announced_in"]) for e in supersessions}
    out: list[dict[str, Any]] = []
    for item_id in sorted(items):
        item = items[item_id]
        cases: list[tuple[str, str, list[str], str | None]] = []
        if item.get("retracted_at"):
            at = str(item["retracted_at"])
            cases.append(
                (
                    "retraction",
                    at,
                    list(item.get("retracted_in") or ()),
                    _true_at(items, item["fact"], at),
                )
            )
        nxt = items.get(str(item.get("superseded_by") or ""))
        if nxt is not None and nxt.get("valid_from"):
            cases.append(
                (
                    "supersession",
                    str(nxt["valid_from"]),
                    announced.get(str(nxt["id"]), []),
                    nxt["id"],
                )
            )
        for kind, at, corrected_in, corrected_to in cases:
            used = [
                {
                    "document": c["path"],
                    "at": c["at"],
                    "stance": c["stance"],
                    "authors": sorted(authors.get(artifact_of.get(c["path"], ""), [])),
                }
                for c in sorted(item["carriers"], key=lambda c: (c["at"], c["path"]))
                if c["verbatim"] and str(c["at"]) < at[:10]
            ]
            if not used:
                continue
            out.append(
                {
                    "item": item_id,
                    "fact": item["fact"],
                    "kind": kind,
                    "value": item["value"],
                    "corrected_at": at,
                    "corrected_in": sorted(corrected_in),
                    "corrected_to": corrected_to,
                    "used_by": used,
                    "users": sorted({p for u in used for p in u["authors"]}),
                }
            )
    return out
