"""The knowledge layer's ``windows``: a Slack window and everything that depends on it.

There is one entry per ``WindowReuse`` gold node (``facts.window_reuse``), read from the
export:

* ``window``: the chat file, its channel, its author, the first and last message times,
  and the file's lines that are the author's (1-based). ``outside_window`` lists the
  other member's message between them, which belongs to no window of the author's;
* ``dependents``: every part derived only from the window. That is a part whose
  ``derived_from`` chain reaches the window: note v1, note v2 (``revises`` v1) and
  answer A, which cites v2. Each has its path, kind, author, time, its line for a chat
  part, and ``derived_from`` (the path it reuses);
* ``kept``: every other part that states the fact: the independent note and answer B,
  which cites it, with ``reason: independent``;
* ``neighbour``: the author's next window in the channel, which nothing depends on.

The entry refuses the layer unless:

* every statement of the fact (``asserts``) is one of the case's parts;
* the item's carriers are exactly the window, the dependents and the kept parts;
* the project's registry has no row of the fact;
* each part's text holds the value where it should (and the window's opening message,
  the message between and the neighbour do not);
* each derived part names its source as the entry declares.

So the declared dependents are the whole list a preview of the window must find.
:func:`window_entries` is the one function the layer and its check both call.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from enterprise_sim.worlds.knowledge import _Export

__all__ = ["window_entries"]


def _refuse(message: str) -> Exception:
    from enterprise_sim.worlds.knowledge import KnowledgeError

    return KnowledgeError(message)


def _chat(ex: _Export, path: str) -> list[dict[str, Any]]:
    return [json.loads(x) for x in ex.text(path).splitlines() if x.strip()]


def _reaches(part: str, derived_from: dict[str, str], root: str) -> bool:
    seen: set[str] = set()
    while part in derived_from and part not in seen:
        seen.add(part)
        part = derived_from[part]
    return part == root


def window_entries(ex: _Export, items: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Every planted window with its dependents, sorted by the window's time."""
    stated_by: dict[str, set[str]] = {}
    for edge in ex.by_type("asserts"):
        stated_by.setdefault(str(edge["dst"]), set()).add(str(edge["src"]))
    out = [
        _case(ex, node_id, node["props"], items, stated_by)
        for node_id, node in sorted(ex.nodes.items())
        if node["type"] == "WindowReuse"
    ]
    return sorted(out, key=lambda e: (e["window"]["from"], e["id"]))


