"""A team's committed spec repository (``[pilot] spec_repo``).

A team that decides in chat records its decisions in files: a working agreement
(``AGENTS.md``) and architecture decision records. For every project with a fact
ledger, :func:`spec_layout` picks the ADRs: one per decision or policy fact whose value
is one of a fixed set of options and that holds exactly one value over the whole horizon,
so the ADR is true at every commit. Each ADR names a rejected alternative, a value the
fact never takes. :func:`build_spec_repos` writes, under
``artifacts/<scenario>/specs/``:

* ``AGENTS.md``: where decisions are discussed and recorded, and who records them;
* ``docs/adr/NNNN-<attribute>.md``: the decision (``asserts`` stance ``current`` at the
  initial commit), its production scope and the rejected alternative. An ADR that a
  later decision supersedes (``facts.contradiction``'s ``update_spec``) says so in its
  status line, and the superseding ADR states the new value (stance ``update``);
* ``commits.jsonl``: one line per commit (sha, date, author, message, files), so a
  reader can attach the repository at a fixed commit.

A pure function of the world, the ledger and the plans; no model call.
"""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

from enterprise_sim.core.world import Edge, Node, World
from enterprise_sim.facts.catalog import Context
from enterprise_sim.facts.ledger import FactRecord, Ledger
from enterprise_sim.producers.artifact import ProducedArtifact

__all__ = ["Adr", "SpecLayout", "build_spec_repos", "channel_of", "lead_of", "spec_layout"]

_KINDS = frozenset({"decision", "policy"})
SCOPE = "production"


@dataclass(frozen=True, slots=True)
class Adr:
    """One accepted decision record: its number, fact, value and rejected alternative."""

    number: int
    fact: str
    value: str
    rejected: str


@dataclass(slots=True)
class SpecLayout:
    """Every project's ADRs, and the supersessions planted later (number -> ADR)."""

    adrs: dict[str, list[Adr]] = field(default_factory=dict)  # project -> its ADRs
    #: project -> [(superseded ADR number, new ADR number, new version number, at)]
    superseded: dict[str, list[tuple[int, int, int, datetime]]] = field(default_factory=dict)

    def adr_of(self, fact_id: str) -> tuple[str, Adr] | None:
        for project, adrs in self.adrs.items():
            for adr in adrs:
                if adr.fact == fact_id:
                    return project, adr
        return None

    def next_number(self, project: str) -> int:
        used = [a.number for a in self.adrs.get(project, ())]
        used += [new for _, new, _, _ in self.superseded.get(project, ())]
        return max(used, default=0) + 1


def _slug(text: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in text.lower()).strip("-")


def lead_of(world: World, project: str) -> str | None:
    """The project's lead (its ``member_of`` edge with role ``lead``), who owns its specs."""
    for edge in world.in_edges(project, "member_of"):
        if edge.props.get("role") == "lead":
            return edge.src
    return None


def channel_of(record: FactRecord) -> str:
    """The team channel, as the chat producer names it (``#<department>``)."""
    return f"#{(record.department or 'team').replace('_', '-')}"


def _rejected(record: FactRecord, seed: int) -> str | None:
    """A value the fact never takes over the horizon: the ADR's rejected alternative."""
    rng = random.Random(f"{seed}\x00rejected\x00{record.id}")
    first = record.versions[0]
    ctx = Context(start=first.valid_from.date(), end=first.valid_from.date(), people=())
    for _ in range(24):
        value = record.attribute.mutate(rng, first.value, ctx)
        if value not in record.horizon_values and value != first.value:
            return value
    return None


