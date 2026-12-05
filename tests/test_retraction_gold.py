"""A retracted version is never gold as the value believed after its retraction.

The ledger believes a retracted version only until its retraction; from then on the
latest earlier version holds again (``FactRecord.version_at``). Slice answers, the
project registry and the retrieval fixture's queries must all follow that rule.
"""

from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from enterprise_sim.cli import main
from enterprise_sim.exporters.text_export import export_world
from enterprise_sim.worlds.retrieval_fixture import _belief_segments, build_fixture
from enterprise_sim.worlds.slice import slice_world

_PROJECT = "project:build-software-engineering"


@pytest.fixture(scope="module")
def world_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("retraction-gold")
    cfg = root / "cfg.toml"
    # seed 1 retracts the last version of several of the project's facts
    cfg.write_text(
        "seed = 1\n"
        '[company]\nname = "Repo Co"\nvertical = "software"\nsize = "small"\n'
        "[simulation]\nperiod_start = 2026-01-05\nperiod_end = 2026-05-29\n"
        '[model]\noffline_backend = "synth"\n'
        "[facts]\nper_project = 11\nchange_rate = 0.9\nmax_versions = 4\n"
        "retraction_rate = 1.0\n",
        encoding="utf-8",
    )
    assert main(["world", "create", str(cfg), "--worlds-root", str(root / "w")]) == 0
    (found,) = list((root / "w").iterdir())
    return found


def _versions(world_dir: Path) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for line in (world_dir / "kg" / "nodes.jsonl").read_text(encoding="utf-8").splitlines():
        node = json.loads(line)
        if node["type"] == "FactVersion":
            out.setdefault(node["props"]["fact"], []).append(node["props"])
    return {f: sorted(vs, key=lambda v: int(v["version"])) for f, vs in out.items()}


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text.rstrip("Z"))


def _believed(history: list[dict[str, Any]], at: datetime) -> dict[str, Any]:
    current = history[0]
    for v in history:
        retracted = v.get("retracted_at")
        if _at(str(v["valid_from"])) <= at and not (retracted and _at(str(retracted)) <= at):
            current = v
    return current


def _last_retracted(versions: dict[str, list[dict[str, Any]]]) -> set[str]:
    return {f for f, vs in versions.items() if vs[-1].get("retracted_at")}


def test_slice_answers_give_the_value_believed_at_the_cut(world_dir: Path, tmp_path: Path) -> None:
    versions = _versions(world_dir)
    assert _last_retracted(versions), "the fixture must retract some fact's last version"
    slice_world(world_dir, _PROJECT, tmp_path / "s", at="2026-05-29")
    answers = json.loads((tmp_path / "s" / "answers.json").read_text(encoding="utf-8"))
    cut = _at(str(answers["at"]))
    checked = 0
    for fact in answers["facts"]:
        believed = _believed(versions[fact["fact"]], cut)
        assert fact["current"]["value"] == believed["value"], fact["fact"]
        checked += fact["fact"] in _last_retracted(versions)
    assert checked, "the slice must hold a fact whose last version was retracted"


def test_the_registry_states_when_a_version_was_retracted(world_dir: Path, tmp_path: Path) -> None:
    versions = _versions(world_dir)
    result = export_world(world_dir, tmp_path / "out")
    manifest = json.loads((result.directory / "export.json").read_text(encoding="utf-8"))
    (table,) = [t for t in manifest["tables"] if t["path"].startswith("registry/build-software")]
    assert {"name": "retracted_at", "type": "timestamp"} in table["columns"]
    with (result.directory / table["path"]).open(encoding="utf-8", newline="") as fh:
        rows = {(r["attribute"], int(r["version"])): r for r in csv.DictReader(fh)}
    seen = 0
    for fact, history in versions.items():
        if not fact.startswith("fact:build-software-engineering:"):
            continue
        attribute = fact.rsplit(":", 1)[-1]
        for v in history:
            row = rows[(attribute, int(v["version"]))]
            if v.get("retracted_at"):
                assert row["retracted_at"] == f"{str(v['retracted_at'])[:19]}Z"
                seen += 1
            else:
                assert row["retracted_at"] == ""
    assert seen


def test_retrieval_queries_serve_the_version_believed_then(world_dir: Path, tmp_path: Path) -> None:
    versions = _versions(world_dir)
    export = export_world(world_dir, tmp_path / "out").directory
    queries = [
        json.loads(line) for line in build_fixture(export)["queries.jsonl"].decode().splitlines()
    ]
    end = max(_at(str(v["valid_from"])) for vs in versions.values() for v in vs)
    end = max(
        [
            end,
            *(
                _at(str(v["retracted_at"]))
                for vs in versions.values()
                for v in vs
                if v.get("retracted_at")
            ),
        ]
    )
    as_of = 0
    for query in queries:
        fact, _, rest = query["id"].rpartition(":")
        history = versions[fact]
        at = _at(query["as_of"]) if "as_of" in query else end
        believed = _believed(history, at)
        assert not believed.get("retracted_at") or _at(str(believed["retracted_at"])) > at
        assert query["served"] == [f"fact:{fact}@v{believed['version']}"], query["id"]
        as_of += "as_of" in query
    assert as_of


def test_belief_spans_restore_the_earlier_version_after_a_retraction() -> None:
    history = [
        {"version": 1, "valid_from": "2026-01-05T09:00:00"},
        {"version": 2, "valid_from": "2026-01-14T09:00:00", "retracted_at": "2026-01-20T09:00:00"},
        {"version": 3, "valid_from": "2026-01-25T09:00:00"},
    ]
    spans = [(s, e, int(v["version"])) for s, e, v in _belief_segments(history)]
    assert spans == [
        ("2026-01-05T09:00:00", "2026-01-14T09:00:00", 1),
        ("2026-01-14T09:00:00", "2026-01-20T09:00:00", 2),
        ("2026-01-20T09:00:00", "2026-01-25T09:00:00", 1),
        ("2026-01-25T09:00:00", None, 3),
    ]


def test_a_registry_row_is_evidence_before_its_retraction(world_dir: Path, tmp_path: Path) -> None:
    """``retracted_at`` dates a later change to a row, never its writing."""
    from enterprise_sim.worlds.knowledge import _Export, _table_holds

    export = export_world(world_dir, tmp_path / "out").directory
    manifest = json.loads((export / "export.json").read_text(encoding="utf-8"))
    (table,) = [t for t in manifest["tables"] if t["path"].startswith("registry/build-software")]
    with (export / table["path"]).open(encoding="utf-8", newline="") as fh:
        every = list(csv.DictReader(fh))
    counts: dict[str, int] = {}
    for r in every:
        counts[r["value"]] = counts.get(r["value"], 0) + 1
    # only values no other row states, so the row itself is the evidence
    rows = [r for r in every if r["retracted_at"] and counts[r["value"]] == 1]
    assert rows
    ex = _Export(export)
    for row in rows:
        at = row["valid_from"].rstrip("Z")
        assert at < row["retracted_at"].rstrip("Z")
        assert _table_holds(ex, table["path"], row["value"], at), row
