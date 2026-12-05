"""What is believed when: the one rule every reader of a fact's versions follows.

A fact's versions are numbered in the order they were recorded. A version can later be
found to be an error (``retracted_at``): it was believed from its ``valid_from`` until
its retraction, and from then on the latest earlier version not itself retracted is
believed again. So the numbered order is not the order of belief, and two questions
need this module rather than ``versions[n - 1]`` / ``versions[n + 1]``:

* **believed at a time** (:func:`believed_at`): the version a reader holds then;
* **the effective chain** (:func:`predecessor`, :func:`successor`): which version a
  change replaced, and which change replaced a version. A change replaces the version
  believed just before it, which after a retraction is the restored one: v1, v2
  (retracted), v3 makes v3 replace v1. A retracted version is replaced by nothing (its
  retraction ended it) and is never a version a later change replaced.

Works on the ledger's :class:`~enterprise_sim.facts.ledger.Version` and, through
:func:`from_props`, on exported ``FactVersion`` props (ISO strings), so the world
builder and every reader of an export answer the same way.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

__all__ = [
    "Believable",
    "PropsVersion",
    "believed_at",
    "believed_before",
    "effective_chain",
    "from_props",
    "parse_time",
    "predecessor",
    "successor",
]


class Believable(Protocol):
    @property
    def number(self) -> int: ...

    @property
    def valid_from(self) -> datetime: ...

    @property
    def retracted_at(self) -> datetime | None: ...


def parse_time(text: object) -> datetime:
    """An ISO time as a naive UTC time (the ledger's own times are naive).

    ``Z`` and ``+00:00`` are the same instant; an offset is converted to UTC, so every
    spelling of a time compares with every other. A date alone is its midnight.
    """
    parsed = datetime.fromisoformat(str(text).removesuffix("Z"))
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


@dataclass(frozen=True, slots=True)
class PropsVersion:
    """An exported ``FactVersion``'s props, read for belief (``props`` kept as given)."""

    number: int
    valid_from: datetime
    retracted_at: datetime | None
    props: Mapping[str, Any]


def from_props(versions: Iterable[Mapping[str, Any]]) -> list[PropsVersion]:
    """Exported version props (``version``, ``valid_from``, ``retracted_at``), oldest first."""
    out = [
        PropsVersion(
            number=int(v["version"]),
            valid_from=parse_time(v["valid_from"]),
            retracted_at=parse_time(v["retracted_at"]) if v.get("retracted_at") else None,
            props=v,
        )
        for v in versions
    ]
    return sorted(out, key=lambda v: v.number)


def _held(version: Believable, at: datetime, *, strict: bool) -> bool:
    started = version.valid_from < at if strict else version.valid_from <= at
    if not started:
        return False
    retracted = version.retracted_at
    if retracted is None:
        return True
    return retracted >= at if strict else retracted > at


def believed_at[V: Believable](versions: Sequence[V], at: datetime) -> V | None:
    """The version believed at ``at``: the latest started one not retracted by then.

    ``None`` before the first version starts.
    """
    current: V | None = None
    for version in versions:
        if _held(version, at, strict=False):
            current = version
    return current


def believed_before[V: Believable](versions: Sequence[V], at: datetime) -> V | None:
    """The version believed just before ``at`` (one retracted exactly at ``at`` counts)."""
    current: V | None = None
    for version in versions:
        if _held(version, at, strict=True):
            current = version
    return current


def predecessor[V: Believable](versions: Sequence[V], version: V) -> V | None:
    """The version ``version``'s change replaced: of the earlier-numbered versions never
    retracted, the one believed when it began (``None`` for a first version).

    A retracted version is never replaced (its retraction ended it), so a change is
    always measured against a real version: one starting at the very moment of a
    retraction replaces the restored version, and one starting at the same moment as
    an earlier version replaces that version. Asked of a retracted version, it names
    the version its change claimed to replace (what its announcement called old);
    the chain itself (:func:`effective_chain`) leaves a retracted version out.
    """
    earlier = [v for v in versions if v.number < version.number and v.retracted_at is None]
    return believed_at(earlier, version.valid_from)


def successor[V: Believable](versions: Sequence[V], version: V) -> V | None:
    """The change that replaced ``version``; ``None`` when none did or it was retracted."""
    if version.retracted_at is not None:
        return None
    for later in versions:
        if (
            later.number > version.number
            and later.retracted_at is None
            and predecessor(versions, later) is version
        ):
            return later
    return None


def effective_chain[V: Believable](versions: Sequence[V]) -> list[V]:
    """The versions that were never retracted, in order: the chain of real changes."""
    return [v for v in versions if v.retracted_at is None]