def spec_layout(world: World, ledger: Ledger, *, seed: int, start: datetime) -> SpecLayout:
    """The ADRs of every project (numbered by attribute name), before any plan changes them."""
    layout = SpecLayout()
    for project_id, fact_ids in sorted(ledger.by_project.items()):
        if world.get_node(project_id) is None or lead_of(world, project_id) is None:
            continue
        adrs: list[Adr] = []
        for fact_id in sorted(fact_ids, key=lambda f: ledger.facts[f].attribute.name):
            if fact_id in ledger.held:  # stated only by its planter (facts.thread_facts)
                continue
            record = ledger.facts[fact_id]
            attr = record.attribute
            if attr.kind not in _KINDS or not attr.draw.__qualname__.startswith("_choice"):
                continue
            if len(record.versions) != 1 or record.versions[0].valid_from > initial_commit_at(
                start
            ):
                continue
            rejected = _rejected(record, seed)
            if rejected is None:
                continue
            adrs.append(Adr(len(adrs) + 1, fact_id, record.versions[0].value, rejected))
        if adrs:
            layout.adrs[project_id] = adrs
    return layout


def commit_sha(project: str, message: str, at: datetime) -> str:
    """A commit's sha: a digest of what it records, so the same world gives the same sha."""
    return hashlib.sha1(f"{project}\x00{at.isoformat()}\x00{message}".encode()).hexdigest()


def initial_commit_at(start: datetime) -> datetime:
    return datetime.combine(start.date(), time(9, 0))


def build_spec_repos(
    world: World, ledger: Ledger, layout: SpecLayout, *, start: datetime
) -> list[ProducedArtifact]:
    """Every project's spec repository files (see the module docstring)."""
    produced: list[ProducedArtifact] = []
    first = initial_commit_at(start)
    for project_id, adrs in sorted(layout.adrs.items()):
        project = world.get_node(project_id)
        lead = lead_of(world, project_id)
        if project is None or lead is None:
            continue
        lead_node = world.get_node(lead)
        lead_name = str(lead_node.props.get("name", lead)) if lead_node is not None else lead
        name = str(project.props.get("name", project_id))
        scenario = next((e.dst for e in world.out_edges(project_id, "under")), project_id)
        base = f"artifacts/{_slug(scenario)}/specs"
        prefix = f"artifact:specs:{project_id.split(':', 1)[-1]}"
        channel = channel_of(ledger.facts[adrs[0].fact])
        superseded = {
            old: (new, n, at) for old, new, n, at in layout.superseded.get(project_id, ())
        }
        commits: list[dict[str, object]] = []
        initial_files = ["AGENTS.md"]

        agents = (
            f"# {name}: working agreement\n\n"
            f"Decisions are discussed in {channel} and recorded as ADRs under docs/adr/. "
            f"Each ADR applies to {SCOPE} unless it says otherwise. To change one, propose it "
            f"in {channel}; {lead_name} records the decision and supersedes the ADR.\n"
        )
        produced.append(
            _artifact(
                f"{prefix}:agents",
                f"{base}/AGENTS.md",
                "working_agreement",
                f"{name} working agreement",
                agents,
                first,
                project_id,
                lead,
                [],
            )
        )
        for adr in adrs:
            record = ledger.facts[adr.fact]
            attr = record.attribute
            path = f"docs/adr/{adr.number:04d}-{_slug(attr.name)}.md"
            initial_files.append(path)
            status = "accepted"
            if adr.number in superseded:
                new, _, at = superseded[adr.number]
                status = f"superseded by ADR-{new:04d} ({at.date().isoformat()})"
            body = _adr_body(adr.number, record, adr.value, status, first, lead_name)
            body += f"\n## Rejected alternatives\n\n{rejected_sentence(record, adr.rejected)}\n"
            aid = f"{prefix}:adr:{adr.number:04d}"
            produced.append(
                _artifact(
                    aid,
                    f"{base}/{path}",
                    "adr",
                    f"ADR-{adr.number:04d}",
                    body,
                    first,
                    project_id,
                    lead,
                    [_asserts(aid, record, "current", 1, first)],
                )
            )
        commits.append(
            _commit(project_id, "Record the accepted ADRs", first, lead_name, initial_files)
        )
        for old, (new, number, at) in sorted(superseded.items()):
            record = ledger.facts[next(a.fact for a in adrs if a.number == old)]
            attr = record.attribute
            when = datetime.combine((at + timedelta(days=1)).date(), time(11, 0))
            path = f"docs/adr/{new:04d}-{_slug(attr.name)}.md"
            body = _adr_body(
                new, record, record.versions[number - 1].value, "accepted", when, lead_name
            )
            body += (
                f"\nSupersedes ADR-{old:04d}, which recorded {record.versions[number - 2].value}.\n"
            )
            aid = f"{prefix}:adr:{new:04d}"
            produced.append(
                _artifact(
                    aid,
                    f"{base}/{path}",
                    "adr",
                    f"ADR-{new:04d}",
                    body,
                    when,
                    project_id,
                    lead,
                    [_asserts(aid, record, "update", number, when)],
                )
            )
            old_path = f"docs/adr/{old:04d}-{_slug(attr.name)}.md"
            commits.append(
                _commit(
                    project_id,
                    f"ADR-{new:04d}: supersede ADR-{old:04d}",
                    when,
                    lead_name,
                    [path, old_path],
                )
            )
        log = "".join(json.dumps(c, sort_keys=True) + "\n" for c in commits)
        produced.append(
            _artifact(
                f"{prefix}:commits",
                f"{base}/commits.jsonl",
                "commit_log",
                f"{name} spec commits",
                log,
                first,
                project_id,
                lead,
                [],
            )
        )
    return produced


