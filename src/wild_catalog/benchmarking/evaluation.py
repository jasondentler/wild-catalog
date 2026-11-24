"""One-to-one geometry matching and scientific baseline counts."""

from dataclasses import dataclass

from wild_catalog.benchmarking.manifest import Annotation, Box


@dataclass(frozen=True, slots=True)
class Observation:
    box: Box
    accepted_taxon_ids: tuple[int | None, ...]


@dataclass(frozen=True, slots=True)
class Counts:
    ground_truth: int = 0
    predicted: int = 0
    matched: int = 0
    known_taxa: int = 0
    matched_known_taxa: int = 0
    top1_correct: int = 0
    topk_correct: int = 0

    def __add__(self, other: "Counts") -> "Counts":
        return Counts(
            self.ground_truth + other.ground_truth,
            self.predicted + other.predicted,
            self.matched + other.matched,
            self.known_taxa + other.known_taxa,
            self.matched_known_taxa + other.matched_known_taxa,
            self.top1_correct + other.top1_correct,
            self.topk_correct + other.topk_correct,
        )

    def rates(self) -> dict[str, float | None]:
        def ratio(a: int, b: int) -> float | None:
            return a / b if b else None

        return {
            "detection_recall": ratio(self.matched, self.ground_truth),
            "detection_precision": ratio(self.matched, self.predicted),
            "top1_end_to_end": ratio(self.top1_correct, self.known_taxa),
            "topk_end_to_end": ratio(self.topk_correct, self.known_taxa),
            "top1_matched": ratio(self.top1_correct, self.matched_known_taxa),
        }


def iou(a: Box, b: Box) -> float:
    intersection = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(
        0, min(a[3], b[3]) - max(a[1], b[1])
    )
    area_a = max(0, a[2] - a[0]) * max(0, a[3] - a[1])
    area_b = max(0, b[2] - b[0]) * max(0, b[3] - b[1])
    union = area_a + area_b - intersection
    return intersection / union if union else 0.0


def match_geometry(
    truth: tuple[Annotation, ...],
    observations: tuple[Observation, ...],
    *,
    threshold: float = 0.5,
) -> dict[int, int]:
    """Maximum-cardinality matching at fixed IoU; no taxonomic tie-breaking.

    Edges are traversed in descending IoU then index order for reproducibility.
    This maximizes the number of valid geometric matches, not total IoU.
    Return prediction index to truth index.
    """
    if not 0 < threshold <= 1:
        raise ValueError("Invalid evaluation threshold")
    edges = []
    for item in truth:
        candidates = [(iou(item.box, obs.box), j) for j, obs in enumerate(observations)]
        edges.append([j for score, j in sorted(candidates, key=lambda x: (-x[0], x[1]))
                      if score >= threshold])
    by_prediction: dict[int, int] = {}

    # Iterative augmenting paths avoid recursion limits for dense flocks.
    for root in range(len(truth)):
        queue = [root]
        parents: dict[int, int] = {}
        visited_truth = {root}
        visited_predictions: set[int] = set()
        free: int | None = None
        for i in queue:
            for j in edges[i]:
                if j in visited_predictions:
                    continue
                visited_predictions.add(j)
                parents[j] = i
                if j not in by_prediction:
                    free = j
                    break
                next_truth = by_prediction[j]
                if next_truth not in visited_truth:
                    visited_truth.add(next_truth)
                    queue.append(next_truth)
            if free is not None:
                break
        if free is not None:
            inverse = {i: j for j, i in by_prediction.items()}
            j = free
            while True:
                i = parents[j]
                by_prediction[j] = i
                if i not in inverse:
                    break
                j = inverse[i]

    return by_prediction


def evaluate(
    truth: tuple[Annotation, ...],
    observations: tuple[Observation, ...],
    *,
    threshold: float = 0.5,
    top_k: int = 5,
) -> Counts:
    """Unknown ground-truth taxa contribute to detection metrics only."""
    if top_k < 1:
        raise ValueError("Invalid top_k")
    by_prediction = match_geometry(truth, observations, threshold=threshold)
    known_matched = correct1 = correctk = 0
    for j, i in by_prediction.items():
        taxon = truth[i].accepted_taxon_id
        if taxon is None:
            continue
        known_matched += 1
        predicted = observations[j].accepted_taxon_ids[:top_k]
        correct1 += bool(predicted and predicted[0] == taxon)
        correctk += taxon in predicted
    return Counts(
        ground_truth=len(truth), predicted=len(observations), matched=len(by_prediction),
        known_taxa=sum(t.accepted_taxon_id is not None for t in truth),
        matched_known_taxa=known_matched, top1_correct=correct1, topk_correct=correctk,
    )
