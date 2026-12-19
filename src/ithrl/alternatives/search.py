"""Bounded, replayable whole-record discovery for alternative contexts."""

from __future__ import annotations

from collections.abc import Generator, Sequence
from fractions import Fraction
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ithrl.context import MAX_CONTEXT_NODES, ContextGraph
from ithrl.reduce.search import removal_candidates
from ithrl.statistics import BinomialSample

MAX_EXAMINED_PROPOSALS = 32
MAX_SCREENS_PER_BRANCH = 4
type _Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
type _NodeId = Annotated[
    str, Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
]


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)


class DiscoveryProposal(_Contract):
    """One structural examination; branch two fixes its pivot and retained anchor."""

    branch: Annotated[int, Field(ge=1, le=2, strict=True)]
    base_removals: Annotated[tuple[_NodeId, ...], Field(max_length=MAX_CONTEXT_NODES)]
    requested_removals: Annotated[
        tuple[_NodeId, ...], Field(min_length=1, max_length=MAX_CONTEXT_NODES)
    ]
    phase: Literal["pivot", "chunk", "final-sweep"]
    pivot: _NodeId | None = None
    anchor: _NodeId | None = None

    @model_validator(mode="after")
    def validate_partition(self) -> DiscoveryProposal:
        if len(set(self.base_removals)) != len(self.base_removals) or len(
            set(self.requested_removals)
        ) != len(self.requested_removals):
            raise ValueError("discovery proposal node IDs must be unique")
        if set(self.base_removals) & set(self.requested_removals):
            raise ValueError("discovery proposal must request previously retained nodes")
        if self.branch == 1:
            if self.phase == "pivot" or self.pivot is not None or self.anchor is not None:
                raise ValueError("the first discovery branch has no pivot or anchor")
        elif self.pivot is None or self.anchor is None or self.pivot == self.anchor:
            raise ValueError("the second discovery branch requires distinct pivot and anchor")
        if self.phase == "pivot" and (
            self.base_removals or self.requested_removals != (self.pivot,)
        ):
            raise ValueError("the pivot must be removed directly from the original")
        if self.anchor in (*self.base_removals, *self.requested_removals):
            raise ValueError("discovery proposals must retain their fixed anchor")
        return self

    @property
    def excluded_ids(self) -> tuple[str, ...]:
        return () if self.anchor is None else (self.anchor,)

    def closure(self, graph: ContextGraph, owners: dict[str, str]) -> frozenset[str]:
        """Expand the proposal identically during discovery and source-assisted replay."""
        return graph.dependency_closure(
            (*self.base_removals, *self.requested_removals), removal_owners=owners
        )


class DiscoveryTrial(_Contract):
    """One examined proposal and its immutable screening or pure-refusal outcome."""

    proposal: DiscoveryProposal
    status: Literal["accepted", "rejected", "invalid", "duplicate", "refused"]
    effective_removals: Annotated[tuple[_NodeId, ...], Field(max_length=MAX_CONTEXT_NODES)] = ()
    candidate_digest: _Digest | None = None
    materialization_digest: _Digest | None = None
    block_id: Annotated[str | None, Field(min_length=1, max_length=256)] = None
    refusal: Annotated[str | None, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,127}$")] = None

    @model_validator(mode="after")
    def validate_outcome(self) -> DiscoveryTrial:
        if len(set(self.effective_removals)) != len(self.effective_removals):
            raise ValueError("effective removal IDs must be unique")
        if self.status in {"accepted", "rejected"}:
            if (
                self.block_id is None
                or self.candidate_digest is None
                or self.materialization_digest is None
            ):
                raise ValueError("a screened proposal requires its candidate and block identities")
            if not {*self.proposal.base_removals, *self.proposal.requested_removals} <= set(
                self.effective_removals
            ):
                raise ValueError("screened closure must retain every requested removal")
            if proposal_refusal(self.proposal, self.effective_removals) is not None:
                raise ValueError("screened closure cannot remove its retained anchor")
            if self.refusal is not None:
                raise ValueError("a completed screen cannot carry a refusal")
        if self.status in {"invalid", "duplicate"} and self.block_id is not None:
            raise ValueError("pure invalid or duplicate proposals cannot consume sampling blocks")
        if self.status in {"invalid", "refused"} and self.refusal is None:
            raise ValueError("invalid or refused proposals require a content-safe reason")
        return self

    @property
    def sampled(self) -> bool:
        return self.block_id is not None


class CandidateSelection(_Contract):
    """Source-bound partition facts supplied after admission and exploratory screening."""

    removed_context_ids: Annotated[
        tuple[_NodeId, ...], Field(min_length=1, max_length=MAX_CONTEXT_NODES)
    ]
    retained_context_ids: Annotated[tuple[_NodeId, ...], Field(max_length=MAX_CONTEXT_NODES)]
    candidate_digest: _Digest
    materialization_digest: _Digest

    @model_validator(mode="after")
    def validate_partition(self) -> CandidateSelection:
        removed, retained = set(self.removed_context_ids), set(self.retained_context_ids)
        if (
            len(removed) != len(self.removed_context_ids)
            or len(retained) != len(self.retained_context_ids)
            or removed & retained
        ):
            raise ValueError("candidate selection requires disjoint unique context partitions")
        return self


def screen_preservation(
    candidate: BinomialSample, original: BinomialSample, *, margin: float
) -> bool | None:
    """Apply the existing point-rate rule to an eligible three-plus-three screen.

    Eligibility belongs to the collector. A complete screen only admits a search
    proposal; it supplies no preservation confirmation evidence.
    """

    if isinstance(margin, bool) or not isinstance(margin, (float, int)) or not 0 <= margin < 1:
        raise ValueError("screening margin must be a finite number within [0, 1)")
    if candidate.valid > 3 or original.valid > 3:
        raise ValueError("discovery screens cannot exceed their three-observation targets")
    if candidate.valid != 3 or original.valid != 3:
        return None
    difference = Fraction(candidate.matches, candidate.valid) - Fraction(
        original.matches, original.valid
    )
    return difference >= -Fraction(str(margin))


