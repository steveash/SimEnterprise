"""Layer B + Layer C: world → scheduler events → grounded markdown corpus (§6, §15-16).

This is the end-to-end render pipeline that turns a populated Layer-A
:class:`~enterprise_sim.core.world.World` into the corpus a run ships:

1. **Layer B (simulate).** Every ``scenario`` initiative the world builder planted
   (:mod:`enterprise_sim.world_builders.builder`) names a registered playbook. For
   each, we fetch the playbook plugin, lower it to an engine
   :class:`~enterprise_sim.core.sim.spec.Scenario`
   (:func:`~enterprise_sim.authoring.lowering.lower_playbook`), re-anchor it onto
   the scenario's concrete project, and run the deterministic
   :class:`~enterprise_sim.core.sim.scheduler.Scheduler` across the config window.
   The scheduler mutates the shared world in place (created nodes + per-person
   calendars) and returns the ordered event journal.

2. **Layer C (produce).** Each event that requested a *deliverable* is rendered by
   the :class:`~enterprise_sim.producers.markdown.MarkdownProducer` against a
   timestamped :class:`WorldView` projection, then applied back to the world so a
   later artifact can cite an earlier one (the verified-reference graph, D16/D32).

**Cache locality (D29).** Producers are driven **clustered by shared prefix** —
all of one scenario's artifacts render consecutively, sharing the stable
company/scenario prompt prefix, and within a scenario in chronological order — so
prompt caching stays warm within its TTL (§16.1). The same clustering is mirrored
on disk: a scenario's files land under ``artifacts/<scenario>/``.

Everything is a pure function of ``(world, config, client)``: scenarios are taken
in id order, events in ``(timestamp, id)`` order, and the world/scheduler are
deterministic in the seed, so the same config + a deterministic backend reproduce
a byte-identical corpus.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from enterprise_sim.assembly.agent_sessions import build_sessions
from enterprise_sim.assembly.code_repo import build_repositories
from enterprise_sim.assembly.messy_docs import apply_document_messiness
from enterprise_sim.assembly.spec_repo import SpecLayout, build_spec_repos, spec_layout
from enterprise_sim.assembly.views import document_view
from enterprise_sim.authoring.lowering import lower_playbook
from enterprise_sim.authoring.sdk import Playbook as SdkPlaybook
from enterprise_sim.core.config import WorldConfig
from enterprise_sim.core.events import Event, EventJournal
from enterprise_sim.core.llm import LLMClient
from enterprise_sim.core.registry import (
    PLAYBOOKS,
    UnknownPluginError,
    load_templates,
)
from enterprise_sim.core.registry.binding import BindingMap
from enterprise_sim.core.sim.calendar import WorkingCalendar
from enterprise_sim.core.sim.scheduler import Scheduler, ValidationIssue
from enterprise_sim.core.sim.spec import Activation, Scenario
from enterprise_sim.core.world import Edge, Node, World
from enterprise_sim.facts import (
    assertion_edges,
    assign_assertions,
    attach,
    build_ledger,
    ledger_graph,
)
from enterprise_sim.facts.contradiction import (
    Contradiction,
    contradiction_threads,
    plan_contradictions,
)
from enterprise_sim.facts.thread_facts import (
    ThreadFact,
    plan_thread_facts,
    thread_artifacts,
)
from enterprise_sim.facts.window_reuse import (
    WindowReuse,
    plan_window_reuse,
    window_artifacts,
)
from enterprise_sim.jobs.control import RunControl, RunPaused
from enterprise_sim.jobs.progress import NullSink, ProgressEvent, ProgressSink
from enterprise_sim.producers.artifact import ProducedArtifact, apply_to_world
from enterprise_sim.producers.chat import ChatProducer
from enterprise_sim.producers.jira import JiraProducer
from enterprise_sim.producers.markdown import MarkdownProducer, ProducerContext
from enterprise_sim.producers.noise import ProseNoise, is_clean
from enterprise_sim.producers.outlook import InviteProducer, OutlookProducer
from enterprise_sim.producers.pptx import PptxProducer
from enterprise_sim.producers.sensitive import SensitivePlanter
from enterprise_sim.producers.word import WordProducer


@runtime_checkable
class _BuildablePlaybook(Protocol):
    """A registered playbook plugin that can rebuild its authoring tree on demand.

    The registry is typed to the lean :class:`~enterprise_sim.core.registry.Playbook`
    protocol (name/vertical/deliverables only); the concrete plugins additionally
    expose this zero-arg ``build`` factory, which is what Layer B needs to lower a
    playbook. Structural-typed so any plugin carrying ``build`` qualifies.
    """

    def build(self) -> SdkPlaybook: ...


__all__ = ["CorpusResult", "RenderEstimate", "build_corpus"]

# KG vocabulary this pipeline reads (mirrors the world builder, §3).
_N_INITIATIVE = "Initiative"
_N_COMPANY = "Company"
_E_UNDER = "under"  # project -> scenario initiative


@dataclass(frozen=True, slots=True)
class RenderEstimate:
    """The pre-render dry-run cost estimate (ARCHITECTURE.md §16.4, D13).

    Computed once the scenarios are scheduled (so the deliverable count is known)
    but *before* any LLM call, this is the gate a large run is checked against: if
    ``estimated_cost_usd`` exceeds the configured ceiling the run aborts here, with
    a clear number, rather than partway through an expensive render.

    Attributes:
        num_artifacts: Total deliverable events that will be rendered.
        estimated_cost_usd: ``num_artifacts`` × per-artifact token estimate, priced.
        input_tokens_each / output_tokens_each / cached_input_tokens_each: The
            per-artifact token assumptions the estimate used (from ``scale`` config).
        model: The model the estimate was priced against.
    """

    num_artifacts: int
    estimated_cost_usd: float
    input_tokens_each: int
    output_tokens_each: int
    cached_input_tokens_each: int
    model: str


@dataclass(frozen=True, slots=True)
class CorpusResult:
    """The output of :func:`build_corpus`: the combined log and rendered files.

    Attributes:
        journal: Every event from every simulated scenario, one append-only log.
        artifacts: The rendered :class:`ProducedArtifact` s, in render order
            (scenario-clustered, then chronological). Empty on a ``dry_run``.
        issues: Soft scheduler validation issues, in scenario order.
        estimate: The pre-render dry-run cost estimate (D13).
    """

    journal: EventJournal
    artifacts: tuple[ProducedArtifact, ...]
    issues: tuple[ValidationIssue, ...] = ()
    estimate: RenderEstimate | None = None


@dataclass(frozen=True, slots=True)
class _ScenarioPlan:
    """One scheduled scenario awaiting render (the unit of render concurrency).

    Carries everything a render task needs and nothing it does not: the scenario's
    own ordered event journal and the cache-friendly :class:`ProducerContext`
    (stable company/scenario prefix + cluster directory). Tasks are independent —
    each renders against a private :meth:`World.copy` — so the render phase fans
    out across plans without sharing mutable state (§16.1, D26).
    """

    initiative_id: str
    journal: EventJournal
    ctx: ProducerContext


class _ProgressCounter:
    """A thread-safe ``done``/``total`` counter shared across concurrent renders.

    The render phase fans scenarios out across a bounded thread pool (§16.1,
    D26); ``artifact`` progress events report a *run-wide* ``done``/``total``
    (not per-scenario), so every renderer increments the same counter.
    """

    def __init__(self, total: int) -> None:
        self._total = total
        self._done = 0
        self._lock = threading.Lock()

    def increment(self) -> tuple[int, int]:
        """Record one more rendered artifact; return the new ``(done, total)``."""
        with self._lock:
            self._done += 1
            return self._done, self._total


def build_corpus(
    world: World,
    config: WorldConfig,
    client: LLMClient,
    *,
    calendar: WorkingCalendar | None = None,
    dry_run: bool = False,
    progress: ProgressSink | None = None,
    control: RunControl | None = None,
) -> CorpusResult:
    """Simulate every scenario in ``world`` and render its full markdown corpus.

    Runs in three phases so the expensive Layer-C render is bounded and gated:

    1. **Schedule (sequential, D26).** Every scenario's deterministic scheduler
       runs in id order, mutating ``world`` in place with its created nodes and
       per-person calendars and yielding its ordered event journal. Scheduling is
       cheap and order-sensitive, so it stays sequential.
    2. **Estimate + gate (D13).** With the frozen schedule the total deliverable
       count is known, so a dry-run cost estimate is computed and checked against
       the configured ceiling *before* any model call — a large run that would
       breach the ceiling raises :class:`CostCeilingExceeded` here. With
       ``dry_run=True`` the function returns after this phase, having rendered
       nothing.
    3. **Render (bounded-concurrent, §16.1).** Scenarios render in parallel,
       capped at ``scale.max_concurrency`` via :meth:`LLMClient.generate_many`.
       Each scenario renders its deliverables sequentially against a private
       :meth:`World.copy` — preserving the intra-scenario reference chain (a later
       artifact can cite an earlier one, D16) and shared-prefix cache locality
       (D29) — and the produced artifacts are merged back into ``world`` in
       deterministic scenario order, so concurrency never changes the result.

    Args:
        world: The populated Layer-A KG (mutated in place by Layer B + C).
        config: The validated run configuration (window + ``scale`` controls).
        client: The LLM client producers render against (a deterministic ``fake``
            client keeps a run network-free and reproducible).
        calendar: Working calendar for all placement arithmetic; a default
            business-hours weekday calendar is used when omitted.
        dry_run: When true, schedule and estimate only — render nothing.
        progress: Optional sink for :class:`~enterprise_sim.jobs.progress.ProgressEvent`\\ s
            (``docs/EXPLORER_RUNS.md`` §3.1); defaults to a no-op sink, so passing
            nothing keeps this function byte-identical to before this parameter
            existed.
        control: Optional cooperative-pause control (§3.2); when given, the render
            phase checks it before each deliverable event and raises
            :class:`~enterprise_sim.jobs.control.RunPaused` if a pause was
            requested. ``None`` (the default) never pauses.
    """
    progress = progress or NullSink()
    calendar = calendar or WorkingCalendar()
    start = datetime.combine(config.simulation.period_start, calendar.day_start)
    end = datetime.combine(config.simulation.period_end, calendar.day_end)

    load_templates(config.plugins)  # idempotent; every playbook, built-ins included.

    company_profile = _company_profile(world)

    # -- Phase 1: schedule every scenario (sequential, deterministic). --------
    progress.emit(ProgressEvent.now("phase", phase="schedule"))
    journal = EventJournal()
    issues: list[ValidationIssue] = []
    plans: list[_ScenarioPlan] = []

    for initiative in _scenario_initiatives(world):
        scenario = _scenario_for(initiative, world)
        if scenario is None:
            continue

        result = Scheduler(world, calendar, root_seed=config.seed).run(
            scenario, start=start, end=end
        )
        issues.extend(result.issues)
        for event in result.journal.ordered():
            journal.append(event)

        plans.append(
            _ScenarioPlan(
                initiative_id=initiative.id,
                journal=result.journal,
                ctx=ProducerContext(
                    company_profile=company_profile,
                    scenario_context=_scenario_context(initiative),
                    artifacts_dir=f"artifacts/{_slug(initiative.id)}",
                    noise=None
                    if is_clean(config.messiness)
                    else ProseNoise(config.messiness, seed=config.seed),
                    formats=format_overrides(config),
                    sensitive=SensitivePlanter(
                        config.privacy.sensitive_rate,
                        seed=config.seed,
                        department=str(initiative.props.get("department", "")),
                    )
                    if config.privacy.sensitive_rate > 0
                    else None,
                    chat_rate=config.chat.rate,
                    seed=config.seed,
                    slack_only=config.pilot.slack_only,
                ),
            )
        )

    # -- Phase 1b: the fact ledger (off unless [facts] per_project > 0). -------
    # Facts and their versions join the KG; each deliverable event learns which
    # facts its document states (payload["facts"]), in global render order.
    ledger = build_ledger(
        world,
        config.facts,
        seed=config.seed,
        start=config.simulation.period_start,
        end=config.simulation.period_end,
    )
    if ledger and config.concurrency.days > 0:
        # concurrent days (facts.concurrency): a mid-day change found by its owner team,
        # and the citing team's work before and after it, planted before the KG is written
        from enterprise_sim.facts.concurrency import plan_concurrency

        planted = plan_concurrency(
            world,
            ledger,
            config.concurrency.days,
            seed=config.seed,
            start=datetime.combine(config.simulation.period_start, datetime.min.time()),
            end=datetime.combine(config.simulation.period_end, datetime.max.time()),
            attributes=config.concurrency.attributes,
            **_owner_restricted(world, config),
        )
        _journal_planted(planted, plans, journal)
    if ledger and config.caveats.count > 0:
        # caveats (facts.caveats): an owner-team document states a value with the
        # exception or adjustment that changes it; never on a concurrent day's fact
        from enterprise_sim.facts.caveats import plan_caveats

        taken = frozenset(
            str(f) for e in journal.ordered() for f in e.payload.get("required_facts", ())
        )
        noted = plan_caveats(
            world,
            ledger,
            config.caveats.count,
            seed=config.seed,
            start=datetime.combine(config.simulation.period_start, datetime.min.time()),
            end=datetime.combine(config.simulation.period_end, datetime.max.time()),
            avoid=taken,
            distractors=config.caveats.distractors,
        )
        _journal_planted(noted, plans, journal)
    if ledger and config.dense_duplicates.tiers:
        # dense near-duplicates (facts.dense): an old value repeated by many notes
        # before a later correction, never on another planter's fact or a closed project
        from enterprise_sim.facts.dense import plan_dense

        taken = frozenset(
            str(f) for e in journal.ordered() for f in e.payload.get("required_facts", ())
        )
        closed = _closed_projects(world, config)
        dense = plan_dense(
            world,
            ledger,
            config.dense_duplicates,
            seed=config.seed,
            start=datetime.combine(config.simulation.period_start, datetime.min.time()),
            end=datetime.combine(config.simulation.period_end, datetime.max.time()),
            avoid=taken,
            closed=closed,
        )
        _journal_planted(dense, plans, journal)
    held_threads: list[ThreadFact] = []
    if ledger and config.thread_facts.count:
        # deciding facts stated only in an owner's reply in a member's thread
        # (facts.thread_facts), held before the spec layout and the assertions draw facts
        held_threads = plan_thread_facts(
            world,
            ledger,
            config.thread_facts.count,
            seed=config.seed,
            start=_window(config)[0],
            end=_window(config)[1],
            avoid=frozenset(
                str(f) for e in journal.ordered() for f in e.payload.get("required_facts", ())
            ),
            closed=_closed_projects(world, config),
        )
    reused_windows: list[WindowReuse] = []
    if ledger and config.window_reuse.count:
        # a Slack window reused in a note, its later version and a sourced answer, with
        # every dependent declared (facts.window_reuse); its facts are held, as above
        reused_windows = plan_window_reuse(
            world,
            ledger,
            config.window_reuse.count,
            seed=config.seed,
            start=_window(config)[0],
            end=_window(config)[1],
            avoid=frozenset(
                str(f) for e in journal.ordered() for f in e.payload.get("required_facts", ())
            ),
            closed=_closed_projects(world, config),
        )
    spec_layout_: SpecLayout | None = None
    pairs: list[Contradiction] = []
    if ledger and config.pilot.spec_repo:
        # a committed spec repository ([pilot]), and channel messages that contradict it
        # (facts.contradiction), planned before the KG is written: an update_spec pair
        # adds a fact version that later documents state
        spec_layout_ = spec_layout(world, ledger, seed=config.seed, start=_window(config)[0])
        pairs = plan_contradictions(
            world,
            ledger,
            spec_layout_,
            config.pilot.contradictions,
            seed=config.seed,
            start=_window(config)[0],
            end=_window(config)[1],
            avoid=frozenset(
                str(f) for e in journal.ordered() for f in e.payload.get("required_facts", ())
            ),
            closed=_closed_projects(world, config),
        )
    if ledger:
        ledger_graph(world, ledger)
        people_of = _people_by_department(world)
        assertions = assign_assertions(
            ledger, journal.ordered(), config.facts, seed=config.seed, people_of=people_of
        )
        attach(journal.ordered(), assertions)

    num_artifacts = sum(_deliverable_count(plan.journal, plan.ctx) for plan in plans)
    progress.emit(
        ProgressEvent.now(
            "scheduled",
            events=len(journal),
            artifacts_total=num_artifacts,
            scenarios=[
                {
                    "id": plan.initiative_id,
                    "artifacts": _deliverable_count(plan.journal, plan.ctx),
                }
                for plan in plans
            ],
        )
    )

    # -- Phase 2: estimate cost and enforce the ceiling before any call (D13). -
    progress.emit(ProgressEvent.now("phase", phase="estimate"))
    estimate = _estimate_render(client, config, num_artifacts)
    progress.emit(
        ProgressEvent.now(
            "estimate",
            artifacts_total=estimate.num_artifacts,
            estimated_cost_usd=estimate.estimated_cost_usd,
            model=estimate.model,
            input_tokens_each=estimate.input_tokens_each,
            output_tokens_each=estimate.output_tokens_each,
        )
    )

    if dry_run:
        return CorpusResult(
            journal=journal,
            artifacts=(),
            issues=tuple(issues),
            estimate=estimate,
        )

    # -- Phase 3: render scenarios under bounded concurrency, then merge. ------
    progress.emit(ProgressEvent.now("phase", phase="render"))
    counter = _ProgressCounter(num_artifacts)
    rendered = client.generate_many(
        [
            _render_task(world, plan, progress=progress, control=control, counter=counter)
            for plan in plans
        ]
    )

    artifacts: list[ProducedArtifact] = []
    for scenario_artifacts in rendered:
        apply_to_world(world, scenario_artifacts)
        artifacts.extend(scenario_artifacts)
    if ledger and config.code.enabled:
        repo = build_repositories(
            world,
            ledger,
            journal,
            end=datetime.combine(config.simulation.period_end, calendar.day_end),
        )
        apply_to_world(world, repo)
        artifacts.extend(repo)
        if config.code.sessions_per_project > 0:
            sessions = build_sessions(
                world, ledger, journal, per_project=config.code.sessions_per_project
            )
            apply_to_world(world, sessions)
            artifacts.extend(sessions)
    if ledger and spec_layout_ is not None:
        specs = build_spec_repos(world, ledger, spec_layout_, start=_window(config)[0])
        specs += contradiction_threads(world, ledger, pairs)
        apply_to_world(world, specs)
        artifacts.extend(specs)
    if ledger and held_threads:
        threads = thread_artifacts(world, ledger, held_threads)
        apply_to_world(world, threads)
        artifacts.extend(threads)
    if ledger and reused_windows:
        windows = window_artifacts(world, ledger, reused_windows)
        apply_to_world(world, windows)
        artifacts.extend(windows)
    if ledger:
        by_id = {event.id: event for event in journal.ordered()}
        for artifact in artifacts:
            source = by_id.get(str(artifact.node.props.get("event", "")))
            if source is not None:
                for edge in assertion_edges(artifact.artifact_id, source):
                    world.add_edge(edge)

    return CorpusResult(
        journal=journal,
        artifacts=tuple(artifacts),
        issues=tuple(issues),
        estimate=estimate,
    )


def _people_by_department(world: World) -> dict[str, tuple[str, ...]]:
    """Display names of each department's people (for owner-style fact values)."""
    out: dict[str, list[str]] = {}
    for node in world.nodes_by_type("Person"):
        name = node.props.get("name")
        if name and "joined_at" not in node.props:
            out.setdefault(str(node.props.get("department", "")), []).append(str(name))
    return {dept: tuple(sorted(names)) for dept, names in out.items()}


