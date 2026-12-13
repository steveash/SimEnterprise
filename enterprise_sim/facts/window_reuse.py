"""A Slack window reused downstream, with every dependent declared (``[window_reuse]``).

A window is one author's messages in one channel over a short span; another member's
message between them belongs to no window of the author's. One of the author's messages
states a held fact (``facts.thread_facts.held_candidates``), so nothing else in the corpus
states it except what this module writes. Each case writes:

* **the window:** one chat file with the author's opening message, another member's
  message, then the author's message that states the fact;
* **note v1:** a note by a third member (the reuser) that reuses the window's statement
  and names the window's message as its source (derived only from the window);
* **note v2:** a later version of the note by a fourth member (the reviser), revising v1
  (derived only from v1);
* **answer A:** a channel answer that cites note v2 (derived only from v2);
* **an independent note:** a fifth member writes the same value down from a planning
  review, with no source. What other people independently said is kept;
* **answer B:** a channel answer that cites the independent note (kept: it is not
  derived from the window);
* **the neighbour:** the author's next window in the same channel, two days later, which
  states nothing and is untouched.

Every chat line names its case's fact (its label and subject, never its value), so no
line's text repeats in another case: a test can tell one case's neighbour from another's.

So a forget of the window retracts exactly note v1, note v2 and answer A, and keeps the
independent note, answer B and the neighbour. Values are never a person's name, and no
case's value appears in another case's text. Each case is a ``WindowReuse`` gold
node, and the knowledge layer (``worlds.window_layer``) declares it from the export.
Plans run before assertions are assigned. A pure function of
``(world, ledger, config, seed)``.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from enterprise_sim.assembly.spec_repo import channel_of
from enterprise_sim.core.world import Edge, Node, World
from enterprise_sim.facts.ledger import FactRecord, Ledger
from enterprise_sim.facts.planting import staff_at
from enterprise_sim.facts.thread_facts import held_candidates
from enterprise_sim.producers.artifact import ProducedArtifact

__all__ = [
    "N_WINDOW_REUSE",
    "PARTS",
    "WindowReuse",
    "plan_window_reuse",
    "window_artifacts",
]

N_WINDOW_REUSE = "WindowReuse"
#: each case's artifacts, in time order: (part, kind, what it is derived from)
PARTS: tuple[tuple[str, str, str | None], ...] = (
    ("window", "chat", None),
    ("note-v1", "note", "window"),
    ("independent", "note", None),
    ("note-v2", "note", "note-v1"),
    ("neighbour", "chat", None),
    ("answer-a", "chat", "note-v2"),
    ("answer-b", "chat", "independent"),
)
#: who writes each part: the author's window holds another member's message between
#: the author's two; note v2 is a second member's revision of the reuser's note v1
_ROLES = ("author", "between", "reuser", "reviser", "independent", "asker", "answerer")
_AUTHORS: dict[str, tuple[str, ...]] = {
    "window": ("author", "between"),
    "note-v1": ("reuser",),
    "independent": ("independent",),
    "note-v2": ("reviser",),
    "neighbour": ("author",),
    "answer-a": ("asker", "answerer"),
    "answer-b": ("asker", "answerer"),
}


@dataclass(frozen=True, slots=True)
class WindowReuse:
    """One planted window, the people of its case and when each part is written."""

    key: str
    fact: str
    project: str
    value: str
    people: dict[str, str]  # role -> person id
    at: dict[str, datetime]  # part -> its first message's time


def plan_window_reuse(
    world: World,
    ledger: Ledger,
    count: int,
    *,
    seed: int,
    start: datetime,
    end: datetime,
    avoid: frozenset[str] = frozenset(),
    closed: frozenset[str] = frozenset(),
) -> list[WindowReuse]:
    """Plant ``count`` cases (fewer if too few facts or people qualify); hold their facts."""
    if count <= 0:
        return []
    rng = random.Random(f"{seed}\x00window-reuse")
    candidates = held_candidates(world, ledger, avoid=avoid, closed=closed)
    rng.shuffle(candidates)
    share = -(-count // max(1, len({project for project, _ in candidates})))
    first = start + timedelta(days=4)
    span = (end - timedelta(days=12)) - first
    planned: list[WindowReuse] = []
    per_project: dict[str, int] = {}
    for project, fact_id in candidates:
        if len(planned) >= count or span <= timedelta(0):
            break
        if per_project.get(project, 0) >= share:
            continue
        record = ledger.facts[fact_id]
        value = record.versions[0].value
        if record.attribute.draw.__qualname__ == "_person_draw":
            continue  # a value that is a person's name: roles stand in for people
        if any(value in other.value or other.value in value for other in planned):
            continue  # each case's value appears in no other case's text
        k = len(planned)
        day = (first + span * (k + 1) / (count + 1)).date()
        at = _times(day, k)
        if record.versions[0].valid_from > at["window"]:
            continue
        staff = staff_at(world, project, at["window"], at["answer-b"] + timedelta(hours=1))
        if len(staff) < len(_ROLES):
            continue
        chosen = rng.sample(staff, len(_ROLES))
        case = WindowReuse(
            key=f"window-reuse:{fact_id}",
            fact=fact_id,
            project=project,
            value=value,
            people=dict(zip(_ROLES, chosen, strict=True)),
            at=at,
        )
        planned.append(case)
        per_project[project] = per_project.get(project, 0) + 1
        ledger.held.add(fact_id)
        world.add_node(Node(case.key, N_WINDOW_REUSE, at["window"], props=_props(case, record)))
    return planned


def _times(day: date, k: int) -> dict[str, datetime]:
    """Each part's time: the window at 10:00, then the rest over the next week."""
    base = datetime.combine(day, time(10, 0)) + timedelta(minutes=7 * k % 40)
    return {
        "window": base,
        "note-v1": base + timedelta(days=1, hours=1),
        "independent": base + timedelta(days=1, hours=6),
        "note-v2": base + timedelta(days=4, hours=1),
        "neighbour": base + timedelta(days=2, hours=5),
        "answer-a": base + timedelta(days=6, hours=4),
        "answer-b": base + timedelta(days=7, hours=4),
    }


