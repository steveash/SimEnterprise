"""Dense near-duplicates (``[dense_duplicates]``): a superseded value repeated N times.

A ranking case: does a later correction outrank near-duplicate notes? One subject,
N - 1 notes stating its old value, and one later note stating the new one. Worlds had at
most 13 near-copies of any value. :func:`plan_dense` picks, per tier ``N``, that many
superseded fact versions of open projects with distinctive values (dates and
amounts), one pick per version. For each it plants an anchor note of the owner team
stating the old value, that fact only, and announcing no change (``current_only``).
After rendering, :func:`dense_copies` writes ``N`` near-duplicate copies of that note,
each declared with ``duplicate_of``, dated across the version's validity on days
before the correction's, and written by the project's people employed then, with its
own day and author in its header. The correction (the next version's announcement)
is informal (the old value is not stated), except for ``formal_per_tier`` items per
tier, whose update states the old value as written. Each pick is a
``DenseDuplicates`` gold node. A pure function of ``(world, ledger, config, seed)``.
"""

from __future__ import annotations

import copy
import random
import re
from dataclasses import replace
from datetime import datetime, time, timedelta

from enterprise_sim.core.config.dense import DenseDuplicatesConfig
from enterprise_sim.core.events.event import Deliverable, Event
from enterprise_sim.core.world import Edge, Node, World
from enterprise_sim.facts.ledger import Ledger
from enterprise_sim.facts.planting import staff_at
from enterprise_sim.producers.artifact import ProducedArtifact

__all__ = ["KIND", "N_DENSE", "dense_copies", "plan_dense"]

N_DENSE = "DenseDuplicates"
KIND = "status_note"
#: Attributes whose values are distinctive (a date or an amount), so "the announcement
#: does not hold the old value" is a real property, not a coincidence of a common word.
_DISTINCTIVE = ("target_date", "budget", "change_freeze_end", "latency_target", "margin_target")
_MIN_SPAN = timedelta(days=4)


def _initiative(world: World, project: str) -> str | None:
    out = [e.dst for e in world.out_edges(project, "under")]
    return out[0] if out else None


def plan_dense(
    world: World,
    ledger: Ledger,
    cfg: DenseDuplicatesConfig,
    *,
    seed: int,
    start: datetime,
    end: datetime,
    avoid: frozenset[str] = frozenset(),
    closed: frozenset[str] = frozenset(),
) -> list[Event]:
    """Plant the anchor notes; return their events (to add to the journal).

    ``avoid``: facts another planter uses; ``closed``: restricted or walled projects,
    whose notes would not be open.
    """
    if not cfg.tiers or not ledger:
        return []
    rng = random.Random(f"{seed}\x00dense")
    candidates: list[tuple[timedelta, str, int]] = []
    for fact_id in sorted(ledger.facts):
        record = ledger.facts[fact_id]
        if record.attribute.name not in _DISTINCTIVE or fact_id in avoid:
            continue
        if record.subject in closed:
            continue
        for v in record.versions[:-1]:  # superseded only: a next version corrects it
            first, last = max(v.valid_from, start), min(v.valid_to or end, end)
            if last - first >= _MIN_SPAN:
                candidates.append((last - first, fact_id, v.number))
    # the largest tiers take the longest validities, so their copies spread over days
    candidates.sort(key=lambda c: (-c[0], c[1], c[2]))
    # one pick per version: two versions of a fact have disjoint validities, so their
    # copies never overlap
    used: set[tuple[str, int]] = set()
    events: list[Event] = []
    for copies in sorted(cfg.tiers, reverse=True):
        formal_left = cfg.formal_per_tier
        planted = 0
        for _, fact_id, number in candidates:
            if planted >= cfg.tiers[copies]:
                break
            if (fact_id, number) in used:
                continue
            event = _plant(world, ledger, fact_id, number, copies, formal_left > 0, rng)
            if event is None:
                continue
            used.add((fact_id, number))
            events.append(event)
            planted += 1
            formal_left -= 1
    return events


