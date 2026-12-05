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


def _true_at(items: dict[str, dict[str, Any]], item: dict[str, Any], at: str) -> str | None:
    """The version of ``item``'s fact in force at ``at`` that a retraction corrects to.

    Excluded are the retracted item itself and every version already retracted by ``at``.
    A version whose interval holds ``at`` is the answer; two or more refuse: the layer
    never picks one silently (the import check holds the same rule). When none holds
    it, the retracted item was the one in force, and the answer is the version believed
    again once it is retracted: the latest earlier one (the ledger's ``version_at``).
    None of either gives ``None``.
    """
    from enterprise_sim.worlds.knowledge import KnowledgeError

    found = []
    restored: list[tuple[str, str]] = []  # (valid_from, id) of versions started by ``at``
    for other in items.values():
        if other["fact"] != item["fact"] or other["id"] == item["id"]:
            continue
        retracted = other.get("retracted_at")
        if retracted and str(retracted) <= at:
            continue
        start = str(other.get("valid_from") or "")
        end = other.get("valid_to")
        if start <= at and (end is None or at < str(end)):
            found.append(str(other["id"]))
        if start and start <= at:
            restored.append((start, str(other["id"])))
    if len(found) > 1:
        raise KnowledgeError(f"{item['id']}: {len(found)} versions in force at {at}: {found}")
    if found:
        return found[0]
    if not restored:
        return None
    restored.sort()
    if len(restored) > 1 and restored[-1][0] == restored[-2][0]:
        raise KnowledgeError(f"{item['id']}: two versions start at {restored[-1][0]}")
    return restored[-1][1]


def correction_entries(
    ex: _Export, items: dict[str, dict[str, Any]], supersessions: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The corrections of the world, ordered by item and kind (empty when none was used)."""
    from enterprise_sim.worlds.knowledge import KnowledgeError

    artifacts_at: dict[str, list[str]] = {}
    for aid, n in ex.nodes.items():
        if n["type"] == "Artifact":
            path = ex.path_of(aid)
            if path is not None:
                artifacts_at.setdefault(path, []).append(aid)

    def artifact_of(path: str) -> str:
        """The one Artifact of an export path; none or several refuse (never a guess)."""
        found = artifacts_at.get(path, [])
        if len(found) != 1:
            raise KnowledgeError(f"{path}: {len(found)} artifacts for one used document")
        return found[0]

    authors: dict[str, list[str]] = {}
    for e in ex.edges:
        if e["type"] == "authored":
            authors.setdefault(e["dst"], []).append(e["src"])
    announced: dict[str, list[str]] = {}
    old_of: dict[str, str] = {}
    for e in supersessions:
        new_id = str(e["new"])
        if new_id in announced:  # two notices for one new version: refuse
            raise KnowledgeError(f"{new_id}: two supersession notices")
        announced[new_id] = list(e["announced_in"])
        old_of[new_id] = str(e["old"])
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
                    _true_at(items, item, at),
                )
            )
        nxt = items.get(str(item.get("superseded_by") or ""))
        if nxt is not None and nxt.get("valid_from"):
            noticed = old_of.get(str(nxt["id"]))
            if noticed is not None and noticed != item_id:  # a notice for another version
                raise KnowledgeError(f"{nxt['id']}: its notice supersedes {noticed}, not {item_id}")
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
                    "authors": sorted(authors.get(artifact_of(c["path"]), [])),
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
