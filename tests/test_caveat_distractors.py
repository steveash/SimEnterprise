"""Near-duplicate distractors per caveat: earlier drafts and other projects' look-alikes."""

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
    root = tmp_path_factory.mktemp("distractors") / "a"
    root.mkdir()
    text = (_EXAMPLES / "ladder" / "ladder-s.toml").read_text(encoding="utf-8")
    for section in ("data", "ladder"):
        text = re.sub(rf"(?ms)^\[{section}\]\n(?:(?!^\[).)*", "", text)
    text = re.sub(r"(?m)^worlds_root = .*$", "", text)
    extra = "\n[caveats]\ncount = 6\ndistractors = 2\n\n[messiness]\ndate_format_mix = 1.0\n"
    (root / "cfg.toml").write_text(text + extra, encoding="utf-8")
    assert main(["world", "create", str(root / "cfg.toml"), "--worlds-root", str(root / "w")]) == 0
    (world,) = list((root / "w").iterdir())
    return export_world(world, tmp_path_factory.mktemp("out"), with_knowledge=True).directory


def _layer(export: Path) -> dict[str, Any]:
    return dict(json.loads((export / KNOWLEDGE_FILE).read_text(encoding="utf-8")))


def _nodes(export: Path) -> dict[str, Any]:
    lines = (export / "kg" / "nodes.jsonl").read_text(encoding="utf-8").splitlines()
    return {n["id"]: n for n in map(json.loads, lines)}


def test_each_caveat_has_drafts_before_it_with_its_scope_and_another_value(export: Path) -> None:
    layer = _layer(export)
    assert check_layer(export, layer) == []
    nodes = _nodes(export)
    chains: dict[str, set[str]] = {}
    for n in nodes.values():
        if n["type"] == "FactVersion":
            chains.setdefault(n["id"].split("@")[0], set()).add(str(n["props"]["value"]))
    drafted = 0
    for c in layer["caveats"]:
        drafts = [d for d in c["distractors"] if d["kind"] == "draft"]
        assert len({d["stated_after"] for d in drafts}) <= 2
        values = {d["stated_after"] for d in drafts}
        assert c["value_after"] not in values  # never the caveat's own value
        assert not values & chains[c["fact"]]  # never a value the fact ever had
        for d in drafts:
            drafted += 1
            assert d["at"] < c["valid_from"]  # only the latest note is right
            assert d["verbatim"], d["path"]  # base and draft value, as written
            text = (export / d["path"]).read_text(encoding="utf-8")
            assert c["value_before"] in text and d["stated_after"] in text
        for n in nodes.values():  # every draft node keeps its caveat's scope
            if n["type"] == "CaveatDistractor" and n["props"]["caveat"] == c["id"]:
                assert n["props"]["selector"] == nodes[c["id"]]["props"]["selector"]
    assert drafted > 0


def test_other_subject_distractors_are_other_caveats_of_the_same_rule(export: Path) -> None:
    layer = _layer(export)
    by_id = {c["id"]: c for c in layer["caveats"]}
    seen = 0
    for c in layer["caveats"]:
        rule = c["fact"].rsplit(":", 1)[-1]
        others = [d for d in c["distractors"] if d["kind"] == "other_subject"]
        expected = {
            x["path"]
            for o in layer["caveats"]
            if o["id"] != c["id"] and o["fact"].rsplit(":", 1)[-1] == rule
            for x in o["carriers"]
        }
        assert {d["path"] for d in others} == expected  # both directions
        for d in others:
            seen += 1
            assert by_id[d["caveat"]]["value_after"] == d["stated_after"]
    assert seen > 0


def test_a_draft_has_its_caveats_selector(export: Path) -> None:
    nodes = _nodes(export)
    drafts = [n for n in nodes.values() if n["type"] == "CaveatDistractor"]
    assert drafts
    for d in drafts:
        caveat = nodes[d["props"]["caveat"]]
        assert str(d["props"]["event"]).startswith("evt:caveat-draft:")
        assert d["props"]["selector"] == caveat["props"]["selector"]
        assert d["props"]["value_after"] != caveat["props"]["value_after"]


@pytest.mark.parametrize(
    "edit",
    [
        lambda d: next(c for c in d["caveats"] if c["distractors"])["distractors"].pop(0),
        lambda d: next(c for c in d["caveats"] if c["distractors"])["distractors"][0].update(
            stated_after="$1k"
        ),
    ],
)
def test_the_check_refuses_an_edited_distractor(export: Path, edit: Any) -> None:
    layer = json.loads(json.dumps(_layer(export)))
    edit(layer)
    assert any("caveats" in p for p in check_layer(export, layer))