def _deliverable_count(journal: EventJournal, ctx: ProducerContext | None = None) -> int:
    """Number of *render tasks* in ``journal`` — one per (deliverable × bound producer).

    A one-to-many fan-out (``backlog`` → ``markdown`` + ``jira``, D6) renders a
    single deliverable event through several producers, each its own LLM render, so
    the cost estimate (D13) counts producers, not events — keeping the pre-render
    estimate equal to the artifact count the run actually produces.
    """
    return sum(
        len(_document_producers(event.deliverable.kind, ctx))
        + (1 if ctx is not None and ctx.wants_chat(event.id) else 0)
        for event in journal.ordered()
        if event.deliverable is not None
    )


def _estimate_render(client: LLMClient, config: WorldConfig, num_artifacts: int) -> RenderEstimate:
    """Price the render up front and trip the ceiling before any call (D13)."""
    scale = config.scale
    estimated = client.dry_run_estimate(
        num_tasks=num_artifacts,
        input_tokens_each=scale.est_input_tokens_per_artifact,
        output_tokens_each=scale.est_output_tokens_per_artifact,
        cached_input_tokens_each=scale.est_cached_input_tokens_per_artifact,
    )
    return RenderEstimate(
        num_artifacts=num_artifacts,
        estimated_cost_usd=estimated,
        input_tokens_each=scale.est_input_tokens_per_artifact,
        output_tokens_each=scale.est_output_tokens_per_artifact,
        cached_input_tokens_each=scale.est_cached_input_tokens_per_artifact,
        model=client.config.model,
    )


