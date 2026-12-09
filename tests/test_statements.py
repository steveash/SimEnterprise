"""items[].statements: every exported file that states a version's value, by provenance.

The census behind ``statements_complete``. By construction, every place the exporter
writes a fact's value is recorded: each exported document's event facts have their
``asserts`` edges, each registry row and each trail row is a statement. By text,
every whole-token date in a document or a record is explained by what wrote it: an
item's statement, a never-true (conflicting) statement, a caveat's or a draft's value
after, the document's own date, or an observation's row date.
"""

from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path
from typing import Any

import pytest
from enterprise_sim.cli import main
from enterprise_sim.exporters.text_export import export_world
from enterprise_sim.worlds.knowledge import KNOWLEDGE_FILE, check_layer

_EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "worlds"
_DATE = re.compile(r"(?<![0-9A-Za-z])(\d{4}-\d{2}-\d{2})(?![0-9A-Za-z])")


@pytest.fixture(scope="module")
def export(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("statements") / "a"
    root.mkdir()
    text = (_EXAMPLES / "ladder" / "ladder-s.toml").read_text(encoding="utf-8")
    for section in ("data", "ladder"):
        text = re.sub(rf"(?ms)^\[{section}\]\n(?:(?!^\[).)*", "", text)
    text = re.sub(r"(?m)^worlds_root = .*$", "", text)
    text = re.sub(r"(?m)^cross_team = .*$", "cross_team = 1.0", text)
    text = text.replace("change_rate = 0.3", "change_rate = 0.9\nretraction_rate = 0.3")
    extra = (
        "\n[caveats]\ncount = 4\ndistractors = 2\n\n[concurrency]\ndays = 2\n"
        "\n[access]\nrestricted_projects = 1\n\n[messiness]\nduplicate_rate = 0.2\n"
    )
    (root / "cfg.toml").write_text(text + extra, encoding="utf-8")
    assert main(["world", "create", str(root / "cfg.toml"), "--worlds-root", str(root / "w")]) == 0
    (world,) = list((root / "w").iterdir())
    out = tmp_path_factory.mktemp("out")
    return export_world(world, out, with_access=True, with_knowledge=True).directory


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]


def _layer(export: Path) -> dict[str, Any]:
    return dict(json.loads((export / KNOWLEDGE_FILE).read_text(encoding="utf-8")))


def _paths(export: Path) -> dict[str, str]:
    """Artifact id -> export path."""
    manifest = json.loads((export / "export.json").read_text(encoding="utf-8"))
    source = {
        str(f.get("rendered_from") or f.get("source_path") or f["path"]): str(f["path"])
        for f in manifest["files"]
    }
    nodes = _jsonl(export / "kg" / "nodes.jsonl")
    return {
        n["id"]: source[n["props"]["path"]]
        for n in nodes
        if n["type"] == "Artifact" and n["props"].get("path") in source
    }


def test_the_layer_says_its_statements_are_complete(export: Path) -> None:
    layer = _layer(export)
    assert layer["statements_complete"] is True
    assert check_layer(export, layer) == []
    kinds = {s["kind"] for i in layer["items"] for s in i["statements"]}
    assert {
        "carrier",
        "registry_row",
        "trail_row",
        "update_old",
        "stale",
        "retraction",
        "near_copy",
    } <= kinds
    for item in layer["items"]:
        for s in item["statements"]:
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z?", s["at"]), s


def test_every_written_fact_is_a_statement_by_construction(export: Path) -> None:
    """Each exported document's event facts have asserts edges, and each registry and
    trail row is a statement of its items."""
    layer = _layer(export)
    stated = {(s["path"], s["kind"], i["id"]) for i in layer["items"] for s in i["statements"]}
    paths = _paths(export)
    nodes = {n["id"]: n for n in _jsonl(export / "kg" / "nodes.jsonl")}
    events = {e["id"]: e for e in _jsonl(export / "kg" / "events.jsonl")}
    edges = _jsonl(export / "kg" / "edges.jsonl")
    asserted = {(e["src"], e["dst"]) for e in edges if e["type"] == "asserts"}
    for aid, path in paths.items():
        event = events.get(nodes[aid]["props"].get("event"))
        for fact in (event or {}).get("payload", {}).get("facts") or []:
            assert (aid, fact["fact"]) in asserted, (path, fact["fact"])  # no unrecorded write
    for e in edges:
        if e["type"] != "asserts" or e["src"] not in paths:
            continue
        stance, n = e["props"]["stance"], e["props"]["stated_version"]
        if stance in ("current", "update", "hedged", "stale") and n is not None:
            want = (
                "near_copy"
                if "duplicate_of" in nodes[e["src"]]["props"]
                else ("stale" if stance == "stale" else "carrier")
            )
            assert (paths[e["src"]], want, f"{e['dst']}@v{n}") in stated, (paths[e["src"]], e)
    manifest = json.loads((export / "export.json").read_text(encoding="utf-8"))
    for t in manifest["tables"]:
        path = str(t["path"])
        rows = list(csv.DictReader(io.StringIO((export / path).read_text(encoding="utf-8"))))
        if path.startswith("registry/"):
            assert sum(1 for p, k, _ in stated if p == path and k == "registry_row") == len(rows)
    # each trail row of a true, stale or update statement is a trail_row statement at its time
    stance_of: dict[str, dict[str, str]] = {}
    for aid, path in paths.items():
        event = events.get(nodes[aid]["props"].get("event"))
        for fact in (event or {}).get("payload", {}).get("facts") or []:
            stance_of.setdefault(path, {})[str(fact["statement"]).replace(",", ";")] = fact[
                "stance"
            ]
    timed = {
        (s["path"], s["at"])
        for i in layer["items"]
        for s in i["statements"]
        if s["kind"] == "trail_row"
    }
    checked = 0
    for t in manifest["tables"]:
        path = str(t["path"])
        if not path.startswith("trails/"):
            continue
        for row in csv.DictReader(io.StringIO((export / path).read_text(encoding="utf-8"))):
            stance = stance_of.get(row["document"], {}).get(row["summary"])
            assert stance is not None, (path, row["document"])  # a row of a recorded statement
            if stance != "conflicting":
                checked += 1
                assert (path, row["logged_at"]) in timed, (path, row["logged_at"], row["summary"])
    assert checked > 0