def _case(
    ex: _Export,
    node_id: str,
    p: dict[str, Any],
    items: dict[str, dict[str, Any]],
    stated_by: dict[str, set[str]],
) -> dict[str, Any]:
    """One case's entry, checked against the export (see the module docstring)."""
    from enterprise_sim.worlds.knowledge import _item_id
    from enterprise_sim.worlds.slice import slice_name

    fact, people, at = str(p["fact"]), dict(p["people"]), dict(p["at"])
    derived_from: dict[str, str] = dict(p["derived_from"])
    item = _item_id(fact, 1)
    if item not in items:
        raise _refuse(f"{node_id}: its item {item} is not in the export")
    value = str(items[item]["value"])
    paths: dict[str, str] = {}
    for part, aid in dict(p["parts"]).items():
        path = ex.path_of(str(aid))
        if path is None:
            raise _refuse(f"{node_id}: its {part} is not in the export")
        paths[part] = path

    def name(role: str) -> str:
        return str(ex.nodes.get(people[role], {}).get("props", {}).get("name", people[role]))

    def says(text: str, part: str) -> None:
        if value not in text:
            raise _refuse(f"{paths[part]}: does not state {item}'s value")

    def silent(text: str, part: str) -> None:
        if value in text:
            raise _refuse(f"{paths[part]}: states {item}'s value where it must not")

    # the window: the author's two messages, another member's between them
    window = _chat(ex, paths["window"])
    if [x["user"] for x in window] != [name("author"), name("between"), name("author")]:
        raise _refuse(f"{paths['window']}: its posters are not the declared ones")
    silent(window[0]["text"], "window")
    silent(window[1]["text"], "window")
    says(window[2]["text"], "window")
    # the notes: v1 names the window's message, v2 revises v1
    v1, v2 = ex.text(paths["note-v1"]), ex.text(paths["note-v2"])
    says(v1, "note-v1")
    says(v2, "note-v2")
    if f"at {window[2]['ts']}" not in v1 or f"Revises: {paths['note-v1']}" not in v2:
        raise _refuse(f"{node_id}: a note does not name its source")
    # the independent note names no source; each answer cites its own
    independent = ex.text(paths["independent"])
    says(independent, "independent")
    if "Source:" in independent or "Revises:" in independent:
        raise _refuse(f"{paths['independent']}: an independent note names a source")
    for part, cited in (("answer-a", "note-v2"), ("answer-b", "independent")):
        lines = _chat(ex, paths[part])
        if [x["user"] for x in lines] != [name("asker"), name("answerer")]:
            raise _refuse(f"{paths[part]}: its posters are not the declared ones")
        silent(lines[0]["text"], part)
        says(lines[1]["text"], part)
        if f"Source: {paths[cited]}" not in lines[1]["text"]:
            raise _refuse(f"{paths[part]}: does not cite {paths[cited]}")
    neighbour = _chat(ex, paths["neighbour"])
    if [x["user"] for x in neighbour] != [name("author")]:
        raise _refuse(f"{paths['neighbour']}: is not the author's own window")
    silent(neighbour[0]["text"], "neighbour")
    # complete: nothing else states the fact, and the registry has no row of it
    stating = {part for part in paths if part != "neighbour"}
    parts = {str(aid): part for part, aid in dict(p["parts"]).items()}
    if {parts.get(src, src) for src in stated_by.get(fact, set())} != stating:
        others = sorted(stated_by.get(fact, set()) - set(parts))
        raise _refuse(f"{node_id}: {fact} is stated outside its case: {others}")
    if sorted(c["path"] for c in items[item]["carriers"]) != sorted(
        paths[part] for part in stating
    ):
        raise _refuse(f"{node_id}: the carriers of {item} are not its case's parts")
    table = f"registry/{slice_name(str(items[item]['subject']['id']))}.csv"
    if table in ex.files and any(
        row.split(",", 1)[0] == items[item]["attribute"] for row in ex.text(table).splitlines()[1:]
    ):
        raise _refuse(f"{node_id}: {table} records {fact}, which only its case states")

    note_author = {"note-v1": "reuser", "note-v2": "reviser", "independent": "independent"}

    def entry(part: str) -> dict[str, Any]:
        kind = "answer" if part.startswith("answer") else "note"
        row: dict[str, Any] = {"part": part, "path": paths[part], "kind": kind}
        if kind == "note":
            row["version"] = int(part[-1]) if part.startswith("note-v") else 1
            row["author"] = people[note_author[part]]
            row["at"] = str(at[part])[:19]
        else:
            row["line"], row["author"] = 2, people["answerer"]
            row["at"] = str(_chat(ex, paths[part])[1]["ts"])
        if part in derived_from:
            row["derived_from"] = paths[derived_from[part]]
        return row

    dependents = [
        entry(x) for x in stating if x != "window" and _reaches(x, derived_from, "window")
    ]
    kept = [
        {**entry(x), "reason": "independent"}
        for x in stating
        if x != "window" and not _reaches(x, derived_from, "window")
    ]
    return {
        "id": node_id,
        "fact": fact,
        "item": item,
        "window": {
            "path": paths["window"],
            "channel": window[0]["channel"],
            "author": people["author"],
            "from": window[0]["ts"],
            "to": window[2]["ts"],
            "lines": [1, 3],
        },
        "outside_window": [{"path": paths["window"], "line": 2, "author": people["between"]}],
        "dependents": sorted(dependents, key=lambda r: (r["at"], r["path"])),
        "kept": sorted(kept, key=lambda r: (r["at"], r["path"])),
        "neighbour": {
            "path": paths["neighbour"],
            "author": people["author"],
            "at": neighbour[0]["ts"],
        },
    }
