"""The knowledge layer's ``thread_facts``: a deciding fact stated in a reply by a second author.

There is one entry per ``ThreadFact`` gold node (``facts.thread_facts``), read from the
export:

* ``item``: the item the reply states, and ``fact``;
* ``author``: who stated it, the member who wrote the reply (not the thread's starter);
* ``thread``: the chat file, its channel, its root time and ``started_by``, the member who
  asked;
* ``reply``: the reply's time, its line in the file (1 is the root) and its text, as the
  export holds it;
* ``posters``: each line's poster in order. The starter posts first and last, so neither
  the thread's starter nor its last poster is the fact's author.

The entry refuses the layer unless:

* the reply is the only artifact with an ``asserts`` edge to the fact (any stance);
* the item's one carrier is the thread;
* no registry table records the item (the held fact's row is left out, see
  ``worlds.slice.project_registry``);
* each line's poster is the person the node names.

So a declared thread fact is attributable to one author in one message.
:func:`thread_fact_entries` is the one function the layer and its check both call.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from enterprise_sim.worlds.knowledge import _Export

__all__ = ["thread_fact_entries"]


def _refuse(message: str) -> Exception:
    from enterprise_sim.worlds.knowledge import KnowledgeError

    return KnowledgeError(message)


def _found(ex: _Export, path: str, text: str) -> str:
    """``text`` as the export holds it, with loose whitespace (the export's name guard
    may widen a space); refuses when it is not there."""
    pattern = r"\s+".join(re.escape(word) for word in text.split())
    match = re.search(pattern, ex.text(path))
    if match is None:
        raise _refuse(f"{path}: a thread fact's message is not in the file: {text!r}")
    return match.group(0)


def thread_fact_entries(ex: _Export, items: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Every planted thread fact, sorted by its reply's time."""
    from enterprise_sim.worlds.knowledge import _item_id
    from enterprise_sim.worlds.slice import slice_name

    stated_by: dict[str, set[str]] = {}
    for edge in ex.by_type("asserts"):
        stated_by.setdefault(str(edge["dst"]), set()).add(str(edge["src"]))
    out: list[dict[str, Any]] = []
    for node_id, node in sorted(ex.nodes.items()):
        if node["type"] != "ThreadFact":
            continue
        p = node["props"]
        fact, thread = str(p["fact"]), str(p["thread"])
        item = _item_id(fact, 1)
        path = ex.path_of(thread)
        if path is None or item not in items:
            raise _refuse(f"{node_id}: its thread or its item {item} is not in the export")
        if stated_by.get(fact) != {thread}:
            others = sorted(stated_by.get(fact, set()) - {thread})
            raise _refuse(f"{node_id}: {fact} is stated outside its thread: {others}")
        # the project's registry has no row of the fact at all (any version, any value)
        table = f"registry/{slice_name(str(items[item]['subject']['id']))}.csv"
        attribute = str(items[item]["attribute"])
        if table in ex.files and any(
            row.split(",", 1)[0] == attribute for row in ex.text(table).splitlines()[1:]
        ):
            raise _refuse(f"{node_id}: {table} records {fact}, which only its thread states")
        if [c["path"] for c in items[item]["carriers"]] != [path]:
            raise _refuse(f"{node_id}: the carriers of {item} are not its thread alone")
        lines = [json.loads(x) for x in ex.text(path).splitlines() if x.strip()]
        people = [str(p["asker"]), str(p["answerer"]), str(p["asker"])]
        texts = [str(p["question_text"]), str(p["reply_text"]), str(p["thanks_text"])]
        if len(lines) != len(people):
            raise _refuse(f"{path}: a thread-fact file holds {len(lines)} lines, not 3")
        root = str(lines[0]["ts"])
        for line, person, text in zip(lines, people, texts, strict=True):
            name = ex.nodes.get(person, {}).get("props", {}).get("name", person)
            if line["user"] != name or line["thread"] != root:
                raise _refuse(f"{path}: line {line['ts']} is not {person}'s in thread {root}")
            _found(ex, path, text)
        if str(items[item]["value"]) not in str(lines[1]["text"]):
            raise _refuse(f"{path}: the reply does not state the value of {item}")
        out.append(
            {
                "id": node_id,
                "fact": fact,
                "item": item,
                "author": p["answerer"],
                "thread": {
                    "path": path,
                    "channel": lines[0]["channel"],
                    "ts": root,
                    "started_by": p["asker"],
                },
                "reply": {
                    "ts": lines[1]["ts"],
                    "line": 2,
                    "text": _found(ex, path, str(p["reply_text"])),
                },
                "posters": people,
            }
        )
    return sorted(out, key=lambda e: (e["reply"]["ts"], e["id"]))
