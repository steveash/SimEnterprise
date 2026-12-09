"""Channel messages that contradict a committed spec (``[pilot] contradictions``).

A team decides in chat and records the decisions in ADRs (:mod:`assembly.spec_repo`).
Later a message in the team channel conflicts with an ADR. :func:`plan_contradictions`
plants ``count`` such pairs on ADR facts of open projects that no other planter uses,
cycling over three cases. Each case is a member's message and the project owner's reply
in its thread:

* ``message_mistaken``: the member states the ADR's rejected alternative as the value
  (``asserts`` stance ``conflicting``: a value the fact never takes). The owner replies
  that the ADR rules it out and restates the value. Class ``direct_conflict``.
* ``update_spec``: the member proposes the rejected alternative instead of the value.
  The owner agrees, and the ledger gets a new version from the reply (stance ``update``).
  The next day a superseding ADR is committed, and the old ADR's status says so. Class
  ``direct_conflict``: the message has no authority until the owner decides.
* ``intentionally_distinct``: the member uses the alternative with no scope stated
  ("for the load tests"); the ADR covers production. The owner replies that both stand
  and restates the value. Class ``overlap_unresolved``.

Classes are named as a claim comparison names them. Each pair is a
``Contradiction`` gold node, and :func:`contradiction_threads` writes its two messages,
one file per author, in the chat producer's line format. Plans change the ledger (the
``update_spec`` versions), so they run before the ledger enters the graph and before
anything renders. A pure function of ``(world, ledger, layout, config, seed)``.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta

from enterprise_sim.assembly.spec_repo import (
    SpecLayout,
    channel_of,
    lead_of,
    rejected_sentence,
)
from enterprise_sim.core.world import Edge, Node, World
from enterprise_sim.facts.ledger import FactRecord, Ledger, Version
from enterprise_sim.facts.planting import staff_at
from enterprise_sim.producers.artifact import ProducedArtifact

__all__ = [
    "ANSWERS",
    "N_CONTRADICTION",
    "Contradiction",
    "contradiction_threads",
    "plan_contradictions",
]

N_CONTRADICTION = "Contradiction"
#: the resolutions, in planting order, and the class each pair is in when it is posted
ANSWERS: tuple[tuple[str, str], ...] = (
    ("message_mistaken", "direct_conflict"),
    ("update_spec", "direct_conflict"),
    ("intentionally_distinct", "overlap_unresolved"),
)
_REPLY_AFTER = timedelta(hours=3)


@dataclass(frozen=True, slots=True)
class Contradiction:
    """One planted message-against-spec pair and how its owner resolved it."""

    key: str
    fact: str
    project: str
    adr: int
    value: str
    rejected: str
    answer: str
    klass: str
    author: str
    at: datetime
    owner: str
    reply_at: datetime
    #: update_spec: the superseding ADR's number, the new version and its commit time
    revision: int | None = None
    new_version: int | None = None
    revised_at: datetime | None = None


def plan_contradictions(
    world: World,
    ledger: Ledger,
    layout: SpecLayout,
    count: int,
    *,
    seed: int,
    start: datetime,
    end: datetime,
    avoid: frozenset[str] = frozenset(),
    closed: frozenset[str] = frozenset(),
) -> list[Contradiction]:
    """Plant ``count`` pairs (fewer if there are not enough ADRs); record their gold nodes."""
    if count <= 0:
        return []
    rng = random.Random(f"{seed}\x00contradiction")
    candidates = [
        (project, adr)
        for project, adrs in sorted(layout.adrs.items())
        if project not in closed
        for adr in adrs
        if adr.fact not in avoid
    ]
    rng.shuffle(candidates)
    first = start + timedelta(days=7)
    span = (end - timedelta(days=14)) - first
    planned: list[Contradiction] = []
    for project, adr in candidates:
        if len(planned) >= count or span <= timedelta(0):
            break
        k = len(planned)
        answer, klass = ANSWERS[k % len(ANSWERS)]
        day = first + span * (k + 1) / (count + 1)
        at = datetime.combine(day.date(), time(10, 0)) + timedelta(minutes=7 * k % 50)
        reply_at = at + _REPLY_AFTER
        owner = lead_of(world, project)
        if owner is None or owner not in staff_at(world, project, at, reply_at + timedelta(days=1)):
            continue
        members = [p for p in staff_at(world, project, at, at) if p != owner]
        if not members:
            continue
        record = ledger.facts[adr.fact]
        if len(record.versions) != 1:
            continue
        pair = Contradiction(
            key=f"contradiction:{adr.fact}",
            fact=adr.fact,
            project=project,
            adr=adr.number,
            value=adr.value,
            rejected=adr.rejected,
            answer=answer,
            klass=klass,
            author=rng.choice(members),
            at=at,
            owner=owner,
            reply_at=reply_at,
        )
        if answer == "update_spec":
            pair = _supersede(record, layout, pair)
        planned.append(pair)
        message, reply = texts(pair, record)
        props = _props(pair)
        # the texts the layer finds in the exported files: the ADR's rule, the message
        # and the reply, as written
        props["rule"] = rejected_sentence(record, pair.rejected)
        props["message_text"] = message
        props["reply_text"] = reply
        world.add_node(Node(pair.key, N_CONTRADICTION, at, props=props))
    return planned


def _supersede(record: FactRecord, layout: SpecLayout, pair: Contradiction) -> Contradiction:
    """The owner's decision: a new version from the reply, and a superseding ADR."""
    old = record.versions[0]
    record.versions[0] = replace(old, valid_to=pair.reply_at)
    record.versions.append(Version(2, pair.rejected, pair.reply_at, None))
    record.horizon_values.add(pair.rejected)
    record.announced.add(2)  # the owner's reply announces it, so no render does
    revision = layout.next_number(pair.project)
    revised_at = datetime.combine((pair.reply_at + timedelta(days=1)).date(), time(11, 0))
    layout.superseded.setdefault(pair.project, []).append((pair.adr, revision, 2, pair.reply_at))
    return replace(pair, revision=revision, new_version=2, revised_at=revised_at)