def rejected_sentence(record: FactRecord, rejected: str) -> str:
    """The ADR's rule against the rejected alternative, as the ADR states it."""
    return (
        f"We will never use {rejected} as the {record.attribute.label} of "
        f"{record.subject_name} in {SCOPE}."
    )


def _adr_body(
    number: int, record: FactRecord, value: str, status: str, at: datetime, owner: str
) -> str:
    attr = record.attribute
    decision = attr.state(attr.current[0], subject=record.subject_name, value=value)
    return (
        f"# ADR-{number:04d}: the {attr.label} of {record.subject_name}\n\n"
        f"- Status: {status}\n"
        f"- Date: {at.date().isoformat()}\n"
        f"- Scope: {SCOPE}\n"
        f"- Owner: {owner}\n\n"
        f"## Decision\n\n{decision}\n"
    )


def _commit(
    project: str, message: str, at: datetime, author: str, files: list[str]
) -> dict[str, object]:
    return {
        "sha": commit_sha(project, message, at),
        "date": at.strftime("%Y-%m-%dT%H:%M:%S"),
        "author": author,
        "message": message,
        "files": sorted(files),
    }


def _asserts(artifact_id: str, record: FactRecord, stance: str, number: int, at: datetime) -> Edge:
    version = record.versions[number - 1]
    return Edge(
        f"edge:asserts:{artifact_id}->{record.id}@v{number}",
        "asserts",
        artifact_id,
        record.id,
        at,
        props={
            "stance": stance,
            "value": version.value,
            "true_version": record.version_at(at).number,
            "stated_version": number,
            "cited": False,
        },
    )


def _artifact(
    artifact_id: str,
    path: str,
    kind: str,
    title: str,
    body: str,
    at: datetime,
    project: str,
    author: str,
    asserts: list[Edge],
) -> ProducedArtifact:
    node = Node(
        artifact_id,
        "Artifact",
        at,
        props={
            "kind": kind,
            "medium": "document",
            "title": title,
            "path": path,
            "date": at.date().isoformat(),
            "authors": [author],
            "reviewers": [],
        },
        aliases=[],
    )
    edges = [
        Edge(f"edge:authored:{author}->{artifact_id}", "authored", author, artifact_id, at),
        Edge(f"edge:expresses:{artifact_id}->{project}", "expresses", artifact_id, project, at),
        *asserts,
    ]
    return ProducedArtifact(
        artifact_id=artifact_id,
        path=path,
        fmt="markdown" if path.endswith(".md") else "code",
        body=body,
        node=node,
        edges=edges,
        metadata={"artifact_id": artifact_id, "path": path},
    )
