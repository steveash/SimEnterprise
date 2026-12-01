"""A longitudinal world: months of decision churn, revisions by valid time, team history."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from enterprise_sim.cli import main
from enterprise_sim.exporters.text_export import export_world
from enterprise_sim.worlds.knowledge import KNOWLEDGE_FILE, check_layer

_EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "worlds"
_START, _END = date(2026, 1, 5), date(2026, 9, 25)


def _config(density: float) -> str:
    text = (_EXAMPLES / "ladder" / "ladder-s.toml").read_text(encoding="utf-8")
    for section in ("data", "ladder"):
        text = re.sub(rf"(?ms)^\[{section}\]\n(?:(?!^\[).)*", "", text)
    text = re.sub(r"(?m)^worlds_root = .*$", "", text)
    text = text.replace("period_end = 2026-03-27", f"period_end = {_END.isoformat()}")
    text = text.replace(
        "change_rate = 0.3",
        f"change_rate = 0.9\nmax_versions = 5\nhorizon_days = 260\n"
        f"retraction_rate = 0.2\ndistractor_density = {density}",
    )
    assert f"distractor_density = {density}" in text and _END.isoformat() in text
    return text + "\n[org]\nturnover_rate = 0.2\ntransfer_rate = 0.4\n"


def _build(root: Path, density: float = 2.0) -> Path:
    root.mkdir(parents=True)
    (root / "cfg.toml").write_text(_config(density), encoding="utf-8")
    assert main(["world", "create", str(root / "cfg.toml"), "--worlds-root", str(root / "w")]) == 0
    (world,) = list((root / "w").iterdir())
    return export_world(world, root / "out", with_knowledge=True).directory


@pytest.fixture(scope="module")
def export(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _build(tmp_path_factory.mktemp("longitudinal") / "a")


def _layer(export: Path) -> dict[str, Any]:
    return dict(json.loads((export / KNOWLEDGE_FILE).read_text(encoding="utf-8")))


def _digests(export: Path) -> dict[str, str]:
    return {
        str(p.relative_to(export)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(export.rglob("*"))
        if p.is_file()
    }


def test_the_same_seed_gives_the_same_export(export: Path, tmp_path: Path) -> None:
    again = _build(tmp_path / "b")
    assert _digests(again) == _digests(export)


def test_on_every_sampled_date_each_fact_has_exactly_one_revision_in_force(export: Path) -> None:
    layer = _layer(export)
    assert check_layer(export, layer) == []
    by_fact: dict[str, list[dict[str, Any]]] = {}
    for item in layer["items"]:
        by_fact.setdefault(item["fact"], []).append(item)
    assert max(len(v) for v in by_fact.values()) >= 3  # real churn: several revisions
    late = [i for i in layer["items"] if i["valid_from"] >= "2026-06-01"]
    assert late  # revisions throughout the months, not only the first half-year
    day = _START
    while day <= _END:
        at = f"{day.isoformat()}T12:00:00"
        for fact, revisions in by_fact.items():
            first = min(str(r["valid_from"]) for r in revisions)
            if at < first:
                continue
            live = [
                r
                for r in revisions
                if str(r["valid_from"]) <= at and (r["valid_to"] is None or at < str(r["valid_to"]))
            ]
            assert len(live) == 1, (fact, at, [r["id"] for r in live])
        day += timedelta(days=9)


def test_each_person_has_a_team_history_without_overlaps(export: Path) -> None:
    layer = _layer(export)
    nodes = {
        n["id"]: n
        for n in map(json.loads, (export / "kg" / "nodes.jsonl").read_text().splitlines())
    }
    moved = 0
    for person in layer["roster"]:
        teams = person["teams"]
        moved += len(teams) > 1
        for a, b in zip(teams, teams[1:], strict=False):
            assert a["to"] is not None and str(a["to"]) <= str(b["from"]), person["id"]
        for t in teams:
            assert t["to"] is None or str(t["from"]) <= str(t["to"]), person["id"]
        moved_at = nodes[person["id"]]["props"].get("transferred_at")
        if moved_at is not None:  # a transfer ends one membership exactly where the next starts
            assert any(
                str(a["to"]) == str(moved_at) == str(b["from"])
                for a, b in zip(teams, teams[1:], strict=False)
            ), person["id"]
        if person["left_at"] is not None and teams:  # a leaver's last membership ends then
            assert str(teams[-1]["to"]) == str(person["left_at"]), person["id"]
    assert moved > 0  # people did change teams


def test_the_distractor_density_is_exported_and_scales_the_misleading_documents(
    export: Path, tmp_path: Path
) -> None:
    layer = _layer(export)
    assert layer["settings"]["distractor_density"] == 2.0
    for key in ("effective_stale_rate", "effective_conflict_rate"):
        value = layer["settings"][key]
        assert value == round(value, 6) and len(repr(value)) <= 8  # no float noise
    none = _layer(_build(tmp_path / "zero", density=0.0))
    assert none["settings"]["effective_stale_rate"] == 0.0
    kinds = {m["kind"] for m in none["misleading"]}
    assert not kinds & {"stale", "conflicting"}  # density 0: no stale or never-true statement
    stated = sum(1 for m in layer["misleading"] if m["kind"] in ("stale", "conflicting"))
    assert stated > 0


@pytest.mark.parametrize(
    ("created_at", "until"),
    [
        (None, None),
        ("2026-01-05", None),
        ("2026-01-05T09:00:00", ""),
        ("2026-01-05T09:00:00", "soon"),
    ],
)
def test_a_malformed_membership_time_is_refused(created_at: Any, until: Any) -> None:
    from types import SimpleNamespace

    from enterprise_sim.worlds.knowledge import KnowledgeError
    from enterprise_sim.worlds.roster_layer import roster_entries

    edge = {
        "id": "edge:m",
        "type": "member_of",
        "src": "person:a",
        "dst": "team:t",
        "created_at": created_at,
        "props": {} if until is None else {"until": until},
    }
    ex = SimpleNamespace(
        nodes={"person:a": {"type": "Person", "props": {}}, "team:t": {"type": "Team"}},
        edges=[edge],
    )
    with pytest.raises(KnowledgeError):
        roster_entries(ex)  # type: ignore[arg-type]
