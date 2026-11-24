"""Conservative, sequence-local species evidence.

Scores are the original scores of one direct observation, never products or
sums of correlated probabilities. Only a verified association can reuse them.
"""

from dataclasses import dataclass
from math import isfinite

from wild_catalog.burst.tracking import TrackAssignment, appearance_distance
from wild_catalog.burst.verification import SubjectObservation
from wild_catalog.core.types import GpsCoordinates
from wild_catalog.identify_pipeline.prediction import CanonicalTaxon, Prediction


@dataclass(frozen=True, slots=True)
class EvidenceContext:
    gps: GpsCoordinates | None
    language: str = "en-US"
    develop_id: str | None = None
    # Callers must distinguish incompatible pixel representations. A common
    # pixel profile may be used only when equivalence is established.
    pixel_profile: str = "full_quality"
    # When supplied, this is the exact set used for geographic conditioning.
    geographic_prior_taxon_ids: frozenset[int] | None = None

    @classmethod
    def for_prior(
        cls, gps: GpsCoordinates | None, language: str, develop_id: str | None,
        pixel_profile: str, present_taxon_ids: frozenset[int] | None,
    ) -> "EvidenceContext":
        # Retain exact GPS comparison if prior equivalence is not established.
        return cls(
            gps if present_taxon_ids is None else None,
            language, develop_id, pixel_profile, present_taxon_ids,
        )


@dataclass(frozen=True, slots=True)
class EvidencePolicy:
    min_confidence: float = 0.85
    min_margin: float = 0.15
    max_anchor_distance: float = 0.04
    max_reused_frames: int = 12

    def __post_init__(self) -> None:
        if (
            any(
                not isfinite(value) or not 0 <= value <= 1
                for value in (self.min_confidence, self.min_margin, self.max_anchor_distance)
            )
            or self.max_reused_frames < 0
        ):
            raise ValueError("Invalid evidence policy")


@dataclass(frozen=True, slots=True)
class DirectEvidence:
    frame_id: str
    observation: SubjectObservation
    context: EvidenceContext
    predictions: tuple[Prediction, ...]


@dataclass(frozen=True, slots=True)
class TrackEvidence:
    selected: DirectEvidence
    last_frame_id: str
    reused_frames: int = 0
    conflicting: bool = False
    last_confident_taxon: CanonicalTaxon | None = None
    direct_frame_ids: tuple[str, ...] = ()


def confident_taxon(
    predictions: tuple[Prediction, ...], policy: EvidencePolicy,
) -> CanonicalTaxon | None:
    """A conservative reuse gate, not calibrated confidence or species proof."""
    if not predictions:
        return None
    if any(
        not isfinite(item.confidence) or not 0 <= item.confidence <= 1
        for item in predictions
    ):
        return None
    top = predictions[0]
    taxon = top.canonical_taxon
    if (
        taxon is None or taxon.accepted_id <= 0 or not taxon.namespace
        or top.confidence < policy.min_confidence
        or any(item.confidence > top.confidence for item in predictions[1:])
    ):
        return None
    # Synonyms with the same accepted ID are not competing taxa. Unresolved
    # alternatives are competitors; do not treat two unknown IDs as equal.
    alternatives = [
        item.confidence for item in predictions[1:] if item.canonical_taxon != taxon
    ]
    # Require at least one competing hypothesis to estimate a margin; a
    # truncated top-1 output is insufficient for this conservative gate.
    if not alternatives or top.confidence - max(alternatives) < policy.min_margin:
        return None
    return taxon


def reuse_blocker(
    assignment: TrackAssignment,
    state: TrackEvidence | None,
    context: EvidenceContext,
    policy: EvidencePolicy,
) -> str | None:
    if not assignment.association_verified or not assignment.observation.reusable:
        return assignment.reason
    if state is None or state.last_frame_id != assignment.previous_frame_id:
        return "missing_track_evidence"
    if state.conflicting:
        return "conflicting_evidence"
    if state.selected.context != context:
        return "context_changed"
    if confident_taxon(state.selected.predictions, policy) is None:
        return "uncertain_evidence"
    if state.reused_frames >= policy.max_reused_frames:
        return "periodic_refresh"
    # Compare against the directly classified anchor, not a chain of reused
    # observations. Gradual drift must eventually force fresh classification.
    if appearance_distance(state.selected.observation, assignment.observation) > (
        policy.max_anchor_distance
    ):
        return "complementary_view"
    return None


def incorporate(
    previous: TrackEvidence | None,
    direct: DirectEvidence,
    policy: EvidencePolicy,
) -> TrackEvidence:
    """Select one observation; conflicting credible hypotheses require review."""
    current_taxon = confident_taxon(direct.predictions, policy)
    if previous is None or previous.selected.context != direct.context:
        return TrackEvidence(
            direct, direct.frame_id, last_confident_taxon=current_taxon,
            direct_frame_ids=(direct.frame_id,),
        )
    prior_taxon = previous.last_confident_taxon
    # A fresh uncertain result must disable further reuse, even if an older
    # observation was confident. A credible disagreement is sticky for this
    # track/context; no later matching frame silently clears it.
    conflict = previous.conflicting or (
        prior_taxon is not None and current_taxon is not None and prior_taxon != current_taxon
    )
    return TrackEvidence(
        selected=direct,
        last_frame_id=direct.frame_id,
        conflicting=conflict,
        last_confident_taxon=current_taxon or prior_taxon,
        direct_frame_ids=previous.direct_frame_ids + (direct.frame_id,),
    )