def proposal_refusal(proposal: DiscoveryProposal, effective_removals: Sequence[str]) -> str | None:
    """Refuse dependency closure that would erase branch two's retained anchor."""

    return "branch-anchor-removed" if proposal.anchor in effective_removals else None


def _ordered(ids: frozenset[str], catalog: tuple[str, ...]) -> tuple[str, ...]:
    # Closures may include non-proposal nodes. Keep them deterministic after catalog roots.
    return (*[item for item in catalog if item in ids], *sorted(ids - set(catalog)))


def _proposal_order(
    catalog: tuple[str, ...], *, max_examined: int, max_screens_per_branch: int
) -> Generator[DiscoveryProposal, DiscoveryTrial, None]:
    examined = 0
    first_removed: frozenset[str] = frozenset()
    for branch in (1, 2):
        screens = 0
        fixed: frozenset[str] = frozenset()
        pivot = anchor = None
        if branch == 2:
            pivot = next((item for item in catalog if item not in first_removed), None)
            anchor = next((item for item in catalog if item in first_removed), None)
            if pivot is None or anchor is None or examined >= max_examined:
                return
            proposal = DiscoveryProposal(
                branch=2,
                base_removals=(),
                requested_removals=(pivot,),
                phase="pivot",
                pivot=pivot,
                anchor=anchor,
            )
            trial = yield proposal
            examined += 1
            screens += int(trial.sampled)
            if trial.status != "accepted":
                return
            fixed = frozenset(trial.effective_removals)
        remaining = tuple(item for item in catalog if item not in fixed and item != anchor)
        candidates = removal_candidates(remaining)
        step = next(candidates, None)
        removed = fixed
        while step is not None and examined < max_examined and screens < max_screens_per_branch:
            base, requested, phase = step
            proposal = DiscoveryProposal(
                branch=branch,
                base_removals=_ordered(base | fixed, catalog),
                requested_removals=requested,
                phase=phase,
                pivot=pivot,
                anchor=anchor,
            )
            trial = yield proposal
            examined += 1
            screens += int(trial.sampled)
            if trial.status == "refused":
                return
            if trial.status == "accepted":
                removed = frozenset(trial.effective_removals)
            try:
                step = candidates.send(removed - fixed)
            except StopIteration:
                step = None
        if branch == 1:
            first_removed = removed


def next_proposal(
    catalog: tuple[str, ...],
    trials: tuple[DiscoveryTrial, ...],
    *,
    max_examined: int = MAX_EXAMINED_PROPOSALS,
    max_screens_per_branch: int = MAX_SCREENS_PER_BRANCH,
) -> DiscoveryProposal | None:
    """Replay bounded durable outcomes and return the sole permitted next proposal.

    The caller persists this proposal before any dispatch and validates actual
    closure/materialization before screening. Replaying never recollects a trial.
    """

    if len(catalog) > MAX_CONTEXT_NODES or len(set(catalog)) != len(catalog):
        raise ValueError("the frozen discovery catalog must contain bounded unique roots")
    if type(max_examined) is not int or not 1 <= max_examined <= MAX_EXAMINED_PROPOSALS:
        raise ValueError("examined proposal ceiling must be within [1, 32]")
    if (
        type(max_screens_per_branch) is not int
        or not 1 <= max_screens_per_branch <= MAX_SCREENS_PER_BRANCH
    ):
        raise ValueError("sampled comparison ceiling per branch must be within [1, 4]")
    if len(trials) > max_examined:
        raise ValueError("discovery history exceeds its examined proposal ceiling")
    candidates = _proposal_order(
        catalog, max_examined=max_examined, max_screens_per_branch=max_screens_per_branch
    )
    proposal = next(candidates, None)
    for trial in trials:
        if proposal is None or trial.proposal != proposal:
            raise ValueError("discovery history differs from the frozen proposal order")
        try:
            proposal = candidates.send(trial)
        except StopIteration:
            proposal = None
    return proposal


def incomparable(left: CandidateSelection, right: CandidateSelection) -> bool:
    """Check structural alternatives without claiming semantic diversity."""

    a, b = set(left.retained_context_ids), set(right.retained_context_ids)
    return not a <= b and not b <= a and left.materialization_digest != right.materialization_digest


def select_alternatives(
    candidates: Sequence[CandidateSelection], *, source_order: tuple[str, ...]
) -> tuple[CandidateSelection, ...]:
    """Choose at most two incomparable contexts by retained count then source order."""

    if (
        len(candidates) > MAX_EXAMINED_PROPOSALS
        or len(source_order) > MAX_CONTEXT_NODES
        or len(set(source_order)) != len(source_order)
    ):
        raise ValueError("selection requires bounded candidates and a unique source order")
    positions = {node_id: index for index, node_id in enumerate(source_order)}
    if any(
        set(candidate.removed_context_ids) | set(candidate.retained_context_ids)
        != set(source_order)
        for candidate in candidates
    ):
        raise ValueError("candidate partitions must cover the same immutable source")
    ordered = sorted(
        candidates,
        key=lambda candidate: (
            len(candidate.retained_context_ids),
            tuple(sorted(positions[node_id] for node_id in candidate.retained_context_ids)),
            candidate.candidate_digest,
        ),
    )
    for index, left in enumerate(ordered):
        for right in ordered[index + 1 :]:
            if incomparable(left, right):
                return left, right
    return tuple(ordered[:1])