def _render_task(
    world: World,
    plan: _ScenarioPlan,
    *,
    progress: ProgressSink,
    control: RunControl | None,
    counter: _ProgressCounter,
) -> Callable[[LLMClient], list[ProducedArtifact]]:
    """Build the closure that renders one scenario in isolation (§16.1, D26).

    The closure copies the frozen ``world`` so its in-render mutations
    (``apply_to_world`` after each artifact, for the reference chain) never touch
    the shared graph or a sibling scenario — making the render order-independent
    and the result deterministic regardless of how the thread pool schedules it.
    """

    def task(client: LLMClient) -> list[ProducedArtifact]:
        return _render_scenario(
            world.copy(),
            plan.journal,
            client,
            plan.ctx,
            progress=progress,
            control=control,
            counter=counter,
            scenario_id=plan.initiative_id,
        )

    return task


# --------------------------------------------------------------------------- #
# Layer B — scenario selection + lowering.
# --------------------------------------------------------------------------- #


def _scenario_initiatives(world: World) -> list[Node]:
    """Return the world's ``scenario`` initiatives, in id order (deterministic)."""
    return [
        node
        for node in world.nodes_by_type(_N_INITIATIVE)
        if node.props.get("type") == "scenario" and node.props.get("playbook")
    ]


def _scenario_for(initiative: Node, world: World) -> Scenario | None:
    """Lower the initiative's playbook to a uniquely-namespaced engine scenario.

    The registered playbook is lowered, then re-keyed so two initiatives running
    the *same* playbook never collide: the scenario takes the initiative id as its
    name (the seed sub-stream + event-id namespace), and every activation id is
    prefixed with it. Each activation is re-anchored onto the initiative's concrete
    project (so emitted events and ``expresses`` edges point at a real node) and
    carries the project/initiative ids in its event payload.

    Returns ``None`` when the named playbook is not registered — a soft skip rather
    than failing the whole run.
    """
    name = str(initiative.props["playbook"])
    try:
        plugin = PLAYBOOKS.get(name)
    except UnknownPluginError:
        return None
    if not isinstance(plugin, _BuildablePlaybook):
        return None

    base = lower_playbook(plugin.build())
    anchor = _project_for(initiative, world)
    activations = tuple(_rekey_activation(act, initiative.id, anchor) for act in base.activations)
    return Scenario(name=initiative.id, activations=activations)


