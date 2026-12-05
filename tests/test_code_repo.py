"""``[code]``: repository artifacts consistent with the fact ledger."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

import pytest
from enterprise_sim.cli import main
from enterprise_sim.exporters.text_export import export_world


def _build(tmp_path: Path, capsys: pytest.CaptureFixture[str], body: str, *, seed: int = 5) -> Path:
    cfg = tmp_path / "cfg.toml"
    cfg.write_text(
        f"seed = {seed}\n"
        '[company]\nname = "Repo Co"\nvertical = "software"\nsize = "small"\n'
        "[simulation]\nperiod_start = 2026-01-05\nperiod_end = 2026-05-29\n"
        '[model]\noffline_backend = "synth"\n'
        "[facts]\nper_project = 11\nchange_rate = 0.9\nmax_versions = 4\n" + body,
        encoding="utf-8",
    )
    root = tmp_path / "worlds"
    assert main(["world", "create", str(cfg), "--worlds-root", str(root)]) == 0
    capsys.readouterr()
    (world_dir,) = list(root.iterdir())
    return world_dir


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _believed_at_end(versions: list[dict[str, Any]]) -> dict[str, Any]:
    """The last version not retracted (a retraction is recorded only inside the window)."""
    believed = [v for v in versions if not v.get("retracted_at")]
    return max(believed, key=lambda v: v["version"])


def test_repositories_carry_current_config_and_a_stale_comment(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    world_dir = _build(tmp_path, capsys, "[code]\nenabled = true\n")
    nodes = {n["id"]: n for n in _jsonl(world_dir / "kg" / "nodes.jsonl")}
    edges = _jsonl(world_dir / "kg" / "edges.jsonl")
    repo = [
        n for n in nodes.values() if n["type"] == "Artifact" and n["props"].get("medium") == "code"
    ]
    kinds = {n["props"]["kind"] for n in repo}
    assert {"service_config", "readme", "commit_log"} <= kinds
    versions: dict[str, list[dict[str, Any]]] = {}
    for node in nodes.values():
        if node["type"] == "FactVersion":
            versions.setdefault(node["props"]["fact"], []).append(node["props"])
    for node in repo:
        path = world_dir / node["props"]["path"]
        assert path.is_file()
        text = path.read_text(encoding="utf-8")
        if node["props"]["kind"] == "service_config":
            tomllib.loads(text)
        for edge in (e for e in edges if e["type"] == "asserts" and e["src"] == node["id"]):
            assert edge["props"]["value"] in text
            latest = _believed_at_end(versions[edge["dst"]])
            if edge["props"]["stance"] == "current":
                assert edge["props"]["value"] == latest["value"]
            if edge["props"]["stance"] == "stale":
                assert edge["props"]["stated_version"] < latest["version"]
    manifest = json.loads(
        (export_world(world_dir, tmp_path / "out").directory / "export.json").read_text()
    )
    rendered = {f.get("rendered_from") for f in manifest["files"]}
    assert any(str(r).endswith("service.toml") for r in rendered)


def test_no_repository_by_default(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    world_dir = _build(tmp_path, capsys, "")
    assert not list((world_dir / "artifacts").rglob("repo"))


def test_a_retracted_version_is_never_current_in_the_repository_or_the_benchmark(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from enterprise_sim.benchmark.fact_questions import fact_drafts
    from enterprise_sim.benchmark.generate import load_world_kg

    # seed 1 retracts the last version of several repository facts (datastore among them)
    world_dir = _build(tmp_path, capsys, "retraction_rate = 1.0\n[code]\nenabled = true\n", seed=1)
    nodes = {n["id"]: n for n in _jsonl(world_dir / "kg" / "nodes.jsonl")}
    edges = _jsonl(world_dir / "kg" / "edges.jsonl")
    versions: dict[str, list[dict[str, Any]]] = {}
    for node in nodes.values():
        if node["type"] == "FactVersion":
            versions.setdefault(node["props"]["fact"], []).append(
                {**node["props"], "id": node["id"]}
            )
    last_retracted = {
        fact
        for fact, vs in versions.items()
        if max(vs, key=lambda v: v["version"]).get("retracted_at")
    }
    assert last_retracted, "the fixture must retract some fact's last version"
    repo_ids = {
        n["id"]
        for n in nodes.values()
        if n["type"] == "Artifact" and n["props"].get("medium") == "code"
    }
    checked = 0
    for edge in edges:
        if edge["type"] != "asserts" or edge["src"] not in repo_ids:
            continue
        if edge["props"]["stance"] == "current":
            believed = _believed_at_end(versions[edge["dst"]])
            assert edge["props"]["value"] == believed["value"]
            assert edge["props"]["true_version"] == believed["version"]
            checked += edge["dst"] in last_retracted
    assert checked, "some repository file must state a fact whose last version was retracted"

    fact_of = {v["id"]: fact for fact, vs in versions.items() for v in vs}
    current = {
        fact_of[d.expected_ids[0]]: d
        for d in fact_drafts(load_world_kg(world_dir))
        if d.qtype == "current"
    }
    for fact in last_retracted:
        believed = _believed_at_end(versions[fact])
        assert current[fact].expected_ids == (believed["id"],)
        assert current[fact].expected_label == believed["value"]