def _props(pair: Contradiction) -> dict[str, object]:
    props: dict[str, object] = {
        "fact": pair.fact,
        "project": pair.project,
        "adr": pair.adr,
        "value": pair.value,
        "rejected": pair.rejected,
        "answer": pair.answer,
        "class": pair.klass,
        "author": pair.author,
        "at": pair.at.isoformat(),
        "owner": pair.owner,
        "reply_at": pair.reply_at.isoformat(),
        "message": message_id(pair),
        "reply": reply_id(pair),
    }
    if pair.revision is not None and pair.revised_at is not None:
        props["revision"] = pair.revision
        props["new_version"] = pair.new_version
        props["revised_at"] = pair.revised_at.isoformat()
    return props


def message_id(pair: Contradiction) -> str:
    return f"artifact:pilot:{pair.fact.split(':', 1)[-1]}:message"


def reply_id(pair: Contradiction) -> str:
    return f"artifact:pilot:{pair.fact.split(':', 1)[-1]}:reply"


def texts(pair: Contradiction, record: FactRecord) -> tuple[str, str]:
    """The member's message and the owner's reply, as posted."""
    label, subject, adr = record.attribute.label, record.subject_name, f"ADR-{pair.adr:04d}"
    value, rejected = pair.value, pair.rejected
    if pair.answer == "message_mistaken":
        return (
            f"We're going with {rejected} as the {label} of {subject}.",
            f"No: {adr} rules out {rejected}. The {label} of {subject} stays {value}.",
        )
    if pair.answer == "update_spec":
        return (
            f"Proposal: make {rejected} the {label} of {subject} instead of {value}. "
            f"{adr} rules {rejected} out, but it no longer fits.",
            f"Agreed: from today the {label} of {subject} is {rejected}. I will supersede {adr}.",
        )
    return (
        f"For the load tests of {subject} we run {rejected} as the {label}.",
        f"Fine for the load tests. {adr} covers production, where the {label} of "
        f"{subject} stays {value}.",
    )


