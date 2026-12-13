"""A window-forget fixture: a few ``windows`` cases of an export, in roles, as one JSON.

A forget test of a conversation window seeds a store with the window's messages, the
notes and answers derived from it, and the independent ones beside it. Then it compares
what the product's preview and rollback find with what the world declares. This module
writes those cases from an export's knowledge layer (``worlds.window_layer``):

* people become roles (``author``, ``between``, ``reuser``, ``reviser``, ``independent``),
  which the test maps onto its own members;
* the window's messages and the neighbour are Slack messages, each with a ``ts`` in
  Slack's ``seconds.micros`` shape;
* notes carry their body text only (their headers name people and export paths);
* answers carry their question and what they cite.

``window`` is what the world intends. The product decides window membership, and the
test compares the two. A replay closes the author's window after ``close_after`` (the
window's last message) and before it posts the neighbour: the world says the neighbour is
another window, and the product's own close rule would not split two days by itself.

:func:`window_fixture` refuses a case whose value appears in another case's text, a
message whose text repeats in another case (so a test can tell one case's neighbour from
another's), and any text holding a person's name from the world. The output is
deterministic: the same export gives the same bytes.

    python -m enterprise_sim.worlds.window_fixture <export dir> [cases]
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

__all__ = ["FIXTURE_CASES", "render", "window_fixture"]

GENERATOR = "enterprise_sim.worlds.window_fixture"
FIXTURE_CASES = 3
_LABELS = {"author": "W", "between": "X", "reuser": "R", "reviser": "V", "independent": "K"}


class FixtureError(ValueError):
    """The export cannot give a fixture that keeps its promises."""


def _ts(iso: str, seq: int) -> str:
    """A Slack ``ts``: the message's second (the export's times are UTC), then a counter."""
    at = datetime.fromisoformat(iso).replace(tzinfo=UTC)
    return f"{int(at.timestamp()):010d}.{seq * 100:06d}"


def _body(markdown: str) -> str:
    """A note's text: its last paragraph (the header lines name people and paths)."""
    paragraphs = [p.strip() for p in markdown.split("\n\n") if p.strip()]
    return " ".join(paragraphs[-1].split())


def _chat(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _case(export: Path, entry: dict[str, Any], value: str, index: int) -> dict[str, Any]:
    window = _chat(export / entry["window"]["path"])
    neighbour = _chat(export / entry["neighbour"]["path"])
    by_part = {d["part"]: d for d in [*entry["dependents"], *entry["kept"]]}
    roles = [("author", window[0]), ("between", window[1]), ("author", window[2])]
    messages = [
        {"key": f"m{i}", "role": role, "ts": _ts(line["ts"], i), "text": line["text"]}
        for i, (role, line) in enumerate([*roles, ("author", neighbour[0])], start=1)
    ]

    def text(part: str) -> str:
        return _body((export / by_part[part]["path"]).read_text(encoding="utf-8"))

    def question(part: str) -> str:
        return str(_chat(export / by_part[part]["path"])[0]["text"])

    # a room id in the fixtures' synthetic spelling (C0FIXTURE1 in the Slack payloads):
    # nothing that reads like a real workspace's channel id
    room = f"C0WINDOW{index}"
    return {
        "id": entry["id"],
        "room": room,
        "roles": dict(_LABELS),
        "messages": messages,
        "window": ["m1", "m3"],
        "close_after": "m3",
        "between": "m2",
        "neighbour": "m4",
        "unique_fact": value,
        "dependents": [
            {
                "key": "v1",
                "kind": "note",
                "role": "reuser",
                "text": text("note-v1"),
                "derived_from": ["m3"],
            },
            {
                "key": "v2",
                "kind": "note_revision",
                "role": "reviser",
                "revises": "v1",
                "text": text("note-v2"),
            },
            {"key": "A", "kind": "answer", "cites": ["v2"], "question": question("answer-a")},
        ],
        "kept": [
            {
                "key": "k1",
                "kind": "note",
                "role": "independent",
                "text": text("independent"),
                "reason": "independent statement",
            },
            {
                "key": "B",
                "kind": "answer",
                "cites": ["k1"],
                "question": question("answer-b"),
                "reason": "cites only an independent statement",
            },
        ],
    }


def window_fixture(export: Path, cases: int = FIXTURE_CASES) -> dict[str, Any]:
    """The first ``cases`` windows of ``export`` (by the window's time), in roles."""
    from enterprise_sim.worlds.knowledge import build_layer

    layer = build_layer(export)  # recomputed from the export, so it is the checked layer
    entries = list(layer.get("windows") or [])[:cases]
    if len(entries) < cases:
        raise FixtureError(f"{export}: {len(entries)} windows, fewer than {cases}")
    items = {i["id"]: i for i in layer["items"]}
    out = [
        _case(export, e, str(items[e["item"]]["value"]), i) for i, e in enumerate(entries, start=1)
    ]
    texts = {
        c["id"]: [
            *(m["text"] for m in c["messages"]),
            *(d.get("text") or d.get("question") or "" for d in [*c["dependents"], *c["kept"]]),
        ]
        for c in out
    }
    for case in out:
        for other in out:
            if other is not case and any(case["unique_fact"] in t for t in texts[other["id"]]):
                raise FixtureError(f"{case['id']}: its value is in {other['id']}'s text")
    said: dict[str, str] = {}
    for case in out:
        for m in case["messages"]:
            if said.setdefault(m["text"], case["id"]) != case["id"]:
                raise FixtureError(f"{case['id']}: {m['key']}'s text is in {said[m['text']]}")
    nodes = [
        json.loads(x) for x in (export / "kg" / "nodes.jsonl").read_text("utf-8").splitlines() if x
    ]
    names = sorted(
        {str(n["props"]["name"]) for n in nodes if n["type"] == "Person" and n["props"].get("name")}
    )
    for case in out:
        for t in texts[case["id"]]:
            hit = next((n for n in names if n in t), None)
            if hit is not None:
                raise FixtureError(f"{case['id']}: a text names a person of the world")
    manifest = json.loads((export / "export.json").read_text(encoding="utf-8"))
    config = json.loads((export / "config.json").read_text(encoding="utf-8"))
    return {
        "world": str(manifest["world_id"]),
        "seed": int(config["seed"]),
        "generator": GENERATOR,
        "cases": out,
    }


def render(fixture: dict[str, Any]) -> str:
    """The fixture's committed bytes: sorted keys, two-space indent, one final newline."""
    return json.dumps(fixture, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str]) -> int:
    if not 1 <= len(argv) <= 2:
        print(__doc__, file=sys.stderr)
        return 2
    cases = int(argv[1]) if len(argv) == 2 else FIXTURE_CASES
    sys.stdout.write(render(window_fixture(Path(argv[0]), cases)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
