"""``[dense_duplicates]``: superseded values repeated by many near-duplicate notes.

The count is the consumer's: per item, the distinct ``misleading`` notes of kind
``near_duplicate`` whose ``duplicate_of`` is one of that item's carrier paths. Every
planted copy is its own near_duplicate note and never a carrier; its header carries its
own day; the correction is dated after every copy; an informal correction's
announcement never states the old value, and a formal one does.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest
from enterprise_sim.assembly.runner import canonical_config
from enterprise_sim.cli import main
from enterprise_sim.core.config import load_config
from enterprise_sim.core.config.dense import DenseDuplicatesConfig
from enterprise_sim.exporters.text_export import export_world
from enterprise_sim.worlds.knowledge import KNOWLEDGE_FILE, check_layer
from pydantic import ValidationError

_EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "worlds"
_HEADER_DATE = re.compile(r"\*\*Date:\*\* (\d{4}-\d{2}-\d{2})")
TIERS = {12: 2, 4: 3}


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]


@pytest.fixture(scope="module")
def export(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("dense") / "a"
    root.mkdir()
    text = (_EXAMPLES / "ladder" / "ladder-m.toml").read_text(encoding="utf-8")
    for section in ("data", "ladder"):
        text = re.sub(rf"(?ms)^\[{section}\]\n(?:(?!^\[).)*", "", text)
    text = re.sub(r"(?m)^worlds_root = .*$", "", text)
    text = text.replace("change_rate = 0.3", "change_rate = 0.9")
    tiers = ", ".join(f"{k} = {v}" for k, v in TIERS.items())
    # date_format_mix: a formal correction still states its old value as written, and a
    # copy's header still carries its own day
    extra = f"\n[dense_duplicates]\ntiers = {{ {tiers} }}\n\n[messiness]\ndate_format_mix = 0.6\n"
    (root / "cfg.toml").write_text(text + extra)
    assert main(["world", "create", str(root / "cfg.toml"), "--worlds-root", str(root / "w")]) == 0
    (world,) = list((root / "w").iterdir())
    out = tmp_path_factory.mktemp("out")
    return export_world(world, out, with_knowledge=True).directory


def _layer(export: Path) -> dict[str, Any]:
    return dict(json.loads((export / KNOWLEDGE_FILE).read_text(encoding="utf-8")))


def _picks(export: Path) -> list[dict[str, Any]]:
    nodes = _jsonl(export / "kg" / "nodes.jsonl")
    return [n["props"] for n in nodes if n["type"] == "DenseDuplicates"]


def _notes(layer: dict[str, Any]) -> dict[str, set[str]]:
    """Item -> its near-duplicate notes, counted as the consumer counts them."""
    carrier_of: dict[str, set[str]] = defaultdict(set)
    for item in layer["items"]:
        for c in item["carriers"]:
            carrier_of[c["path"]].add(item["id"])
    notes: dict[str, set[str]] = defaultdict(set)
    for m in layer["misleading"]:
        if m["kind"] == "near_duplicate":
            for item in carrier_of.get(m["duplicate_of"], ()):
                notes[item].add(m["path"])
    return notes


def _whole(value: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![0-9A-Za-z]){re.escape(value)}(?![0-9A-Za-z])", re.IGNORECASE)


def test_each_pick_reaches_its_tier_by_the_consumers_count(export: Path) -> None:
    layer, picks = _layer(export), _picks(export)
    notes = _notes(layer)
    by_tier: dict[int, int] = defaultdict(int)
    for p in picks:
        item = f"{p['fact']}@v{p['version']}"
        assert len(notes[item]) >= p["copies"], (item, len(notes[item]))
        by_tier[p["copies"]] += 1
    assert by_tier[12] == TIERS[12]  # the largest tier is filled first, in full
    assert 1 <= by_tier[4] <= TIERS[4]
    assert {p["formal"] for p in picks} == {True, False}  # both kinds are exercised


def test_copies_are_declared_notes_and_never_carriers(export: Path) -> None:
    layer = _layer(export)
    carriers = {c["path"] for i in layer["items"] for c in i["carriers"]}
    copies = {m["path"]: m for m in layer["misleading"] if "-note-" in m["path"]}
    total = sum(p["copies"] for p in _picks(export))
    assert len(copies) == total
    for path, m in copies.items():
        assert m["kind"] == "near_duplicate"
        assert path not in carriers
        assert m["duplicate_of"] in carriers
    # a copy states its pick's fact and no other: another fact could change before its day
    picked = {p["fact"] for p in _picks(export)}
    for i in layer["items"]:
        for s in i["statements"]:
            if s["path"] in copies:
                assert i["fact"] in picked, (s["path"], i["id"])
    kinds = {s["kind"] for i in layer["items"] for s in i["statements"] if s["path"] in copies}
    assert kinds == {"near_copy"}


def test_a_copy_carries_its_own_day_and_author(export: Path) -> None:
    picks = _picks(export)
    nodes = {n["id"]: n for n in _jsonl(export / "kg" / "nodes.jsonl")}
    layer = _layer(export)
    copies = {m["path"]: m for m in layer["misleading"] if "-note-" in m["path"]}
    for path, m in copies.items():
        day = _HEADER_DATE.search((export / path).read_text(encoding="utf-8"))
        assert day is not None and day.group(1) == m["at"][:10], path
    authored = {
        (e["src"], e["dst"])
        for e in _jsonl(export / "kg" / "edges.jsonl")
        if e["type"] == "authored"
    }
    for n in nodes.values():  # a copy's gold author is the one its edge and header name
        if n["type"] == "Artifact" and "-note-" in n["id"] and "duplicate_of" in n["props"]:
            (author,) = n["props"]["authors"]
            text = (export / n["props"]["path"]).read_text(encoding="utf-8")
            assert f"**Author:** {nodes[author]['props']['name']}" in text, n["id"]
            assert {(a, n["id"]) for a in n["props"]["authors"]} == {
                e for e in authored if e[1] == n["id"]
            }, n["id"]
    for p in picks:
        assert len(set(p["authors"])) >= min(3, p["copies"]), p["fact"]
        assert len({t[:10] for t in p["times"]}) >= min(3, p["copies"]), p["fact"]
        for author, at in zip(p["authors"], p["times"], strict=True):
            person = nodes[author]["props"]
            assert str(person.get("joined_at") or "") <= at, (author, at)
            assert not person.get("left_at") or at < str(person["left_at"]), (author, at)


def test_the_correction_comes_after_every_copy(export: Path) -> None:
    layer = _layer(export)
    supersessions = {s["old"]: s for s in layer["supersessions"]}
    copies = {m["path"]: m for m in layer["misleading"] if "-note-" in m["path"]}
    notes = _notes(layer)
    for p in _picks(export):
        item = f"{p['fact']}@v{p['version']}"
        s = supersessions[item]
        last = max(copies[n]["at"][:10] for n in notes[item] if n in copies)
        assert s["effective"][:10] > last, (item, s["effective"], last)
        # the correction is one note of its own: never the anchor or a copy of it
        anchors = {copies[n]["duplicate_of"] for n in notes[item] if n in copies}
        assert not set(s["announced_in"]) & (anchors | set(copies)), item


def test_informal_corrections_never_state_the_old_value(export: Path) -> None:
    layer = _layer(export)
    items = {i["id"]: i for i in layer["items"]}
    supersessions = {s["old"]: s for s in layer["supersessions"]}
    for p in _picks(export):
        item = f"{p['fact']}@v{p['version']}"
        announced = supersessions[item]["announced_in"]
        assert announced, item
        old = _whole(str(items[item]["value"]))
        stated = [a for a in announced if old.search((export / a).read_text(encoding="utf-8"))]
        # and the statements agree with the text: an informal announcement is no
        # statement of the old value
        recorded = {
            s["path"] for s in items[item]["statements"] if s["kind"] == "update_old"
        } & set(announced)
        if p["formal"]:
            assert stated, item
            assert recorded == set(announced), item
        else:
            assert not stated, (item, stated)
            assert not recorded, (item, recorded)


def test_the_layer_still_checks(export: Path) -> None:
    layer = _layer(export)
    assert layer["statements_complete"] is True
    assert check_layer(export, layer) == []


def test_the_section_at_its_default_is_not_in_the_stored_config() -> None:
    config = load_config(_EXAMPLES / "ladder" / "ladder-s.toml")
    assert "dense_duplicates" not in canonical_config(config)
    tiered = config.model_copy(update={"dense_duplicates": DenseDuplicatesConfig(tiers={10: 1})})
    assert "dense_duplicates" in canonical_config(tiered)


@pytest.mark.parametrize("tiers", [{0: 1}, {501: 1}, {10: 101}, {10: -1}])
def test_out_of_range_tiers_are_refused(tiers: dict[int, int]) -> None:
    with pytest.raises(ValidationError):
        DenseDuplicatesConfig(tiers=tiers)


def test_every_supersession_declares_whether_it_states_the_old_value(export: Path) -> None:
    """``states_old`` is false exactly for the informal corrections the ledger wrote,
    and the check refuses a flipped value."""
    layer = _layer(export)
    supersessions = layer["supersessions"]
    assert supersessions
    assert all(isinstance(s["states_old"], bool) for s in supersessions)
    informal = {f"{p['fact']}@v{p['version']}" for p in _picks(export) if not p["formal"]}
    assert informal  # the fixture has informal corrections
    assert {s["old"] for s in supersessions if not s["states_old"]} == informal
    # and by the gold graph: false exactly when every announcing update is informal
    edges = _jsonl(export / "kg" / "edges.jsonl")
    copies = {e["src"] for e in edges if e["type"] == "duplicate_of"}
    flags: dict[str, list[bool]] = defaultdict(list)
    for e in edges:
        p = e["props"]
        if e["type"] == "asserts" and p.get("stance") == "update" and e["src"] not in copies:
            flags[f"{e['dst']}@v{p['stated_version']}"].append(p.get("informal") is True)
    for s in supersessions:
        assert s["states_old"] == (not (flags[s["new"]] and all(flags[s["new"]]))), s["new"]
    flipped = json.loads(json.dumps(layer))
    entry = next(s for s in flipped["supersessions"] if not s["states_old"])
    entry["states_old"] = True
    assert any("supersessions" in p for p in check_layer(export, flipped))