def _rekey_activation(act: Activation, scenario_id: str, anchor: str | None) -> Activation:
    """Namespace an activation under its scenario and re-anchor it on the project."""
    params = dict(act.params)
    if anchor is not None:
        params.setdefault("project", anchor)
    params.setdefault("initiative", scenario_id)
    return replace(
        act,
        id=f"{scenario_id}:{act.id}",
        anchor=anchor if anchor is not None else act.anchor,
        params=params,
    )


def _project_for(initiative: Node, world: World) -> str | None:
    """The concrete project anchored under ``initiative`` (its ``under`` source)."""
    incoming = world.in_edges(initiative.id, _E_UNDER)
    if incoming:
        return incoming[0].src
    return None


# --------------------------------------------------------------------------- #
# Layer C — render the deliverable events to grounded markdown.
# --------------------------------------------------------------------------- #


# The ``deliverable.kind → producer`` binding (§4, D4/D5). ``markdown`` is the
# catch-all default; the document kinds the ``word`` producer declares it
# ``handles`` (``status_report``/``design_doc``) are rebound to it, with the
# simulator untouched. The ``backlog`` kind is bound **one-to-many** to
# ``markdown`` *and* ``jira`` — the multi-modal fan-out (D6): one event renders both
# a narrative markdown twin and a Jira issue. Producer instances are stateless and
# reused across the run.
_Producer = MarkdownProducer | WordProducer | JiraProducer | PptxProducer | OutlookProducer
_PRODUCERS: dict[str, _Producer] = {
    MarkdownProducer.name: MarkdownProducer(),
    WordProducer.name: WordProducer(),
    JiraProducer.name: JiraProducer(),
    PptxProducer.name: PptxProducer(),
    OutlookProducer.name: OutlookProducer(),
    InviteProducer.name: InviteProducer(),
}

