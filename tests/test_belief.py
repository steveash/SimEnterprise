"""One rule for what is believed when (facts.belief), followed by every reader of a fact.

v1, v2 retracted, v3: v2 is believed from its start until its retraction, then v1 again,
then v3. So v3's change replaced v1 (it was "changed from" v1), v1 is superseded by v3,
and v2 is superseded by nothing: its retraction ended it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from enterprise_sim.cli import main
from enterprise_sim.exporters.text_export import export_world
from enterprise_sim.facts import belief
from enterprise_sim.worlds.knowledge import KNOWLEDGE_FILE, check_layer
from enterprise_sim.worlds.retrieval_fixture import build_fixture


@dataclass(frozen=True)
class _V:
    number: int
    valid_from: datetime
    retracted_at: datetime | None = None


def _d(day: int) -> datetime:
    return datetime(2026, 1, day, 9)


_CHAIN = [_V(1, _d(5)), _V(2, _d(14), _d(20)), _V(3, _d(25))]


@pytest.mark.parametrize(
    ("day", "number"),
    [(4, None), (5, 1), (13, 1), (14, 2), (19, 2), (20, 1), (24, 1), (25, 3), (30, 3)],
)
def test_believed_at_follows_the_retraction(day: int, number: int | None) -> None:
    held = belief.believed_at(_CHAIN, _d(day))
    assert (held.number if held else None) == number


def test_believed_before_counts_a_version_retracted_at_that_moment() -> None:
    held = belief.believed_before(_CHAIN, _d(20))
    assert held is not None and held.number == 2


def test_the_effective_chain_skips_the_retracted_version() -> None:
    v1, v2, v3 = _CHAIN
    assert belief.predecessor(_CHAIN, v1) is None
    assert belief.predecessor(_CHAIN, v2) is v1  # its change did replace v1, at the time
    assert belief.predecessor(_CHAIN, v3) is v1  # the restored version, never v2
    assert belief.successor(_CHAIN, v1) is v3
    assert belief.successor(_CHAIN, v2) is None
    assert belief.successor(_CHAIN, v3) is None
    assert belief.effective_chain(_CHAIN) == [v1, v3]


def test_a_change_at_the_moment_of_a_retraction_replaces_the_restored_version() -> None:
    v1, v2, v3 = _V(1, _d(5)), _V(2, _d(14), _d(20)), _V(3, _d(20))
    chain = [v1, v2, v3]
    assert belief.predecessor(chain, v3) is v1
    assert belief.successor(chain, v1) is v3


def test_versions_starting_together_still_link() -> None:
    v1, v2 = _V(1, _d(5)), _V(2, _d(5))
    chain = [v1, v2]
    assert belief.believed_at(chain, _d(5)) is v2
    assert belief.predecessor(chain, v2) is v1
    assert belief.successor(chain, v1) is v2


@pytest.mark.parametrize(
    "text", ["2026-01-05T09:00:00", "2026-01-05T09:00:00Z", "2026-01-05T10:00:00+01:00"]
)
def test_every_spelling_of_a_time_is_the_same_naive_utc_time(text: str) -> None:
    assert belief.parse_time(text) == _d(5)


# -- every reader of a world follows it ------------------------------------------------

_BUDGET = "fact:build-software-engineering:budget"


@pytest.fixture(scope="module")
def world_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("belief")
    cfg = root / "cfg.toml"
    # seed 5: the budget runs v1, v2 (retracted), v3; other facts retract a last version
    cfg.write_text(
        "seed = 5\n"
        '[company]\nname = "Repo Co"\nvertical = "software"\nsize = "small"\n'
        "[simulation]\nperiod_start = 2026-01-05\nperiod_end = 2026-05-29\n"
        '[model]\noffline_backend = "synth"\n'
        "[facts]\nper_project = 11\nchange_rate = 0.9\nmax_versions = 4\n"
        "retraction_rate = 1.0\n[code]\nenabled = true\n[caveats]\ncount = 4\n",
        encoding="utf-8",
    )
    assert main(["world", "create", str(cfg), "--worlds-root", str(root / "w")]) == 0
    (found,) = list((root / "w").iterdir())
    return found


@pytest.fixture(scope="module")
def export(world_dir: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    return export_world(world_dir, tmp_path_factory.mktemp("out"), with_knowledge=True).directory


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]


def _versions(world_dir: Path) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for node in _jsonl(world_dir / "kg" / "nodes.jsonl"):
        if node["type"] == "FactVersion":
            out.setdefault(node["props"]["fact"], []).append(node["props"])
    return {f: sorted(vs, key=lambda v: int(v["version"])) for f, vs in out.items()}


def test_the_fixture_retracts_a_version_a_later_change_follows(world_dir: Path) -> None:
    budget = _versions(world_dir)[_BUDGET]
    assert [bool(v["retracted_at"]) for v in budget] == [False, True, False]


def test_the_graph_says_the_change_replaced_the_restored_version(world_dir: Path) -> None:
    supersedes = {
        e["src"]: e["dst"]
        for e in _jsonl(world_dir / "kg" / "edges.jsonl")
        if e["type"] == "supersedes"
    }
    assert supersedes[f"{_BUDGET}@v3"] == f"{_BUDGET}@v1"
    assert f"{_BUDGET}@v2" not in supersedes  # a retracted version is no change
    for fact, history in _versions(world_dir).items():
        chain = belief.from_props(history)
        for v in chain:
            replaced = None if v.retracted_at else belief.predecessor(chain, v)
            expected = None if replaced is None else f"{fact}@v{replaced.number}"
            assert supersedes.get(f"{fact}@v{v.number}") == expected


def test_an_announcement_names_the_restored_value_as_old(world_dir: Path) -> None:
    budget = _versions(world_dir)[_BUDGET]
    updates = [
        f
        for ev in _jsonl(world_dir / "kg" / "events.jsonl")
        for f in (ev.get("payload") or {}).get("facts") or []
        if f["fact"] == _BUDGET and f["stance"] == "update" and f["stated_version"] == 3
    ]
    assert updates
    for update in updates:
        assert budget[0]["value"] in update["statement"]
        assert budget[1]["value"] not in update["statement"]


def test_the_knowledge_chain_and_corrections_skip_the_retracted_version(export: Path) -> None:
    layer = json.loads((export / KNOWLEDGE_FILE).read_text(encoding="utf-8"))
    assert check_layer(export, layer) == []
    items = {i["id"]: i for i in layer["items"]}
    v1, v2, v3 = (items[f"{_BUDGET}@v{n}"] for n in (1, 2, 3))
    assert v1["superseded_by"] == v3["id"] and v3["supersedes"] == v1["id"]
    assert v2["supersedes"] is None and v2["superseded_by"] is None
    assert all(s["new"] != v2["id"] for s in layer["supersessions"])
    # an update naming the restored value as old credits it, never the retracted one
    old = {s["path"] for s in v1["statements"] if s["kind"] == "update_old"}
    assert old and not any(s["kind"] == "update_old" for s in v2["statements"] if s["path"] in old)
    edited = json.loads(json.dumps(layer))
    for item in edited["items"]:
        if item["id"] == v1["id"]:
            item["superseded_by"] = v2["id"]
    assert any("superseded_by" in p for p in check_layer(export, edited))
    for item in items.values():
        after = items.get(item["superseded_by"] or "")
        assert after is None or not after["retracted_at"], item["id"]
        assert not (item["retracted_at"] and item["superseded_by"]), item["id"]
    for entry in layer["corrections"]:
        if entry["kind"] == "supersession":
            assert not items[entry["item"]]["retracted_at"], entry
            assert not items[entry["corrected_to"]]["retracted_at"], entry


def test_caveats_rest_on_versions_held_over_their_whole_interval(
    world_dir: Path, export: Path
) -> None:
    versions = _versions(world_dir)
    layer = json.loads((export / KNOWLEDGE_FILE).read_text(encoding="utf-8"))
    assert layer["caveats"], "the fixture must plant some caveat"
    for caveat in layer["caveats"]:
        fact, _, number = str(caveat["item"]).rpartition("@v")
        history = versions[fact]
        n = int(number)
        assert not history[n - 1]["retracted_at"], caveat["item"]
        assert n == len(history) or not history[n]["retracted_at"], caveat["item"]


def test_the_retrieval_corpus_chain_gives_the_believed_value(export: Path) -> None:
    files = build_fixture(export)
    corpus = [json.loads(x) for x in files["corpus.jsonl"].decode().splitlines()]
    queries = [json.loads(x) for x in files["queries.jsonl"].decode().splitlines()]
    facts = {r["key"]: r for r in corpus if r["kind"] == "fact"}
    assert facts[f"fact:{_BUDGET}@v3"]["replaces"] == f"fact:{_BUDGET}@v1"
    assert "retracted_at" in facts[f"fact:{_BUDGET}@v2"]
    # a consumer following the corpus alone: the latest change not retracted
    replaced = {
        r["replaces"] for r in facts.values() if "replaces" in r and "retracted_at" not in r
    }
    for query in queries:
        if "as_of" in query:
            continue
        fact = query["id"].rsplit(":", 1)[0]
        heads = [
            k
            for k, r in facts.items()
            if k.startswith(f"fact:{fact}@v") and "retracted_at" not in r and k not in replaced
        ]
        assert query["served"] == heads, query["id"]


def test_a_retracted_change_is_not_counted_as_a_change(world_dir: Path) -> None:
    from enterprise_sim.benchmark.fact_questions import fact_drafts
    from enterprise_sim.benchmark.generate import load_world_kg

    (count,) = [
        d
        for d in fact_drafts(load_world_kg(world_dir))
        if d.qtype == "count" and d.expected_ids and d.expected_ids[0].startswith(_BUDGET)
    ]
    assert count.expected_ids == (f"{_BUDGET}@v3",)
    assert count.expected_label == "1"


@pytest.fixture(scope="module")
def concurrent_export(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Concurrent days and caveats in a world where half the facts retract a version."""
    import re

    root = tmp_path_factory.mktemp("belief-concurrency")
    examples = Path(__file__).resolve().parents[1] / "examples" / "worlds"
    text = (examples / "ladder" / "ladder-s.toml").read_text(encoding="utf-8")
    for section in ("data", "ladder"):
        text = re.sub(rf"(?ms)^\[{section}\]\n(?:(?!^\[).)*", "", text)
    text = re.sub(r"(?m)^worlds_root = .*$", "", text)
    text = re.sub(r"(?m)^cross_team = .*$", "cross_team = 1.0", text)
    text = text.replace("change_rate = 0.3", "change_rate = 0.9\nretraction_rate = 0.5")
    extra = "\n[concurrency]\ndays = 3\n\n[caveats]\ncount = 4\n"
    (root / "cfg.toml").write_text(text + extra, encoding="utf-8")
    assert main(["world", "create", str(root / "cfg.toml"), "--worlds-root", str(root / "w")]) == 0
    (world,) = list((root / "w").iterdir())
    return export_world(world, root / "out", with_knowledge=True).directory


