"""``[pilot]``: a Slack-only team, its committed spec repository, and messages against it.

The example world ``pilot-slack-team.toml`` is built from its seed. Its documents are
channel threads only, each project commits AGENTS.md, ADRs and a commit log, and the
knowledge layer's ``contradictions`` states every planted message-against-spec pair,
its claim-comparison class and its owner's resolution. Rebuilt, it is byte-identical.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from enterprise_sim.assembly.runner import canonical_config
from enterprise_sim.cli import main
from enterprise_sim.core.config import load_config
from enterprise_sim.core.config.pilot import PilotConfig
from enterprise_sim.exporters.text_export import export_world
from enterprise_sim.worlds.knowledge import KNOWLEDGE_FILE, check_layer
from pydantic import ValidationError

_CONFIG = Path(__file__).resolve().parents[1] / "examples" / "worlds" / "pilot-slack-team.toml"


def _build(root: Path) -> Path:
    root.mkdir(parents=True)
    assert main(["world", "create", str(_CONFIG), "--worlds-root", str(root / "w")]) == 0
    (world,) = list((root / "w").iterdir())
    return export_world(world, root / "out", with_knowledge=True).directory


@pytest.fixture(scope="module")
def export(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _build(tmp_path_factory.mktemp("pilot") / "a")


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]


def _layer(export: Path) -> dict[str, Any]:
    return dict(json.loads((export / KNOWLEDGE_FILE).read_text(encoding="utf-8")))


def _artifacts(export: Path) -> list[str]:
    manifest = json.loads((export / "export.json").read_text(encoding="utf-8"))
    return [str(f["path"]) for f in manifest["files"] if str(f["path"]).startswith("artifacts/")]


def test_the_team_is_slack_only(export: Path) -> None:
    """Every file of the corpus is a channel thread or a file of a spec repository."""
    paths = _artifacts(export)
    assert paths
    others = [p for p in paths if not p.endswith(".chat.jsonl") and "/specs/" not in p]
    assert others == []
    assert sum(p.endswith(".chat.jsonl") for p in paths) > 100


def test_every_project_commits_its_specs(export: Path) -> None:
    """AGENTS.md, ADRs and a commit log per project; every committed file exists, and
    every ADR states its value as true at the commit that holds it."""
    paths = set(_artifacts(export))
    repos = sorted({p.split("/specs/")[0] for p in paths if "/specs/" in p})
    assert len(repos) >= 4
    edges = _jsonl(export / "kg" / "edges.jsonl")
    nodes = {n["id"]: n for n in _jsonl(export / "kg" / "nodes.jsonl")}
    adr_asserts = [
        e for e in edges if e["type"] == "asserts" and ":adr:" in e["src"] and e["src"] in nodes
    ]
    assert adr_asserts
    for e in adr_asserts:
        assert e["props"]["stance"] in ("current", "update")
        assert e["props"]["stated_version"] == e["props"]["true_version"], e["src"]
    for repo in repos:
        assert f"{repo}/specs/AGENTS.md" in paths
        commits = _jsonl(export / f"{repo}/specs/commits.jsonl")
        assert commits[0]["message"] == "Record the accepted ADRs"
        assert len({c["sha"] for c in commits}) == len(commits)
        for commit in commits:
            assert len(commit["sha"]) == 40
            for f in commit["files"]:
                assert f"{repo}/specs/{f}" in paths, (repo, f)
        adrs = sorted(p for p in paths if p.startswith(f"{repo}/specs/docs/adr/"))
        committed = {f"{repo}/specs/{f}" for c in commits for f in c["files"]}
        assert set(adrs) <= committed


def test_every_contradiction_is_declared_with_its_resolution(export: Path) -> None:
    layer = _layer(export)
    entries = layer["contradictions"]
    assert layer["counts"]["contradictions"] == len(entries) == 9
    answers = Counter(c["resolution"]["answer"] for c in entries)
    assert answers == {"message_mistaken": 3, "update_spec": 3, "intentionally_distinct": 3}
    classes = {
        "message_mistaken": "direct_conflict",
        "update_spec": "direct_conflict",
        "intentionally_distinct": "overlap_unresolved",
    }
    items = {i["id"]: i for i in layer["items"]}
    for c in entries:
        assert c["class"] == classes[c["resolution"]["answer"]]
        assert c["recipients"] == [c["resolution"]["by"]]
        assert c["message"]["author"] != c["resolution"]["by"]
        assert c["spec"]["at"] < c["message"]["at"] < c["resolution"]["at"]
        for part in (c["spec"], c["message"]):
            assert part["span"] in (export / part["path"]).read_text(encoding="utf-8")
        spec_text = (export / c["spec"]["path"]).read_text(encoding="utf-8")
        assert "Scope: production" in spec_text
        assert items[c["spec"]["item"]]["value"] in spec_text


def test_each_resolution_is_what_the_files_and_the_ledger_say(export: Path) -> None:
    layer = _layer(export)
    items = {i["id"]: i for i in layer["items"]}
    conflicting = {m["path"] for m in layer["misleading"] if m["kind"] == "conflicting"}
    supersessions = {s["new"]: s for s in layer["supersessions"]}
    for c in layer["contradictions"]:
        answer, spec_item = c["resolution"]["answer"], items[c["spec"]["item"]]
        reply = (export / c["resolution"]["path"]).read_text(encoding="utf-8")
        if answer == "message_mistaken":  # the message states a value never true
            assert c["message"]["path"] in conflicting
            assert spec_item["value"] in reply
            assert spec_item["valid_to"] is None  # the ADR's value still holds
        elif answer == "update_spec":  # the owner's reply is the change; the ADR follows
            new = items[c["resolution"]["new_item"]]
            assert new["valid_from"][:19] == c["resolution"]["at"]
            announced = set(supersessions[new["id"]]["announced_in"])
            assert {c["resolution"]["path"], c["resolution"]["spec_revision"]["path"]} <= announced
            assert new["value"] in reply
            old = (export / c["spec"]["path"]).read_text(encoding="utf-8")
            assert "Status: superseded by ADR-" in old
            revision = (export / c["resolution"]["spec_revision"]["path"]).read_text("utf-8")
            assert new["value"] in revision and "Status: accepted" in revision
        else:  # outside the ADR's scope: both stand
            assert c["message"]["path"] not in conflicting
            assert spec_item["value"] in reply and "production" in reply
            assert spec_item["valid_to"] is None


def test_the_layer_checks_and_refuses_an_edited_contradiction(export: Path) -> None:
    layer = _layer(export)
    assert check_layer(export, layer) == []
    edited = json.loads(json.dumps(layer))
    edited["contradictions"][0]["class"] = "superseded"
    assert any("contradictions" in p for p in check_layer(export, edited))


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
    config = load_config(_CONFIG.parent / "ladder" / "ladder-s.toml")
    assert "pilot" not in canonical_config(config)
    assert "pilot" in canonical_config(load_config(_CONFIG))


def test_contradictions_need_a_spec_repository() -> None:
    with pytest.raises(ValidationError):
        PilotConfig(contradictions=3)
    assert PilotConfig(spec_repo=True, contradictions=3).contradictions == 3