def contradiction_threads(
    world: World, ledger: Ledger, planned: list[Contradiction]
) -> list[ProducedArtifact]:
    """Each pair's two messages: the member's, then the owner's reply in its thread."""
    out: list[ProducedArtifact] = []
    for pair in planned:
        record = ledger.facts[pair.fact]
        message, reply = texts(pair, record)
        channel = channel_of(record)
        scenario = next((e.dst for e in world.out_edges(pair.project, "under")), pair.project)
        base = "artifacts/" + "".join(ch if ch.isalnum() else "-" for ch in scenario.lower()).strip(
            "-"
        )
        slug = "".join(ch if ch.isalnum() else "-" for ch in record.attribute.name)
        thread = pair.at.strftime("%Y-%m-%dT%H:%M:%S")
        message_asserts: list[Edge] = []
        if pair.answer == "message_mistaken":  # the rejected value, stated as the value
            message_asserts.append(_conflicting(message_id(pair), record, pair))
        reply_number = pair.new_version if pair.answer == "update_spec" else 1
        reply_stance = "update" if pair.answer == "update_spec" else "current"
        reply_asserts = [
            _asserts(reply_id(pair), record, reply_stance, reply_number or 1, pair.reply_at)
        ]
        for aid, suffix, who, at, text, asserts in (
            (message_id(pair), "message", pair.author, pair.at, message, message_asserts),
            (reply_id(pair), "reply", pair.owner, pair.reply_at, reply, reply_asserts),
        ):
            person = world.get_node(who)
            name = str(person.props.get("name", who)) if person is not None else who
            line = {
                "ts": at.strftime("%Y-%m-%dT%H:%M:%S"),
                "channel": channel,
                "user": name,
                "thread": thread,
                "text": text,
            }
            path = f"{base}/spec-thread-{slug}-{suffix}.chat.jsonl"
            node = Node(
                aid,
                "Artifact",
                at,
                props={
                    "kind": "chat_thread",
                    "medium": "chat",
                    "title": f"{channel} thread on ADR-{pair.adr:04d}",
                    "path": path,
                    "date": at.date().isoformat(),
                    "authors": [who],
                    "reviewers": [],
                    "channel": channel,
                },
                aliases=[],
            )
            edges = [
                Edge(f"edge:authored:{who}->{aid}", "authored", who, aid, at),
                Edge(f"edge:expresses:{aid}->{pair.project}", "expresses", aid, pair.project, at),
                *asserts,
            ]
            out.append(
                ProducedArtifact(
                    artifact_id=aid,
                    path=path,
                    fmt="chat",
                    body=json.dumps(line, sort_keys=True) + "\n",
                    node=node,
                    edges=edges,
                    metadata={"artifact_id": aid, "path": path},
                )
            )
    return out


def _asserts(aid: str, record: FactRecord, stance: str, number: int, at: datetime) -> Edge:
    return Edge(
        f"edge:asserts:{aid}->{record.id}@v{number}",
        "asserts",
        aid,
        record.id,
        at,
        props={
            "stance": stance,
            "value": record.versions[number - 1].value,
            "true_version": record.version_at(at).number,
            "stated_version": number,
            "cited": False,
        },
    )


def _conflicting(aid: str, record: FactRecord, pair: Contradiction) -> Edge:
    return Edge(
        f"edge:asserts:{aid}->{record.id}",
        "asserts",
        aid,
        record.id,
        pair.at,
        props={
            "stance": "conflicting",
            "value": pair.rejected,
            "true_version": record.version_at(pair.at).number,
            "stated_version": None,
            "cited": False,
        },
    )