def test_concurrent_days_offer_only_values_believed_at_the_window_end(
    concurrent_export: Path,
) -> None:
    layer = json.loads((concurrent_export / KNOWLEDGE_FILE).read_text(encoding="utf-8"))
    assert check_layer(concurrent_export, layer) == []
    items = {i["id"]: i for i in layer["items"]}
    by_fact: dict[str, list[dict[str, Any]]] = {}
    for item in items.values():
        by_fact.setdefault(item["fact"], []).append(item)
    assert any(i["retracted_at"] for i in items.values())
    offered = 0
    for stream in layer["workstreams"]:
        assert not items[stream["item"]]["retracted_at"], stream["item"]
        end = belief.parse_time(stream["window"]["end"])
        for extra in stream["costly_facts"]:
            fact = items[extra["item"]]["fact"]
            held = belief.believed_at(belief.from_props(by_fact[fact]), end)
            assert held is not None and held.props["id"] == extra["item"], extra
            offered += 1
    assert offered, "the fixture must offer some costly fact"


def test_a_costly_fact_is_the_version_believed_at_the_window_end() -> None:
    """A last version retracted before the window's end is no answer; the restored one is."""
    from types import SimpleNamespace

    from enterprise_sim.worlds.knowledge import _costly_facts

    def item(n: int, value: str, start: str, end: str | None, retracted: str | None) -> Any:
        return {
            "id": f"fact:p:budget@v{n}",
            "fact": "fact:p:budget",
            "version": n,
            "subject": {"id": "project:p"},
            "value": value,
            "canonical": value,
            "valid_from": start,
            "valid_to": end,
            "retracted_at": retracted,
        }

    items = {
        "fact:p:budget@v1": item(1, "$100k", "2026-01-01T09:00:00", "2026-01-10T09:00:00", None),
        "fact:p:budget@v2": item(2, "$90k", "2026-01-10T09:00:00", None, "2026-01-15T09:00:00"),
    }
    table = "registry/p.csv"
    ex = SimpleNamespace(
        manifest={"tables": [{"path": table, "columns": [{"name": "value", "type": "text"}]}]},
        text=lambda path: "value\n$100k\n$90k\n",
    )
    found = _costly_facts(
        ex,  # type: ignore[arg-type]
        items,
        [table],
        "project:p",
        {"window_end": "2026-01-20T09:00:00"},
        "fact:other",
    )
    assert [f["item"] for f in found] == ["fact:p:budget@v1"]


def test_the_changelog_and_the_as_of_question_skip_the_retracted_change(
    world_dir: Path,
) -> None:
    from enterprise_sim.benchmark.fact_questions import fact_drafts
    from enterprise_sim.benchmark.generate import load_world_kg

    store = _versions(world_dir)["fact:build-software-engineering:datastore"]
    assert [bool(v["retracted_at"]) for v in store] == [False, True, False]
    (log,) = list(world_dir.rglob("CHANGELOG.md"))
    text = log.read_text(encoding="utf-8")
    assert f"changed from {store[0]['value']} to {store[2]['value']}" in text
    budget = _versions(world_dir)[_BUDGET]
    (as_of,) = [
        d
        for d in fact_drafts(load_world_kg(world_dir))
        if d.qtype == "as_of" and d.expected_ids == (f"{_BUDGET}@v1",)
    ]
    assert f"before it changed on {str(budget[2]['valid_from'])[:10]}" in as_of.question
