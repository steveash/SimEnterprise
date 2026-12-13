"""``[window_reuse]``: a Slack window reused in a note, its later version and a sourced answer.

The example world ``slack-window-reuse.toml`` is built from its seed. In each case:

* an author's window holds two messages, with another member's message between them;
* note v1 reuses the window's fact, note v2 revises v1, and answer A cites v2: the
  dependents, derived only from the window;
* an independent note states the same value, and answer B cites it: kept;
* the author's next window is the untouched neighbour.

The knowledge layer's ``windows`` declares all of it and refuses a fact stated anywhere
else. The fixture in ``examples/fixtures/window-forget-world.json`` is what
``worlds.window_fixture`` writes from this world.
"""

from __future__ import annotations

import hashlib
import json
import re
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
from enterprise_sim.worlds.window_fixture import render, window_fixture

_ROOT = Path(__file__).resolve().parents[1] / "examples"
_CONFIG = _ROOT / "worlds" / "slack-window-reuse.toml"
_FIXTURE = _ROOT / "fixtures" / "window-forget-world.json"
_GOLD = ("kg/", "evals/", "knowledge/", "export.json", "config.json")


def _build(root: Path) -> Path:
    root.mkdir(parents=True)
    assert main(["world", "create", str(_CONFIG), "--worlds-root", str(root / "w")]) == 0
    (world,) = list((root / "w").iterdir())
    return export_world(world, root / "out", with_knowledge=True).directory


@pytest.fixture(scope="module")
def export(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _build(tmp_path_factory.mktemp("windows") / "a")


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]


def _layer(export: Path) -> dict[str, Any]:
    return dict(json.loads((export / KNOWLEDGE_FILE).read_text(encoding="utf-8")))


def test_every_window_declares_its_dependents_and_what_is_kept(export: Path) -> None:
    layer = _layer(export)
    entries = layer["windows"]
    assert layer["counts"]["windows"] == len(entries) == 6
    names = {n["id"]: n["props"].get("name") for n in _jsonl(export / "kg" / "nodes.jsonl")}
    for e in entries:
        lines = _jsonl(export / e["window"]["path"])
        author, between = e["window"]["author"], e["outside_window"][0]["author"]
        assert [x["user"] for x in lines] == [names[author], names[between], names[author]]
        assert (e["window"]["from"], e["window"]["to"]) == (lines[0]["ts"], lines[2]["ts"])
        assert [d["part"] for d in e["dependents"]] == ["note-v1", "note-v2", "answer-a"]
        assert [k["part"] for k in e["kept"]] == ["independent", "answer-b"]
        chain = {d["part"]: d.get("derived_from") for d in e["dependents"]}
        paths = {d["part"]: d["path"] for d in e["dependents"]}
        assert chain == {
            "note-v1": e["window"]["path"],
            "note-v2": paths["note-v1"],
            "answer-a": paths["note-v2"],
        }
        kept = {k["part"]: k for k in e["kept"]}
        assert "derived_from" not in kept["independent"]
        assert kept["answer-b"]["derived_from"] == kept["independent"]["path"]
        assert all(k["reason"] == "independent" for k in e["kept"])
        neighbour = _jsonl(export / e["neighbour"]["path"])
        assert [x["user"] for x in neighbour] == [names[author]]
        assert neighbour[0]["ts"] > e["window"]["to"]
        # five different people write the window, the two notes and the independent note
        people = {author, between, e["dependents"][0]["author"], e["dependents"][1]["author"]}
        assert len(people | {kept["independent"]["author"]}) == 5


def test_nothing_outside_a_case_states_its_fact(export: Path) -> None:
    layer = _layer(export)
    items = {i["id"]: i for i in layer["items"]}
    edges = _jsonl(export / "kg" / "edges.jsonl")
    corpus = [
        p
        for p in sorted(export.rglob("*"))
        if p.is_file() and not str(p.relative_to(export)).startswith(_GOLD)
    ]
    values = [items[e["item"]]["value"] for e in layer["windows"]]
    assert len(set(values)) == len(values)
    for e in layer["windows"]:
        item = items[e["item"]]
        parts = {e["window"]["path"], *(d["path"] for d in [*e["dependents"], *e["kept"]])}
        stated = {x["src"] for x in edges if x["type"] == "asserts" and x["dst"] == e["fact"]}
        assert len(stated) == len(parts) == 6
        assert {c["path"] for c in item["carriers"]} == parts
        assert not [m for m in layer["misleading"] if m["fact"] == e["fact"]]
        registry = export / f"registry/{slice_name(item['subject']['id'])}.csv"
        rows = registry.read_text(encoding="utf-8").splitlines()[1:]
        assert not [r for r in rows if r.split(",")[0] == item["attribute"]]
        for path in corpus:
            if str(path.relative_to(export)) in parts:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            assert not (item["value"] in text and item["subject"]["name"] in text), path