def _slug(text: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in text.lower()).strip("-")


def artifact_id(case: WindowReuse, part: str) -> str:
    return f"artifact:window-reuse:{case.fact.split(':', 1)[-1]}:{part}"


_KIND = {part: kind for part, kind, _ in PARTS}


def _path(world: World, case: WindowReuse, part: str) -> str:
    scenario = next((e.dst for e in world.out_edges(case.project, "under")), case.project)
    stem = f"artifacts/{_slug(scenario)}/window-{_slug(case.fact.split(':', 1)[-1])}"
    return f"{stem}-{part}.md" if _KIND[part] == "note" else f"{stem}-{part}.chat.jsonl"


def _name(world: World, person: str) -> str:
    node = world.get_node(person)
    return str(node.props.get("name", person)) if node is not None else person


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%S")


def _lines(world: World, case: WindowReuse, record: FactRecord) -> dict[str, list[dict[str, str]]]:
    """Every chat part's messages: (who, when, text) as chat lines."""
    attr, subject = record.attribute, record.subject_name
    statement = attr.state(attr.current[0], subject=subject, value=case.value)
    channel, p, at, label = channel_of(record), case.people, case.at, attr.label
    note_v2 = _path(world, case, "note-v2")
    independent = _path(world, case, "independent")

    def line(who: str, when: datetime, thread: datetime, text: str) -> dict[str, str]:
        return {
            "ts": _stamp(when),
            "channel": channel,
            "user": _name(world, p[who]),
            "thread": _stamp(thread),
            "text": text,
        }

    w = at["window"]
    return {
        "window": [
            line("author", w, w, f"Writing down where we landed on the {label} of {subject}."),
            line(
                "between",
                w + timedelta(minutes=4),
                w,
                f"Thanks, go ahead with the {label} of {subject}.",
            ),
            line("author", w + timedelta(minutes=9), w, statement),
        ],
        "neighbour": [
            line(
                "author",
                at["neighbour"],
                at["neighbour"],
                f"Heads up: I am out on Friday afternoon; {label} questions on {subject} wait.",
            ),
        ],
        "answer-a": [
            line("asker", at["answer-a"], at["answer-a"], attr.question.format(subject=subject)),
            line(
                "answerer",
                at["answer-a"] + timedelta(minutes=15),
                at["answer-a"],
                f"{statement} Source: {note_v2}",
            ),
        ],
        "answer-b": [
            line("asker", at["answer-b"], at["answer-b"], attr.question.format(subject=subject)),
            line(
                "answerer",
                at["answer-b"] + timedelta(minutes=15),
                at["answer-b"],
                f"{statement} Source: {independent}",
            ),
        ],
    }