_CHAT = ChatProducer()

#: ``[formats]`` switch -> (kit kinds it rebinds, producer name).
_FORMAT_SWITCHES: dict[str, tuple[tuple[str, ...], str]] = {
    "decks": (("business_review", "board_pack", "launch_plan"), PptxProducer.name),
    "email": (
        (
            "escalation_note",
            "incident_comms",
            "offer_approval",
            "pricing_exception",
            "purchase_request",
        ),
        OutlookProducer.name,
    ),
    "invites": (("forecast_call", "csat_review", "access_review"), InviteProducer.name),
}


def _owner_restricted(world: World, config: WorldConfig) -> dict[str, frozenset[str]]:
    """The planner's project limits for ``[concurrency] owner_restricted`` (else none).

    Owners come from the restricted projects of ``[access]``, chosen by the same function
    the reader lists use (``exporters.access.restricted_projects``), so the two always
    agree. Needers are never restricted or walled.
    """
    if not config.concurrency.owner_restricted:
        return {}
    from enterprise_sim.exporters.access import restricted_projects

    projects: dict[str, dict[str, Any]] = {
        n.id: {"type": "Project", "props": dict(n.props)} for n in world.nodes_by_type("Project")
    }
    restricted = restricted_projects(projects, {"access": config.access.model_dump()})
    walled = {pid for pid, n in projects.items() if n["props"].get("walled")}
    return {
        "owners_only": frozenset(restricted),
        "needers_never": frozenset(restricted | walled),
    }


