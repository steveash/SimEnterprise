"""The layer's token is the whole value; a canonical alone can be a common word."""

from __future__ import annotations

import json
import random
import re
from pathlib import Path

from enterprise_sim.cli import main
from enterprise_sim.exporters.text_export import export_world
from enterprise_sim.facts.catalog import (
    GENERIC,
    Attribute,
    Context,
    attributes_for,
    value_token,
)
from enterprise_sim.worlds.knowledge import KNOWLEDGE_FILE, check_layer, whole_token


def _attributes() -> list[Attribute]:
    seen: dict[str, Attribute] = {}
    for archetype in ("engineering", "data_analytics", "retail", "sales", "support", "security"):
        for attr in attributes_for(archetype):
            seen.setdefault(attr.name, attr)
    for attr in GENERIC:
        seen.setdefault(attr.name, attr)
    return list(seen.values())


def test_every_drawn_value_has_a_whole_token_and_some_canonicals_are_words() -> None:
    ctx = Context(start=None, end=None, people=("Ada Diaz", "Chen Zhang"))  # type: ignore[arg-type]
    weak = 0
    for attr in _attributes():
        for seed in range(20):
            try:
                value = attr.draw(random.Random(seed), ctx)
            except (TypeError, AttributeError):
                continue
            token = whole_token(value)
            assert token and not any(c.isspace() for c in token), (attr.name, value)
            assert (
                token.split("-") == value.split("-")
                if " " not in value
                else token == "-".join(value.split())
            )
            digits = [c for c in value if c.isdigit()]
            assert [c for c in token if c.isdigit()] == digits  # every digit, in order
            canonical = value_token(value)
            if " " in value and canonical != value and not any(c.isdigit() for c in canonical):
                weak += 1
    assert weak > 0  # the weakness the token exists for is real in the catalog


def test_the_check_refuses_an_edited_token(tmp_path: Path) -> None:
    examples = Path(__file__).resolve().parents[1] / "examples" / "worlds"
    text = (examples / "ladder" / "ladder-s.toml").read_text(encoding="utf-8")
    for section in ("data", "ladder"):
        text = re.sub(rf"(?ms)^\[{section}\]\n(?:(?!^\[).)*", "", text)
    text = re.sub(r"(?m)^worlds_root = .*$", "", text)
    root = tmp_path / "a"
    root.mkdir()
    (root / "cfg.toml").write_text(text + "\n[caveats]\ncount = 2\n", encoding="utf-8")
    assert main(["world", "create", str(root / "cfg.toml"), "--worlds-root", str(root / "w")]) == 0
    (world,) = list((root / "w").iterdir())
    out = export_world(world, tmp_path / "out", with_knowledge=True).directory
    layer = json.loads((out / KNOWLEDGE_FILE).read_text(encoding="utf-8"))
    assert all(i["value_slug"] == whole_token(i["value"]) for i in layer["items"])
    assert all(c["slug_after"] == whole_token(c["value_after"]) for c in layer["caveats"])
    edited = json.loads(json.dumps(layer))
    edited["items"][0]["value_slug"] = edited["items"][0]["canonical"] + "x"
    assert any("value_slug" in p for p in check_layer(out, edited))