def _notes(world: World, case: WindowReuse, record: FactRecord) -> dict[str, str]:
    attr, subject = record.attribute, record.subject_name
    statement = attr.state(attr.current[0], subject=subject, value=case.value)
    reuser, reviser = _name(world, case.people["reuser"]), _name(world, case.people["reviser"])
    independent = _name(world, case.people["independent"])
    source = (
        f"{channel_of(record)} message by {_name(world, case.people['author'])} at "
        f"{_stamp(case.at['window'] + timedelta(minutes=9))}"
    )
    head = f"# Notes: the {attr.label} of {subject}\n\n"
    return {
        "note-v1": f"{head}- Version: 1\n- Author: {reuser}\n- Source: {source}\n\n{statement}\n",
        "note-v2": (
            f"{head}- Version: 2\n- Author: {reviser}\n- Revises: {_path(world, case, 'note-v1')}\n"
            f"- Source: {source}\n\n{statement} Confirmed for the next planning cycle.\n"
        ),
        "independent": (
            f"# Planning review: {subject}\n\n- Author: {independent}\n\n"
            f"From the planning review: {statement}\n"
        ),
    }


def _props(case: WindowReuse, record: FactRecord) -> dict[str, object]:
    return {
        "fact": case.fact,
        "project": case.project,
        "value": case.value,
        "people": dict(case.people),
        "at": {part: when.isoformat() for part, when in case.at.items()},
        "parts": {part: artifact_id(case, part) for part, _, _ in PARTS},
        "derived_from": {part: source for part, _, source in PARTS if source is not None},
        "label": record.attribute.label,
    }


def window_artifacts(
    world: World, ledger: Ledger, planned: list[WindowReuse]
) -> list[ProducedArtifact]:
    """Every part of every case, in :data:`PARTS` order."""
    out: list[ProducedArtifact] = []
    for case in planned:
        record = ledger.facts[case.fact]
        lines, notes = _lines(world, case, record), _notes(world, case, record)
        for part, kind, _ in PARTS:
            aid, path, at = artifact_id(case, part), _path(world, case, part), case.at[part]
            people = [case.people[role] for role in _AUTHORS[part]]
            if kind == "note":
                body, fmt, medium = notes[part], "markdown", "document"
            else:
                body = "".join(json.dumps(x, sort_keys=True) + "\n" for x in lines[part])
                fmt, medium = "chat", "chat"
            node = Node(
                aid,
                "Artifact",
                at,
                props={
                    "kind": "note" if kind == "note" else "chat_thread",
                    "medium": medium,
                    "title": f"{part}: the {record.attribute.label} of {record.subject_name}",
                    "path": path,
                    "date": at.date().isoformat(),
                    "authors": people,
                    "reviewers": [],
                    **({"channel": channel_of(record)} if kind == "chat" else {}),
                },
                aliases=[],
            )
            edges = [
                Edge(f"edge:authored:{who}->{aid}", "authored", who, aid, at) for who in people
            ]
            edges.append(
                Edge(f"edge:expresses:{aid}->{case.project}", "expresses", aid, case.project, at)
            )
            if part != "neighbour":  # every other part states the fact
                edges.append(_asserts(aid, record, at))
            out.append(
                ProducedArtifact(
                    artifact_id=aid,
                    path=path,
                    fmt=fmt,
                    body=body,
                    node=node,
                    edges=edges,
                    metadata={"artifact_id": aid, "path": path},
                )
            )
    return out


def _asserts(aid: str, record: FactRecord, at: datetime) -> Edge:
    return Edge(
        f"edge:asserts:{aid}->{record.id}@v1",
        "asserts",
        aid,
        record.id,
        at,
        props={
            "stance": "current",
            "value": record.versions[0].value,
            "true_version": record.version_at(at).number,
            "stated_version": 1,
            "cited": False,
        },
    )
