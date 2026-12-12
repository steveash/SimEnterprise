"""Deciding facts stated only in a reply in another member's thread (``[thread_facts]``).

A member starts a thread in the team channel with a fact's question. A second member
of the project answers in a reply, and the starter thanks them in a second reply. The
answer is the only artifact in the corpus that states the fact. A grader that attributes
the fact to the thread's starter, or to the thread's last poster, gets the wrong person.
The answerers differ from thread to thread where the staff allows, so no one person is
the right guess for every fact.

:func:`plan_thread_facts` picks ``count`` facts of open projects and puts them in the
ledger's ``held`` set, so no deliverable draws them (``facts.ledger._pool``). It picks
only facts that:

* hold one value over the whole horizon, so there is no change for anyone to announce;
* no repository file or agent session states (not a repository config key);
* no other planter has taken.

The spec repository (``assembly.spec_repo``) skips held facts too. Each thread is a
``ThreadFact`` gold node, and :func:`thread_artifacts` writes it as one chat file in the
chat producer's line format: the root message, the answer (the one ``asserts`` edge),
then the starter's thanks. Its project's registry table has no row of the fact
(``worlds.slice.project_registry`` skips a ``held`` Fact node). The knowledge layer
(``worlds.thread_layer``) refuses a held fact that anything else states. Plans run
before assertions are assigned.
A pure function of ``(world, ledger, config, seed)``.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from enterprise_sim.assembly.code_repo import _CONFIG_KEYS
from enterprise_sim.assembly.spec_repo import channel_of
from enterprise_sim.core.world import Edge, Node, World
from enterprise_sim.facts.ledger import FactRecord, Ledger
from enterprise_sim.facts.planting import staff_at
from enterprise_sim.producers.artifact import ProducedArtifact

__all__ = [
    "N_THREAD_FACT",
    "ThreadFact",
    "held_candidates",
    "plan_thread_facts",
    "thread_artifacts",
    "thread_id",
    "texts",
]

N_THREAD_FACT = "ThreadFact"
_REPLY_AFTER = timedelta(minutes=41)
_THANKS_AFTER = timedelta(minutes=12)


@dataclass(frozen=True, slots=True)
class ThreadFact:
    """One planted thread: who asked, who answered with the fact, and when."""

    key: str
    fact: str
    project: str
    value: str
    asker: str
    answerer: str
    at: datetime
    reply_at: datetime
    thanks_at: datetime


def plan_thread_facts(
    world: World,
    ledger: Ledger,
    count: int,
    *,
    seed: int,
    start: datetime,
    end: datetime,
    avoid: frozenset[str] = frozenset(),
    closed: frozenset[str] = frozenset(),
) -> list[ThreadFact]:
    """Plant ``count`` threads (fewer if too few facts qualify); hold their facts."""
    if count <= 0:
        return []
    rng = random.Random(f"{seed}\x00thread-facts")
    candidates = held_candidates(world, ledger, avoid=avoid, closed=closed)
    rng.shuffle(candidates)
    # spread the threads over the projects: at most an even share each
    share = -(-count // max(1, len({project for project, _ in candidates})))
    first = start + timedelta(days=5)
    span = (end - timedelta(days=10)) - first
    planned: list[ThreadFact] = []
    used_projects: dict[str, int] = {}
    answered: set[str] = set()  # who has answered a thread so far
    for project, fact_id in candidates:
        if len(planned) >= count or span <= timedelta(0):
            break
        record = ledger.facts[fact_id]
        if used_projects.get(project, 0) >= share:
            continue
        k = len(planned)
        day = first + span * (k + 1) / (count + 1)
        at = datetime.combine(day.date(), time(14, 0)) + timedelta(minutes=11 * k % 45)
        reply_at = at + _REPLY_AFTER
        thanks_at = reply_at + _THANKS_AFTER
        if record.versions[0].valid_from > at:
            continue
        staff = staff_at(world, project, at, thanks_at)
        if len(staff) < 2:
            continue
        answerer = rng.choice([p for p in staff if p not in answered] or staff)
        members = [p for p in staff if p != answerer]
        pair = ThreadFact(
            key=f"thread-fact:{fact_id}",
            fact=fact_id,
            project=project,
            value=record.versions[0].value,
            asker=rng.choice(members),
            answerer=answerer,
            at=at,
            reply_at=reply_at,
            thanks_at=thanks_at,
        )
        planned.append(pair)
        used_projects[project] = used_projects.get(project, 0) + 1
        answered.add(answerer)
        ledger.held.add(fact_id)
        question, reply, thanks = texts(record)
        world.add_node(
            Node(
                pair.key,
                N_THREAD_FACT,
                at,
                props={
                    "fact": fact_id,
                    "project": project,
                    "value": pair.value,
                    "asker": pair.asker,
                    "answerer": pair.answerer,
                    "at": at.isoformat(),
                    "reply_at": reply_at.isoformat(),
                    "thanks_at": thanks_at.isoformat(),
                    "thread": thread_id(pair),
                    "question_text": question,
                    "reply_text": reply,
                    "thanks_text": thanks,
                },
            )
        )
    return planned


def held_candidates(
    world: World,
    ledger: Ledger,
    *,
    avoid: frozenset[str] = frozenset(),
    closed: frozenset[str] = frozenset(),
) -> list[tuple[str, str]]:
    """``(project, fact)`` pairs a planter may hold, sorted. A fact qualifies when:

    * its project is open and in the world;
    * no other planter took it, and none holds it yet;
    * it holds one value over the whole horizon;
    * no repository file or agent session states it (not a repository config key)."""
    return [
        (project, fact_id)
        for project, fact_ids in sorted(ledger.by_project.items())
        if project not in closed and world.get_node(project) is not None
        for fact_id in sorted(fact_ids)
        if fact_id not in avoid
        and fact_id not in ledger.held
        and len(ledger.facts[fact_id].versions) == 1
        and ledger.facts[fact_id].attribute.name not in _CONFIG_KEYS
    ]


def thread_id(pair: ThreadFact) -> str:
    return f"artifact:thread-fact:{pair.fact.split(':', 1)[-1]}"


def texts(record: FactRecord) -> tuple[str, str, str]:
    """The starter's question, the answer and the starter's thanks."""
    attr, subject = record.attribute, record.subject_name
    question = attr.question.format(subject=subject)
    value = record.versions[0].value
    answer = attr.state(attr.current[0], subject=subject, value=value)
    return (
        f"Before I finish the plan for {subject}: {question}",
        f"Answering here so it is in one place: {answer}",
        "Thanks, I will plan with that.",
    )


def thread_artifacts(
    world: World, ledger: Ledger, planned: list[ThreadFact]
) -> list[ProducedArtifact]:
    """Each planted thread as one chat file: the question, the answer, the thanks."""
    out: list[ProducedArtifact] = []
    for pair in planned:
        record = ledger.facts[pair.fact]
        question, reply, thanks = texts(record)
        channel = channel_of(record)
        scenario = next((e.dst for e in world.out_edges(pair.project, "under")), pair.project)
        base = "artifacts/" + "".join(ch if ch.isalnum() else "-" for ch in scenario.lower()).strip(
            "-"
        )
        slug = "".join(ch if ch.isalnum() else "-" for ch in pair.fact.split(":", 1)[-1])
        path = f"{base}/thread-{slug}.chat.jsonl"
        root = pair.at.strftime("%Y-%m-%dT%H:%M:%S")
        lines = [
            {
                "ts": at.strftime("%Y-%m-%dT%H:%M:%S"),
                "channel": channel,
                "user": _name(world, who),
                "thread": root,
                "text": text,
            }
            for who, at, text in (
                (pair.asker, pair.at, question),
                (pair.answerer, pair.reply_at, reply),
                (pair.asker, pair.thanks_at, thanks),
            )
        ]
        aid = thread_id(pair)
        node = Node(
            aid,
            "Artifact",
            pair.at,
            props={
                "kind": "chat_thread",
                "medium": "chat",
                "title": f"{channel} thread: {record.attribute.label} of {record.subject_name}",
                "path": path,
                "date": pair.at.date().isoformat(),
                "authors": [pair.asker, pair.answerer],
                "reviewers": [],
                "channel": channel,
            },
            aliases=[],
        )
        version = record.versions[0]
        edges = [
            Edge(f"edge:authored:{pair.asker}->{aid}", "authored", pair.asker, aid, pair.at),
            Edge(
                f"edge:authored:{pair.answerer}->{aid}",
                "authored",
                pair.answerer,
                aid,
                pair.reply_at,
            ),
            Edge(f"edge:expresses:{aid}->{pair.project}", "expresses", aid, pair.project, pair.at),
            Edge(
                f"edge:asserts:{aid}->{record.id}@v1",
                "asserts",
                aid,
                record.id,
                pair.reply_at,
                props={
                    "stance": "current",
                    "value": version.value,
                    "true_version": record.version_at(pair.reply_at).number,
                    "stated_version": 1,
                    "cited": False,
                },
            ),
        ]
        out.append(
            ProducedArtifact(
                artifact_id=aid,
                path=path,
                fmt="chat",
                body="".join(json.dumps(line, sort_keys=True) + "\n" for line in lines),
                node=node,
                edges=edges,
                metadata={"artifact_id": aid, "path": path, "channel": channel},
            )
        )
    return out


def _name(world: World, person: str) -> str:
    node = world.get_node(person)
    return str(node.props.get("name", person)) if node is not None else person
