"""Corrections: a value corrected after someone had used it, with who used it and when."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from enterprise_sim.cli import main
from enterprise_sim.exporters.text_export import export_world
from enterprise_sim.worlds.knowledge import KNOWLEDGE_FILE, check_layer

_EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "worlds"


@pytest.fixture(scope="module")
def export(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("corrections") / "a"
    root.mkdir()
    text = (_EXAMPLES / "ladder" / "ladder-s.toml").read_text(encoding="utf-8")
    for section in ("data", "ladder"):
        text = re.sub(rf"(?ms)^\[{section}\]\n(?:(?!^\[).)*", "", text)
    text = re.sub(r"(?m)^worlds_root = .*$", "", text)
    text = text.replace("[facts]\n", "[facts]\nretraction_rate = 0.5\n", 1)
    assert "retraction_rate = 0.5" in text
    (root / "cfg.toml").write_text(text, encoding="utf-8")
    assert main(["world", "create", str(root / "cfg.toml"), "--worlds-root", str(root / "w")]) == 0
    (world,) = list((root / "w").iterdir())
    return export_world(world, tmp_path_factory.mktemp("out"), with_knowledge=True).directory


def _layer(export: Path) -> dict[str, Any]:
    return dict(json.loads((export / KNOWLEDGE_FILE).read_text(encoding="utf-8")))


def _authors(export: Path) -> dict[str, list[str]]:
    edges = [json.loads(x) for x in (export / "kg" / "edges.jsonl").read_text().splitlines()]
    out: dict[str, list[str]] = {}
    for e in edges:
        if e["type"] == "authored":
            out.setdefault(e["dst"], []).append(e["src"])
    return out


def test_each_correction_names_every_earlier_use_of_the_old_value(export: Path) -> None:
    layer = _layer(export)
    assert check_layer(export, layer) == []
    items = {i["id"]: i for i in layer["items"]}
    entries = layer["corrections"]
    assert {e["kind"] for e in entries} == {"retraction", "supersession"}  # both kinds occur
    assert layer["counts"]["corrections"] == len(entries)
    for e in entries:
        item = items[e["item"]]
        assert e["value"] == item["value"]
        before = [
            c["path"]
            for c in item["carriers"]
            if c["verbatim"] and c["at"] < e["corrected_at"][:10]
        ]
        # both directions: every earlier verbatim use is listed, and nothing else
        assert sorted(u["document"] for u in e["used_by"]) == sorted(before)
        assert e["users"] == sorted({p for u in e["used_by"] for p in u["authors"]})
        if e["kind"] == "supersession":
            assert e["corrected_to"] == item["superseded_by"]
            assert e["corrected_at"] == items[item["superseded_by"]]["valid_from"]
        else:
            assert e["corrected_at"] == item["retracted_at"]
            assert e["corrected_in"] == sorted(item["retracted_in"])
            at = e["corrected_at"]
            # the version believed again once the item is retracted: the latest one
            # started by then, never the item, never one retracted (ledger version_at)
            believed = [
                o
                for o in items.values()
                if o["fact"] == item["fact"]
                and o["id"] != item["id"]
                and not (o.get("retracted_at") and o["retracted_at"] <= at)
                and o["valid_from"] <= at
            ]
            assert believed, "a retraction always restores an earlier version"
            assert e["corrected_to"] == max(believed, key=lambda o: o["valid_from"])["id"]
            assert e["corrected_in"], "the corpus states every used retraction"


def test_no_used_correction_is_missed(export: Path) -> None:
    layer = _layer(export)
    items = {i["id"]: i for i in layer["items"]}
    listed = {(e["item"], e["kind"]) for e in layer["corrections"]}
    for item in items.values():
        nxt = items.get(item.get("superseded_by") or "")
        for kind, at in (
            ("retraction", item.get("retracted_at")),
            ("supersession", nxt["valid_from"] if nxt else None),
        ):
            if at and any(c["verbatim"] and c["at"] < str(at)[:10] for c in item["carriers"]):
                assert (item["id"], kind) in listed, (item["id"], kind)


@pytest.mark.parametrize(
    "edit",
    [
        lambda d: d["corrections"][0]["used_by"].pop(0),
        lambda d: d["corrections"][0].update(corrected_at="2026-01-01T00:00:00"),
        lambda d: d["corrections"][0].update(users=[]),
        lambda d: d.pop("corrections"),
    ],
)
def test_the_check_refuses_an_edited_correction(export: Path, edit: Any) -> None:
    layer = json.loads(json.dumps(_layer(export)))
    edit(layer)
    assert any("corrections" in p for p in check_layer(export, layer))


def test_users_are_the_authors_of_the_documents_that_used_it(export: Path) -> None:
    authors = _authors(export)
    nodes = {
        n["id"]: n
        for n in map(json.loads, (export / "kg" / "nodes.jsonl").read_text().splitlines())
    }
    manifest = json.loads((export / "export.json").read_text(encoding="utf-8"))
    source = {
        str(f["path"]): str(f.get("rendered_from") or f.get("source_path") or f["path"])
        for f in manifest["files"]
    }
    by_path = {str(n["props"].get("path")): i for i, n in nodes.items() if n["type"] == "Artifact"}
    for e in _layer(export)["corrections"]:
        for u in e["used_by"]:
            aid = by_path[source[u["document"]]]
            assert u["authors"] == sorted(authors.get(aid, []))


def test_a_retraction_document_is_listed_on_the_version_it_retracts(export: Path) -> None:
    """ "It was never B; it is A" retracts B: it is B's retracted_in, never A's."""
    layer = _layer(export)
    retracted = [i for i in layer["items"] if i.get("retracted_in")]
    assert retracted, "the fixture must state some retraction"
    for item in layer["items"]:
        if not item.get("retracted_at"):
            assert not item.get("retracted_in"), item["id"]
            continue
        for path in item.get("retracted_in") or ():
            text = (export / path).read_text(encoding="utf-8")
            assert f"was never {item['value']}" in text, (item["id"], path)
        kinds = {s["kind"] for s in item.get("statements") or ()}
        if item.get("retracted_in"):
            assert "retraction" in kinds, item["id"]