def _window(config: WorldConfig) -> tuple[datetime, datetime]:
    """The simulation window as times: its first day's start, its last day's end."""
    return (
        datetime.combine(config.simulation.period_start, datetime.min.time()),
        datetime.combine(config.simulation.period_end, datetime.max.time()),
    )


def _closed_projects(world: World, config: WorldConfig) -> frozenset[str]:
    """Restricted (``[access]``) and walled projects: a planter writes no open note in them."""
    from enterprise_sim.exporters.access import restricted_projects

    projects: dict[str, dict[str, Any]] = {
        n.id: {"type": "Project", "props": dict(n.props)} for n in world.nodes_by_type("Project")
    }
    restricted = restricted_projects(projects, {"access": config.access.model_dump()})
    walled = {pid for pid, n in projects.items() if n["props"].get("walled")}
    return frozenset(restricted | walled)


def _journal_planted(
    events: list[Event], plans: list[_ScenarioPlan], journal: EventJournal
) -> None:
    """Add planted events (``facts.concurrency``, ``facts.caveats``) to the journal.

    The one way a planted event enters a world. Each names its project among its
    ``subjects``, as a scheduled event does, so its documents carry the ``expresses``
    edge that the reader lists' project and walled rules key on: a planted document of
    a restricted or walled project is restricted like every other document of it.
    """
    by_initiative = {plan.initiative_id: plan for plan in plans}
    for event in events:
        if event.project is None:
            raise ValueError(f"{event.id}: a planted event names no project")
        if event.project not in event.subjects:
            event.subjects.insert(0, event.project)
        plan = by_initiative.get(event.initiative or "")
        if plan is None:
            continue
        journal.append(event)
        plan.journal.append(event)