def _plant(
    world: World,
    ledger: Ledger,
    fact_id: str,
    number: int,
    copies: int,
    formal: bool,
    rng: random.Random,
) -> Event | None:
    record = ledger.facts[fact_id]
    version, successor = record.versions[number - 1], record.versions[number]
    owner = record.subject
    initiative = _initiative(world, owner)
    anchor = datetime.combine((version.valid_from + timedelta(days=1)).date(), time(10, 0))
    # the last copy is on a day before the correction's, so "corrected after every
    # copy" holds by day as well as by time
    until = datetime.combine(successor.valid_from.date() - timedelta(days=1), time(10, 0))
    staff = staff_at(world, owner, anchor, anchor)
    if initiative is None or not staff or until - anchor < timedelta(days=3):
        return None
    times = [anchor + (until - anchor) * (k + 1) / (copies + 1) for k in range(copies)]
    times = [t.replace(second=0, microsecond=0) for t in times]
    authors: list[str] = []
    for k, t in enumerate(times):
        people = staff_at(world, owner, t, t)  # only people employed when they write
        if not people:
            return None
        authors.append(people[k % len(people)])
    (record.formal if formal else record.informal).add(successor.number)
    key = f"{fact_id}@v{number}"
    event = Event(
        id=f"evt:dense:{key}",
        type="StatusNote",
        timestamp=anchor,
        actors={"author": [rng.choice(staff)]},
        initiative=initiative,
        project=owner,
        deliverable=Deliverable(kind=KIND, medium="document"),
        payload={
            "topic": f"where the {record.attribute.label} of {record.subject_name} stands",
            "required_facts": [fact_id],
            # it states the value and announces nothing: its copies never repeat a change
            "forced_stances": {fact_id: "current_only"},
            # its copies are dated across the version's validity, so the note states
            # only this fact: another fact's value could change before a copy's day
            "only_required": True,
            "dense": {"copies": copies},
        },
    )
    world.add_node(
        Node(
            f"dense:{key}",
            N_DENSE,
            anchor,
            props={
                "fact": fact_id,
                "version": number,
                "value": version.value,
                "copies": copies,
                "formal": formal,
                "event": event.id,
                "times": [t.isoformat() for t in times],
                "authors": authors,
                "corrected_at": successor.valid_from.isoformat(),
            },
        )
    )
    return event


#: the header's date in any surface form (``[messiness] date_format_mix`` may rewrite it)
_HEADER_DATE = re.compile(r"(\*\*Date:\*\* )[^·\n]*?(?= ·|\n|$)")
_HEADER_AUTHOR = re.compile(r"(\*\*Author:\*\* )[^·\n]+")


def dense_copies(original: ProducedArtifact, world: World) -> list[ProducedArtifact]:
    """The near-duplicate copies of a dense anchor note (none for any other artifact)."""
    node = world.get_node(f"dense:{_key_of(original)}")
    if node is None or original.fmt != "markdown" or original.is_binary:
        return []
    props = node.props
    stem, dot, ext = original.path.rpartition(".")
    out: list[ProducedArtifact] = []
    for k, (at, author) in enumerate(zip(props["times"], props["authors"], strict=True)):
        when = datetime.fromisoformat(str(at))
        artifact_id = f"{original.artifact_id}-note-{k + 1:03d}"
        path = f"{stem}-note-{k + 1:03d}.{ext}" if dot else f"{original.path}-note-{k + 1:03d}"
        person = world.get_node(str(author))
        name = str(person.props.get("name", author)) if person is not None else str(author)
        body = _header(original.body, when.date().isoformat(), name)
        node_props = copy.deepcopy(original.node.props)
        node_props.update(
            {
                "path": path,
                "date": when.date().isoformat(),
                "duplicate_of": original.artifact_id,
                "authors": [str(author)],  # the copy's own author, as its edge says
                "reviewers": [],
                "quirks": [{"kind": "duplicate", "original": original.path, "surface": path}],
            }
        )
        edges = [
            Edge(
                f"edge:authored:{author}->{artifact_id}", "authored", str(author), artifact_id, when
            ),
            *(
                Edge(
                    f"edge:expresses:{artifact_id}->{e.dst}",
                    "expresses",
                    artifact_id,
                    e.dst,
                    when,
                )
                for e in original.edges
                if e.type == "expresses"
            ),
            Edge(
                f"edge:duplicate_of:{artifact_id}->{original.artifact_id}",
                "duplicate_of",
                artifact_id,
                original.artifact_id,
                when,
            ),
        ]
        out.append(
            replace(
                original,
                artifact_id=artifact_id,
                path=path,
                body=body,
                node=Node(artifact_id, original.node.type, when, props=node_props, aliases=[]),
                edges=edges,
                mentions=[],
                metadata={},
            )
        )
    return out


def _key_of(artifact: ProducedArtifact) -> str:
    event = str(artifact.node.props.get("event", ""))
    return event.removeprefix("evt:dense:") if event.startswith("evt:dense:") else ""


def _header(body: str, day: str, name: str) -> str:
    """``body`` with its header's date set to ``day`` and its author to ``name``."""
    body = _HEADER_DATE.sub(lambda m: m.group(1) + day, body, count=1)
    author = _HEADER_AUTHOR.search(body)
    if author is None:
        return body
    tail = " " if author.group(0).endswith(" ") else ""
    return body[: author.start()] + author.group(1) + name + tail + body[author.end() :]
