"""Every exported file that states a fact version's value, by provenance (``items[].statements``).

A carrier is a document stating a version as true at its date. Other files state a
version's value too:
- a stale document (stating a superseded version as current);
- the next version's update document (stating the old value as old);
- a retraction (stating the retracted value, and the true one);
- the project's registry (every version) and trail rows (a document's statements).
A set that asks who could know a value by a time needs all of them. They come from how
the files were written, never from matching text: the ``asserts`` edges (with the
events' statements), the registry and trail rows as written, and ``duplicate_of``.

Each statement is ``{path, at, kind}``. ``at`` is a full time: a document's
``created_at``, or a table row's own timestamp cell (``valid_from``, ``logged_at``).
:func:`statement_entries` is the one function the layer and its check both call.
"""

from __future__ import annotations

import csv
import io
from typing import TYPE_CHECKING, Any

from enterprise_sim.facts import belief

if TYPE_CHECKING:
    from enterprise_sim.worlds.knowledge import _Export

__all__ = ["STATEMENTS_COMPLETE", "statement_entries"]

#: Written beside the statements by this exporter, whose census
#: (``tests/test_statements.py``) holds them complete by provenance.
STATEMENTS_COMPLETE = True


def _rows(ex: _Export, path: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(ex.text(path))))


def statement_entries(
    ex: _Export, items: dict[str, dict[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    """Item id -> its statements, each list sorted by (at, path, kind)."""
    from enterprise_sim.worlds.knowledge import KnowledgeError, _item_id
    from enterprise_sim.worlds.slice import slice_name

    out: dict[str, set[tuple[str, str, str]]] = {i: set() for i in items}

    def add(item: str, path: str, at: str, kind: str) -> None:
        if item not in out:
            raise KnowledgeError(f"{path}: a statement of {item}, which is no item")
        out[item].add((path, at, kind))

    copies = {e["src"] for e in ex.edges if e["type"] == "duplicate_of"}
    # the version a retraction names ("was never B"): its fact's retracted item. Taken
    # from the fact, never from the document's path, so a near-copy of a retraction
    # (its own path, in no item's retracted_in) states B too
    retracted_of: dict[str, list[str]] = {}
    for item in items.values():
        if item.get("retracted_at"):
            retracted_of.setdefault(str(item["fact"]), []).append(str(item["id"]))
    by_fact: dict[str, list[dict[str, Any]]] = {}
    for item in items.values():
        by_fact.setdefault(str(item["fact"]), []).append(item)
    chains = {fact: belief.from_props(fact_items) for fact, fact_items in by_fact.items()}
    # what a document states, per fact: from its asserts edge (stance and versions)
    states: dict[str, list[tuple[str, str]]] = {}  # artifact id -> [(item, kind)]
    for e in ex.edges:
        if e["type"] != "asserts":
            continue
        aid, fact, p = e["src"], e["dst"], e["props"]
        stance, stated = p.get("stance"), p.get("stated_version")
        found: list[tuple[str, str]] = []
        if stated is not None:
            stated_item = _item_id(fact, int(stated))
            if stance in ("current", "update", "hedged"):
                found.append((stated_item, "carrier"))
            elif stance == "stale":
                found.append((stated_item, "stale"))
            elif stance == "retraction":
                found.append((stated_item, "retraction"))
            # the old value an update names: the version its change replaced (after a
            # retraction, the restored one; facts.belief), never the previous number;
            # a later-retracted change's announcement names its old value too
            if stance == "update":
                chain = chains.get(str(fact), [])
                this = next((v for v in chain if v.number == int(stated)), None)
                replaced = None if this is None else belief.predecessor(chain, this)
                if replaced is not None:
                    found.append((_item_id(fact, replaced.number), "update_old"))
        if stance == "retraction":  # "was never X": the retracted version is named too
            found += [(i, "retraction") for i in retracted_of.get(str(fact), [])]
        if aid in copies:
            found = [(i, "near_copy") for i, _ in found]
        states.setdefault(aid, []).extend(found)
    for e in ex.edges:  # a near-copy repeats its original's statements
        if e["type"] == "duplicate_of" and e["src"] not in states:
            states[e["src"]] = [(i, "near_copy") for i, _ in states.get(e["dst"], [])]
    for aid, found in states.items():
        path = ex.path_of(aid)
        if path is None:
            continue
        # whole seconds: truncating only moves a time earlier, which over-counts (safe)
        at = str(ex.nodes[aid].get("created_at") or "")[:19]
        for target, kind in found:
            add(target, path, at, kind)
    # the registry: one row per version of the slice's project, dated by valid_from
    by_slice: dict[str, list[dict[str, Any]]] = {}
    for item in items.values():
        by_slice.setdefault(slice_name(str(item["subject"]["id"])), []).append(item)
    tables = {str(t["path"]) for t in ex.manifest.get("tables", ())}
    for path in sorted(t for t in tables if t.startswith("registry/")):
        stem = path.removeprefix("registry/").removesuffix(".csv")
        for row in _rows(ex, path):
            match = [
                i
                for i in by_slice.get(stem, [])
                if i["attribute"] == row["attribute"] and str(i["version"]) == row["version"]
            ]
            if len(match) != 1:
                raise KnowledgeError(f"{path}: a registry row of no single item: {row}")
            add(str(match[0]["id"]), path, row["valid_from"], "registry_row")
    # the trails: one row per statement of a document, dated by logged_at
    by_path: dict[str, str] = {}
    for aid, n in ex.nodes.items():
        if n["type"] == "Artifact" and ex.path_of(aid) is not None:
            by_path[str(ex.path_of(aid))] = aid
    statements_of: dict[str, dict[str, str]] = {}  # artifact -> statement text -> fact
    import json

    events_file = ex.dir / "kg" / "events.jsonl"
    events = [json.loads(x) for x in events_file.read_text("utf-8").splitlines() if x]
    event_facts = {str(ev["id"]): (ev.get("payload") or {}).get("facts") or [] for ev in events}
    for aid, n in ex.nodes.items():
        if n["type"] == "Artifact":
            for f in event_facts.get(str(n["props"].get("event")), []):
                statements_of.setdefault(aid, {})[str(f["statement"]).replace(",", ";")] = str(
                    f["fact"]
                )
    for path in sorted(t for t in tables if t.startswith("trails/")):
        for row in _rows(ex, path):
            aid = by_path.get(row["document"])
            fact = statements_of.get(aid or "", {}).get(row["summary"])
            if aid is None or fact is None:
                raise KnowledgeError(f"{path}: a trail row of no statement: {row['document']}")
            for target, _kind in states.get(aid, []):
                if target.startswith(f"{fact}@"):
                    add(target, path, row["logged_at"], "trail_row")
    return {
        i: [
            {"path": p, "at": a, "kind": k}
            for p, a, k in sorted(v, key=lambda x: (x[1], x[0], x[2]))
        ]
        for i, v in out.items()
    }
