"""``[thread_facts]``: a deciding fact stated only in a second member's reply in a thread.

The example world ``slack-thread-decisions.toml`` is built from its seed. In each planted
thread one member asks a fact's question, a second member answers it, and the starter
thanks them. The answer is the only artifact that states the fact, and the project's
registry has no row of it. The knowledge layer's ``thread_facts`` names the fact's
author, thread and reply, and refuses a held fact that anything else states. Rebuilt,
the world is byte-identical.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from enterprise_sim.assembly.runner import canonical_config
from enterprise_sim.cli import main
from enterprise_sim.core.config import load_config
from enterprise_sim.exporters.text_export import export_world
from enterprise_sim.worlds.knowledge import KNOWLEDGE_FILE, KnowledgeError, build_layer, check_layer
from enterprise_sim.worlds.slice import slice_name

_CONFIG = (
    Path(__file__).resolve().parents[1] / "examples" / "worlds" / "slack-thread-decisions.toml"
)
_GOLD = ("kg/", "evals/", "knowledge/", "export.json", "config.json")


def _build(root: Path) -> Path:
    root.mkdir(parents=True)
    assert main(["world", "create", str(_CONFIG), "--worlds-root", str(root / "w")]) == 0
    (world,) = list((root / "w").iterdir())
    return export_world(world, root / "out", with_knowledge=True).directory


@pytest.fixture(scope="module")
def export(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _build(tmp_path_factory.mktemp("threads") / "a")


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]


def _layer(export: Path) -> dict[str, Any]:
    return dict(json.loads((export / KNOWLEDGE_FILE).read_text(encoding="utf-8")))


def test_every_thread_fact_names_its_author_thread_and_reply(export: Path) -> None:
    layer = _layer(export)
    entries = layer["thread_facts"]
    assert layer["counts"]["thread_facts"] == len(entries) == 8
    items = {i["id"]: i for i in layer["items"]}
    names = {n["id"]: n["props"].get("name") for n in _jsonl(export / "kg" / "nodes.jsonl")}
    for e in entries:
        lines = _jsonl(export / e["thread"]["path"])
        assert [line["user"] for line in lines] == [names[p] for p in e["posters"]]
        starter, author = e["thread"]["started_by"], e["author"]
        assert e["posters"] == [starter, author, starter]  # first and last are not the author
        assert all(line["thread"] == e["thread"]["ts"] == lines[0]["ts"] for line in lines)
        reply = lines[e["reply"]["line"] - 1]
        assert reply["user"] == names[author] and reply["ts"] == e["reply"]["ts"]
        assert reply["text"] == e["reply"]["text"]
        assert items[e["item"]]["value"] in reply["text"]
        assert all(items[e["item"]]["value"] not in x["text"] for x in (lines[0], lines[2]))
        assert reply["channel"] == e["thread"]["channel"]
    # no one person answers every thread, and starters answer other threads too
    assert len({e["author"] for e in entries}) == len(entries)
    assert {e["thread"]["started_by"] for e in entries} & {e["author"] for e in entries}


def test_the_reply_is_the_only_thing_that_states_the_fact(export: Path) -> None:
    layer = _layer(export)
    items = {i["id"]: i for i in layer["items"]}
    edges = _jsonl(export / "kg" / "edges.jsonl")
    corpus = [
        p
        for p in sorted(export.rglob("*"))
        if p.is_file() and not str(p.relative_to(export)).startswith(_GOLD)
    ]
    assert any(str(p.relative_to(export)).startswith("registry/") for p in corpus)
    for e in layer["thread_facts"]:
        item = items[e["item"]]
        stated = {x["src"] for x in edges if x["type"] == "asserts" and x["dst"] == e["fact"]}
        assert stated == {f"artifact:thread-fact:{e['fact'].split(':', 1)[-1]}"}
        assert [c["path"] for c in item["carriers"]] == [e["thread"]["path"]]
        assert not [m for m in layer["misleading"] if m["fact"] == e["fact"]]
        registry = export / f"registry/{slice_name(item['subject']['id'])}.csv"
        rows = registry.read_text(encoding="utf-8").splitlines()[1:]
        assert rows and not [r for r in rows if r.split(",")[0] == item["attribute"]]
        # no other file a reader sees has the value beside the subject's name
        for path in corpus:
            if str(path.relative_to(export)) == e["thread"]["path"]:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            assert not (item["value"] in text and item["subject"]["name"] in text), path


def _copy(export: Path, tmp: Path) -> Path:
    out = tmp / "copy"
    shutil.copytree(export, out)
    return out


def test_a_held_fact_stated_by_another_artifact_refuses_the_layer(
    export: Path, tmp_path: Path
) -> None:
    copy = _copy(export, tmp_path)
    entry = _layer(copy)["thread_facts"][0]
    edges = _jsonl(copy / "kg" / "edges.jsonl")
    other = next(
        x["src"]
        for x in edges
        if x["type"] == "asserts" and not x["src"].startswith("artifact:thread-fact:")
    )
    edges.append(
        {
            "created_at": "2026-03-02T10:00:00",
            "dst": entry["fact"],
            "id": f"edge:asserts:{other}->{entry['fact']}@v1",
            "props": {"stance": "current", "stated_version": 1, "true_version": 1},
            "src": other,
            "type": "asserts",
        }
    )
    body = "".join(json.dumps(x, sort_keys=True) + "\n" for x in edges)
    (copy / "kg" / "edges.jsonl").write_text(body, encoding="utf-8")
    with pytest.raises(KnowledgeError, match="stated outside its thread"):
        build_layer(copy)


def test_a_registry_row_of_a_held_fact_refuses_the_layer(export: Path, tmp_path: Path) -> None:
    copy = _copy(export, tmp_path)
    layer = _layer(copy)
    entry = layer["thread_facts"][0]
    item = next(i for i in layer["items"] if i["id"] == entry["item"])
    registry = copy / f"registry/{slice_name(item['subject']['id'])}.csv"
    row = f"{item['attribute']},1,{item['value']},{item['value']},2026-02-02T09:00:00Z,\n"
    registry.write_text(registry.read_text(encoding="utf-8") + row, encoding="utf-8")
    with pytest.raises(KnowledgeError, match="only its thread states"):
        build_layer(copy)


def test_the_layer_checks_and_refuses_an_edited_author(export: Path) -> None:
    layer = _layer(export)
    assert check_layer(export, layer) == []
    edited = json.loads(json.dumps(layer))
    edited["thread_facts"][0]["author"] = edited["thread_facts"][0]["thread"]["started_by"]
    assert any("thread_facts" in p for p in check_layer(export, edited))


def test_the_world_rebuilds_byte_identically(export: Path, tmp_path: Path) -> None:
    again = _build(tmp_path / "b")

    def digests(root: Path) -> dict[str, str]:
        return {
            str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*"))
            if p.is_file()
        }

    assert digests(again) == digests(export)


def test_the_section_at_its_default_is_not_in_the_stored_config() -> None:
    pilot = load_config(_CONFIG.parent / "pilot-slack-team.toml")
    assert "thread_facts" not in canonical_config(pilot)
    assert canonical_config(load_config(_CONFIG))["thread_facts"] == {"count": 8}