def _copy(export: Path, tmp: Path) -> Path:
    out = tmp / "copy"
    shutil.copytree(export, out)
    return out


def test_a_fact_stated_outside_its_case_refuses_the_layer(export: Path, tmp_path: Path) -> None:
    copy = _copy(export, tmp_path)
    entry = _layer(copy)["windows"][0]
    edges = _jsonl(copy / "kg" / "edges.jsonl")
    other = next(
        x["src"]
        for x in edges
        if x["type"] == "asserts" and not x["src"].startswith("artifact:window-reuse:")
    )
    edges.append(
        {
            "created_at": "2026-04-02T10:00:00",
            "dst": entry["fact"],
            "id": f"edge:asserts:{other}->{entry['fact']}@v1",
            "props": {"stance": "current", "stated_version": 1, "true_version": 1},
            "src": other,
            "type": "asserts",
        }
    )
    body = "".join(json.dumps(x, sort_keys=True) + "\n" for x in edges)
    (copy / "kg" / "edges.jsonl").write_text(body, encoding="utf-8")
    with pytest.raises(KnowledgeError, match="stated outside its case"):
        build_layer(copy)


def test_an_independent_note_that_names_a_source_refuses_the_layer(
    export: Path, tmp_path: Path
) -> None:
    """The other direction: a kept note that is derived after all is never declared kept."""
    copy = _copy(export, tmp_path)
    entry = _layer(copy)["windows"][0]
    path = copy / entry["kept"][0]["path"]
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("\n\n", f"\n- Source: {entry['window']['path']}\n\n", 1), "utf-8")
    with pytest.raises(KnowledgeError, match="independent note names a source"):
        build_layer(copy)


def test_the_layer_checks_and_refuses_a_dropped_dependent(export: Path) -> None:
    layer = _layer(export)
    assert check_layer(export, layer) == []
    edited = json.loads(json.dumps(layer))
    edited["windows"][0]["dependents"].pop()
    assert any("windows" in p for p in check_layer(export, edited))


def test_the_committed_fixture_is_what_the_world_generates(export: Path) -> None:
    fixture = window_fixture(export)
    assert render(fixture) == _FIXTURE.read_text(encoding="utf-8")
    assert fixture["world"] == export.name and fixture["seed"] == 331
    layer = _layer(export)
    for case, entry in zip(fixture["cases"], layer["windows"], strict=False):
        assert case["id"] == entry["id"]
        assert [m["key"] for m in case["messages"]] == ["m1", "m2", "m3", "m4"]
        assert all(re.fullmatch(r"\d{10}\.\d{6}", m["ts"]) for m in case["messages"])
        assert [m["ts"] for m in case["messages"]] == sorted(m["ts"] for m in case["messages"])
        assert re.fullmatch(r"C0WINDOW[0-9]+", case["room"])  # synthetic, never a real id
        assert [d["key"] for d in case["dependents"]] == ["v1", "v2", "A"]
        assert [k["key"] for k in case["kept"]] == ["k1", "B"]
        assert case["unique_fact"] in case["messages"][2]["text"]
        assert all(case["unique_fact"] not in case["messages"][i]["text"] for i in (0, 1, 3))
        assert case["close_after"] == case["window"][-1]  # the replay closes before m4
    texts = [m["text"] for c in fixture["cases"] for m in c["messages"]]
    assert len(set(texts)) == len(texts)  # no message's text repeats in another case
    names = [
        n["props"]["name"] for n in _jsonl(export / "kg" / "nodes.jsonl") if n["type"] == "Person"
    ]
    body = _FIXTURE.read_text(encoding="utf-8")
    assert not [n for n in names if n in body]  # roles stand in for people
    assert "artifacts/" not in body  # no export path leaks into a text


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
    assert "window_reuse" not in canonical_config(pilot)
    assert canonical_config(load_config(_CONFIG))["window_reuse"] == {"count": 6}
