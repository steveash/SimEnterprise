"""The knowledge layer's ``contradictions``: a channel message against a committed spec.

One entry per ``Contradiction`` gold node (``facts.contradiction``), read from the export:

* ``spec``: the ADR (its path, the sha of the commit that holds it, its time, the item it
  states, and the rule the message breaks, as the exported text holds it);
* ``message``: the member's channel message (path, time, author, text);
* ``class``: what a comparison of the two ends in when the message is posted, as a
  claim comparison names it (``direct_conflict`` or ``overlap_unresolved``);
* ``resolution``: the owner's answer (``message_mistaken``, ``update_spec`` or
  ``intentionally_distinct``), who gave it, when, and the reply's path. For
  ``update_spec`` also the new item and the superseding ADR (path, commit, time);
* ``recipients``: who a contradiction is shown to: the project owner.

Every span is found in its exported file, with whitespace matched loosely (the export's
name guard may widen a space). A span that is not there refuses the layer, so a declared
contradiction always points at text that says it. :func:`contradiction_entries` is the
one function the layer and its check both call.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from enterprise_sim.worlds.knowledge import _Export

__all__ = ["contradiction_entries"]


def _found(ex: _Export, path: str, text: str) -> str:
    """``text`` as the exported file at ``path`` holds it; refuses when it is not there."""
    from enterprise_sim.worlds.knowledge import KnowledgeError

    pattern = r"\s+".join(re.escape(word) for word in text.split())
    match = re.search(pattern, ex.text(path))
    if match is None:
        raise KnowledgeError(f"{path}: the contradiction's span is not in the file: {text!r}")
    return match.group(0)


def _line_text(ex: _Export, path: str) -> dict[str, Any]:
    """The one message of a chat file written for a contradiction."""
    import json

    from enterprise_sim.worlds.knowledge import KnowledgeError

    lines = [x for x in ex.text(path).splitlines() if x.strip()]
    if len(lines) != 1:
        raise KnowledgeError(f"{path}: a contradiction message file holds {len(lines)} lines")
    return dict(json.loads(lines[0]))


def contradiction_entries(ex: _Export, items: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Every planted contradiction, sorted by its message's time."""
    from enterprise_sim.assembly.spec_repo import commit_sha, initial_commit_at
    from enterprise_sim.worlds.knowledge import KnowledgeError, _item_id

    out: list[dict[str, Any]] = []
    for node_id, node in sorted(ex.nodes.items()):
        if node["type"] != "Contradiction":
            continue
        p = node["props"]
        fact, project = str(p["fact"]), str(p["project"])
        item = _item_id(fact, 1)
        if item not in items:
            raise KnowledgeError(f"{node_id}: its ADR's item {item} is no item")
        prefix = f"artifact:specs:{project.split(':', 1)[-1]}"
        adr_path = ex.path_of(f"{prefix}:adr:{int(p['adr']):04d}")
        message_path, reply_path = ex.path_of(str(p["message"])), ex.path_of(str(p["reply"]))
        if adr_path is None or message_path is None or reply_path is None:
            raise KnowledgeError(f"{node_id}: a file of the pair is not in the export")
        start = initial_commit_at(datetime.fromisoformat(str(ex.window["start"])))
        _line_text(ex, message_path), _line_text(ex, reply_path)  # one message each
        _found(ex, reply_path, str(p["reply_text"]))
        decided = p["rejected"] if p["answer"] == "update_spec" else p["value"]
        _found(ex, reply_path, str(decided))  # the reply states the value it decides on
        resolution: dict[str, Any] = {
            "answer": p["answer"],
            "by": p["owner"],
            "at": str(p["reply_at"])[:19],
            "path": reply_path,
        }
        if p["answer"] == "update_spec":
            new = int(p["revision"])
            revised_at = datetime.fromisoformat(str(p["revised_at"]))
            revision_path = ex.path_of(f"{prefix}:adr:{new:04d}")
            new_item = _item_id(fact, int(p["new_version"]))
            if revision_path is None or new_item not in items:
                raise KnowledgeError(f"{node_id}: its superseding ADR or new item is missing")
            resolution["new_item"] = new_item
            resolution["spec_revision"] = {
                "path": revision_path,
                "commit": commit_sha(
                    project, f"ADR-{new:04d}: supersede ADR-{int(p['adr']):04d}", revised_at
                ),
                "at": revised_at.isoformat()[:19],
            }
        out.append(
            {
                "id": node_id,
                "fact": fact,
                "spec": {
                    "path": adr_path,
                    "commit": commit_sha(project, "Record the accepted ADRs", start),
                    "at": start.isoformat()[:19],
                    "item": item,
                    "span": _found(ex, adr_path, str(p["rule"])),
                },
                "message": {
                    "path": message_path,
                    "at": str(p["at"])[:19],
                    "author": p["author"],
                    "span": _found(ex, message_path, str(p["message_text"])),
                },
                "class": p["class"],
                "resolution": resolution,
                "recipients": [p["owner"]],
            }
        )
    return sorted(out, key=lambda e: (e["message"]["at"], e["id"]))