def format_overrides(config: WorldConfig) -> tuple[tuple[str, str], ...]:
    """The ``[formats]`` rebindings of ``config``, as ``(kind, producer)`` pairs."""
    pairs: list[tuple[str, str]] = []
    for switch, (kinds, producer) in _FORMAT_SWITCHES.items():
        if getattr(config.formats, switch):
            pairs.extend((kind, producer) for kind in kinds)
    return tuple(sorted(pairs))


_BINDING = BindingMap(default=MarkdownProducer.name)
for _kind in WordProducer.handles:
    _BINDING.bind(_kind, WordProducer.name)
# The fan-out demo (D6): a groomed backlog renders to markdown *and* jira at once.
_BINDING.bind("backlog", MarkdownProducer.name, JiraProducer.name)


def _producer_for(kind: str) -> _Producer:
    """Resolve a deliverable kind to its *primary* producer (binding map, D4)."""
    return _PRODUCERS[_BINDING.producer_names(kind)[0]]


def _producers_for(kind: str, overrides: tuple[tuple[str, str], ...] = ()) -> list[_Producer]:
    """Resolve a deliverable kind to *every* producer bound to it (fan-out, D6).

    A one-to-many binding (``backlog`` → ``markdown`` + ``jira``) renders one event
    through each bound producer in declared order, so the fan-out is deterministic.
    A ``[formats]`` override replaces the binding of its kind with one producer.
    """
    for bound_kind, producer in overrides:
        if bound_kind == kind:
            return [_PRODUCERS[producer]]
    return [_PRODUCERS[name] for name in _BINDING.producer_names(kind)]


def _document_producers(kind: str, ctx: ProducerContext | None) -> list[_Producer]:
    """The producers of a deliverable's documents: none for a Slack-only team."""
    if ctx is not None and ctx.slack_only:
        return []
    return _producers_for(kind, ctx.formats if ctx else ())