def test_every_date_in_a_document_or_record_is_explained(export: Path) -> None:
    """The text direction: no whole-token date sits in a ledger-derived file unless what
    wrote it is recorded (a statement, a conflicting statement, a caveat's or a draft's
    value after, the document's own date, an observation's row date)."""
    layer = _layer(export)
    explained: dict[str, set[str]] = {}
    for item in layer["items"]:
        for s in item["statements"]:
            explained.setdefault(s["path"], set()).add(item["value"])
    paths = _paths(export)
    nodes = {n["id"]: n for n in _jsonl(export / "kg" / "nodes.jsonl")}
    for e in _jsonl(export / "kg" / "edges.jsonl"):
        if e["type"] == "asserts" and e["src"] in paths:  # every stance, conflicting included
            explained.setdefault(paths[e["src"]], set()).add(str(e["props"]["value"]))
    for n in nodes.values():
        if n["type"] in ("Caveat", "CaveatDistractor"):  # a caveat's sentence and its drafts'
            for aid, path in paths.items():
                if nodes[aid]["props"].get("event") == n["props"]["event"]:
                    explained.setdefault(path, set()).add(str(n["props"]["value_after"]))
    for aid, path in paths.items():  # a document's own date, in its header
        explained.setdefault(path, set()).add(str(nodes[aid].get("created_at"))[:10])
    unexplained = []
    for path in sorted(
        {*paths.values()} | {p for p in explained if p.startswith(("registry/", "trails/"))}
    ):
        text = (export / path).read_text(encoding="utf-8")
        for d in set(_DATE.findall(text)):
            if d not in explained.get(path, set()) and not path.startswith("trails/"):
                unexplained.append((path, d))
        if path.startswith("trails/"):  # per row: its document's statements, and its own day
            for row in csv.DictReader(io.StringIO(text)):
                for d in set(_DATE.findall(row["summary"])):
                    if d not in explained.get(row["document"], set()):
                        unexplained.append((path, d))
    assert not unexplained, unexplained[:5]


def test_a_world_without_informal_corrections_states_every_old_value(export: Path) -> None:
    supersessions = _layer(export)["supersessions"]
    assert supersessions
    assert all(s["states_old"] is True for s in supersessions)


def test_the_check_refuses_edited_statements(export: Path) -> None:
    layer = json.loads(json.dumps(_layer(export)))
    item = next(i for i in layer["items"] if i["statements"])
    item["statements"].pop(0)
    assert any("statements" in p for p in check_layer(export, layer))
    layer = json.loads(json.dumps(_layer(export)))
    layer["statements_complete"] = False
    assert any("statements_complete" in p for p in check_layer(export, layer))


@pytest.fixture(scope="module")
def copied_export(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Many retractions and many near-copies, so some retraction document is copied."""
    root = tmp_path_factory.mktemp("copies") / "a"
    root.mkdir()
    text = (_EXAMPLES / "ladder" / "ladder-s.toml").read_text(encoding="utf-8")
    for section in ("data", "ladder"):
        text = re.sub(rf"(?ms)^\[{section}\]\n(?:(?!^\[).)*", "", text)
    text = re.sub(r"(?m)^worlds_root = .*$", "", text)
    text = text.replace("change_rate = 0.3", "change_rate = 0.9\nretraction_rate = 1.0")
    (root / "cfg.toml").write_text(text + "\n[messiness]\nduplicate_rate = 0.5\n", "utf-8")
    assert main(["world", "create", str(root / "cfg.toml"), "--worlds-root", str(root / "w")]) == 0
    (world,) = list((root / "w").iterdir())
    out = tmp_path_factory.mktemp("out")
    return export_world(world, out, with_knowledge=True).directory


def test_a_near_copy_of_a_retraction_states_the_retracted_version(copied_export: Path) -> None:
    """A copy of "it was never B; it is A" states B too: a reader of the copy learns B."""
    export = copied_export
    assert check_layer(export, _layer(export)) == []
    edges = _jsonl(export / "kg" / "edges.jsonl")
    paths = _paths(export)
    items = {i["id"]: i for i in _layer(export)["items"]}
    retracting = {
        e["src"]: e["dst"]
        for e in edges
        if e["type"] == "asserts" and e["props"].get("stance") == "retraction"
    }
    checked = 0
    for e in edges:
        if e["type"] != "duplicate_of" or e["dst"] not in retracting or e["src"] not in paths:
            continue
        fact = retracting[e["dst"]]
        (retracted,) = [i for i in items.values() if i["fact"] == fact and i["retracted_at"]]
        copy = paths[e["src"]]
        assert f"was never {retracted['value']}" in (export / copy).read_text(encoding="utf-8")
        kinds = {s["kind"] for s in retracted["statements"] if s["path"] == copy}
        assert kinds == {"near_copy"}, (retracted["id"], copy, kinds)
        checked += 1
    assert checked, "the fixture must copy some retraction document"
