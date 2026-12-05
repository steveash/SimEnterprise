"""The corrections layer refuses where it would otherwise pick a result silently.

The import check holds the same rules: a used document with no artifact or with
several, and supersession notices that are duplicated or name another version. The
version a retraction corrects to is the one believed then (facts.belief), never a
choice.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from enterprise_sim.worlds.correction_layer import correction_entries
from enterprise_sim.worlds.knowledge import KnowledgeError


def _item(n: int, value: str, start: str, end: str | None, **extra: Any) -> dict[str, Any]:
    return {
        "id": f"fact:p:budget@v{n}",
        "fact": "fact:p:budget",
        "version": n,
        "value": value,
        "valid_from": start,
        "valid_to": end,
        "superseded_by": None,
        "carriers": [
            {"path": "artifacts/a.md", "at": "2026-01-10", "stance": "current", "verbatim": True}
        ],
        **extra,
    }


def _export(paths: dict[str, list[str]]) -> Any:
    nodes = {a: {"type": "Artifact"} for ids in paths.values() for a in ids}
    where = {a: p for p, ids in paths.items() for a in ids}
    edges = [{"type": "authored", "src": "person:ada", "dst": a} for a in nodes]
    return SimpleNamespace(nodes=nodes, edges=edges, path_of=where.get)


def test_a_clean_retraction_corrects_to_the_one_version_in_force() -> None:
    items = {
        "fact:p:budget@v1": _item(
            1,
            "$100k",
            "2026-01-01T00:00:00",
            "2026-02-01T00:00:00",
            retracted_at="2026-01-20T00:00:00",
            retracted_in=[],
        ),
        "fact:p:budget@v2": _item(2, "$90k", "2026-01-15T00:00:00", None),
    }
    (entry,) = correction_entries(_export({"artifacts/a.md": ["artifact:a"]}), items, [])
    assert entry["corrected_to"] == "fact:p:budget@v2" and entry["users"] == ["person:ada"]


def test_a_retracted_current_version_corrects_to_the_one_before_it() -> None:
    # v2 is in force when it is retracted; v1's interval ended when v2 began
    items = {
        "fact:p:budget@v1": _item(1, "$100k", "2026-01-01T00:00:00", "2026-01-15T00:00:00"),
        "fact:p:budget@v2": _item(
            2,
            "$90k",
            "2026-01-15T00:00:00",
            None,
            retracted_at="2026-01-20T00:00:00",
            retracted_in=["artifacts/b.md"],
        ),
    }
    entries = correction_entries(_export({"artifacts/a.md": ["artifact:a"]}), items, [])
    (entry,) = [e for e in entries if e["item"] == "fact:p:budget@v2"]
    assert entry["corrected_to"] == "fact:p:budget@v1"
    assert entry["corrected_in"] == ["artifacts/b.md"]


def test_a_retraction_corrects_to_the_latest_version_believed_then() -> None:
    # v2 and v3 both started before v1's retraction: v3 is the one believed then
    items = {
        "fact:p:budget@v1": _item(
            1,
            "$100k",
            "2026-01-01T00:00:00",
            None,
            retracted_at="2026-01-20T00:00:00",
            retracted_in=[],
        ),
        "fact:p:budget@v2": _item(2, "$90k", "2026-01-15T00:00:00", None),
        "fact:p:budget@v3": _item(3, "$80k", "2026-01-16T00:00:00", None),
    }
    entries = correction_entries(_export({"artifacts/a.md": ["artifact:a"]}), items, [])
    (entry,) = [e for e in entries if e["item"] == "fact:p:budget@v1"]
    assert entry["corrected_to"] == "fact:p:budget@v3"


def test_a_retracted_version_is_never_the_correction() -> None:
    items = {
        "fact:p:budget@v1": _item(
            1,
            "$100k",
            "2026-01-01T00:00:00",
            None,
            retracted_at="2026-01-20T00:00:00",
            retracted_in=[],
        ),
        "fact:p:budget@v2": _item(
            2,
            "$90k",
            "2026-01-15T00:00:00",
            None,
            retracted_at="2026-01-18T00:00:00",
            retracted_in=[],
        ),
    }
    entries = correction_entries(_export({"artifacts/a.md": ["artifact:a"]}), items, [])
    by_item = {e["item"]: e for e in entries}
    assert by_item["fact:p:budget@v1"]["corrected_to"] is None  # v2 was retracted by then


@pytest.mark.parametrize("paths", [{}, {"artifacts/a.md": ["artifact:a", "artifact:b"]}])
def test_a_used_document_with_no_artifact_or_several_is_refused(
    paths: dict[str, list[str]],
) -> None:
    items = {
        "fact:p:budget@v1": _item(
            1,
            "$100k",
            "2026-01-01T00:00:00",
            None,
            retracted_at="2026-01-20T00:00:00",
            retracted_in=[],
        ),
    }
    with pytest.raises(KnowledgeError, match="artifacts for one used document"):
        correction_entries(_export(paths), items, [])


@pytest.mark.parametrize(
    "notices",
    [
        [{"old": "fact:p:budget@v1", "new": "fact:p:budget@v2", "announced_in": []}] * 2,
        [{"old": "fact:p:budget@v9", "new": "fact:p:budget@v2", "announced_in": []}],
    ],
)
def test_a_duplicated_or_mismatched_notice_is_refused(notices: list[dict[str, Any]]) -> None:
    items = {
        "fact:p:budget@v1": _item(
            1,
            "$100k",
            "2026-01-01T00:00:00",
            "2026-02-01T00:00:00",
            superseded_by="fact:p:budget@v2",
        ),
        "fact:p:budget@v2": _item(2, "$90k", "2026-02-01T00:00:00", None),
    }
    with pytest.raises(KnowledgeError, match="notice"):
        correction_entries(_export({"artifacts/a.md": ["artifact:a"]}), items, notices)