def _render_scenario(
    world: World,
    journal: EventJournal,
    client: LLMClient,
    ctx: ProducerContext,
    *,
    progress: ProgressSink,
    control: RunControl | None,
    counter: _ProgressCounter,
    scenario_id: str,
) -> list[ProducedArtifact]:
    """Render one scenario's deliverable events, applying each back to the world.

    Each deliverable kind is routed through the binding map to its producer(s)
    (document kinds → ``word`` ``.docx``; ``backlog`` → ``markdown`` + ``jira``
    fan-out; everything else → ``markdown``). Only events that requested a
    deliverable become files; comments/commits and milestone-only steps live on as
    threading + KG facts. A fan-out renders every bound producer against the *same*
    pre-event view, then applies all its artifacts together so the modalities are
    siblings, not a chain. Events render in ``(timestamp, id)`` order and each
    event's artifacts are applied to the world before the next renders, so a later
    artifact can cite an earlier one (D16/D32).

    Before each deliverable event, ``control.should_pause()`` (if a control was
    given) is checked and :class:`~enterprise_sim.jobs.control.RunPaused` raised
    if a pause was requested (§3.2) — cooperative: whatever this scenario already
    rendered stays applied and cached, only the *remaining* events are skipped.
    After each rendered artifact, an ``artifact`` progress event is emitted
    (§3.1), reading the client's live, thread-safe
    :class:`~enterprise_sim.core.llm.client.CostTracker` for the running segment
    totals.
    """
    rendered: list[ProducedArtifact] = []
    for event in journal.ordered():
        if event.deliverable is None:
            continue
        if control is not None and control.should_pause():
            raise RunPaused()
        view = document_view(world, event)
        producers = _document_producers(event.deliverable.kind, ctx)
        produced = [producer.produce(event, view, client, ctx) for producer in producers]
        if ctx.wants_chat(event.id):
            produced.append(_CHAT.produce(event, view, client, ctx))
        if ctx.sensitive is not None:
            for artifact in produced:
                labels = ctx.sensitive.labels(artifact.artifact_id)
                if labels:
                    artifact.node.props["sensitive"] = labels
                    for label in labels:
                        artifact.edges.append(
                            Edge(
                                f"edge:mentions_sensitive:{artifact.artifact_id}->{label['entity']}",
                                "mentions_sensitive",
                                artifact.artifact_id,
                                label["entity"],
                                event.timestamp,
                                props={"category": label["category"]},
                            )
                        )
        if ctx.noise is not None:
            produced += apply_document_messiness(produced, ctx.noise)
        if event.payload.get("dense"):  # facts.dense: the anchor note's near-duplicates
            from enterprise_sim.facts.dense import dense_copies

            produced += [c for a in list(produced) for c in dense_copies(a, world)]
        apply_to_world(world, produced)
        rendered.extend(produced)
        cost = client.cost
        names = [p.name for p in producers] + (["chat"] if ctx.wants_chat(event.id) else [])
        for producer_name, artifact in zip(names, produced[: len(names)], strict=True):
            done, total = counter.increment()
            progress.emit(
                ProgressEvent.now(
                    "artifact",
                    scenario_id=scenario_id,
                    event_id=event.id,
                    producer=producer_name,
                    path=artifact.path,
                    cached=artifact.cache_hit,
                    done=done,
                    total=total,
                    cost_usd_segment=cost.total_cost_usd,
                    calls=cost.calls,
                    cache_hits=cost.cache_hits,
                    usage=cost.total_usage.to_dict(),
                )
            )
    return rendered


# --------------------------------------------------------------------------- #
# Stable prompt-prefix blocks (the cacheable D29 prefix).
# --------------------------------------------------------------------------- #


def _company_profile(world: World) -> str:
    """The company-wide stable prompt block (cached across every artifact, §16.1)."""
    companies = world.nodes_by_type(_N_COMPANY)
    if not companies:
        return ""
    node = companies[0]
    name = node.props.get("name", node.id)
    vertical = node.props.get("vertical", "")
    size = node.props.get("size", "")
    line = f"Company: {name}"
    if vertical or size:
        line += f" ({', '.join(p for p in (vertical, size) if p)})"
    description = node.props.get("description")
    if description:
        line += f". {description}"
    return line


def _scenario_context(initiative: Node) -> str:
    """The per-scenario stable prompt block (cached across its artifacts, §16.1)."""
    name = initiative.props.get("name", initiative.id)
    playbook = initiative.props.get("playbook", "")
    block = f"Scenario: {name}"
    if playbook:
        block += f" (playbook: {playbook})"
    return block + "."


def _slug(value: str) -> str:
    """A filesystem-safe lowercase slug (shared shape with the producer's slugger)."""
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "scenario"
