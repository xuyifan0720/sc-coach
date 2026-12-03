"""Measure position estimates against ground truth.

Combat position samples are real positions recorded by the game. We hide each
one, estimate the unit's position at that moment from the remaining evidence,
and compare. That tells us how accurate each confidence level really is.
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from dataclasses import dataclass

from sc_analyzer.analysis.positions import DRIFT_FACTOR, confidence_for, estimate_from_evidence
from sc_analyzer.replay.model import ParsedReplay


@dataclass(frozen=True)
class HoldoutResult:
    unit_type: str
    error: float  # distance from the estimate to the real position
    radius: float  # the estimate's claimed uncertainty
    source: str  # evidence the estimate was based on

    @property
    def covered(self) -> bool:
        return self.error <= self.radius

    @property
    def confidence(self) -> str:
        return confidence_for(self.radius)


def holdout_results(replay: ParsedReplay, drift_factor: float = DRIFT_FACTOR) -> list[HoldoutResult]:
    results: list[HoldoutResult] = []
    for unit_id, evidence in replay.position_index.items():
        unit = replay.units_by_id.get(unit_id)
        if unit is None:
            continue
        for k, hidden in enumerate(evidence):
            if hidden.source != "combat":
                continue
            others = evidence[:k] + evidence[k + 1 :]
            est = estimate_from_evidence(unit, others, hidden.loop, drift_factor)
            if est is None or est.source == "structure":
                continue
            error = math.dist((est.x, est.y), (hidden.x, hidden.y))
            results.append(HoldoutResult(est.type_name, error, est.radius, est.source))
    return results


@dataclass(frozen=True)
class AccuracySummary:
    count: int
    coverage: float  # share of estimates whose real position was within the radius
    median_error: float
    median_radius: float


def summarize(results: list[HoldoutResult], key=lambda r: r.confidence) -> dict[str, AccuracySummary]:
    grouped: dict[str, list[HoldoutResult]] = defaultdict(list)
    for r in results:
        grouped[key(r)].append(r)
        grouped["all"].append(r)
    return {
        k: AccuracySummary(
            count=len(rs),
            coverage=sum(r.covered for r in rs) / len(rs),
            median_error=statistics.median(r.error for r in rs),
            median_radius=statistics.median(r.radius for r in rs),
        )
        for k, rs in grouped.items()
    }
