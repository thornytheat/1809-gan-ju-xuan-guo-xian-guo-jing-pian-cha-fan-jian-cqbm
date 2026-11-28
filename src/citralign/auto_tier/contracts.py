from dataclasses import dataclass

from ..packline_score.contracts import grading_Calibration


@dataclass(frozen=True, slots=True)
class grading_StationCalibration:
    """工位采用的校准方式。系统仅依据校准窗样本量决定，留出窗不参与拟合。"""

    area: str
    strategy: str
    calibration: grading_Calibration
    support: int
    fallback_from: str | None = None

    def public(self):
        return {'area': self.area, 'strategy': self.strategy, 'support': self.support,
                'fallback_from': self.fallback_from, 'calibration': self.calibration.public()}


@dataclass(frozen=True, slots=True)
class grading_StationAcceptance:
    """留出窗逐工位（或全线）的验收结论。"""

    area: str
    strategy: str
    valid: int
    covered: int
    floor: float
    accepted: bool
    reasons: tuple[str, ...]

    @property
    def coverage(self):
        return self.covered / self.valid if self.valid else None

    def public(self):
        return {'area': self.area, 'strategy': self.strategy, 'valid': self.valid,
                'covered': self.covered, 'coverage': self.coverage,
                'floor': self.floor, 'accepted': self.accepted, 'reasons': list(self.reasons)}


@dataclass(frozen=True, slots=True)
class grading_TierTrial:
    """单张单据的自动判档试算。decision_key 只绑定判档结论，供上游更新时辨析作废。"""

    reference: str
    area: str
    strategy: str
    source_revision: int
    prediction: float
    band: tuple[float, float]
    cutoff: float
    tier: str
    auto: bool
    reasons: tuple[str, ...]
    decision_key: str

    def public(self):
        return {'reference': self.reference, 'area': self.area, 'strategy': self.strategy,
                'source_revision': self.source_revision, 'prediction': self.prediction,
                'band': self.band, 'cutoff': self.cutoff, 'tier': self.tier,
                'auto': self.auto, 'reasons': list(self.reasons),
                'decision_key': self.decision_key}


@dataclass(frozen=True, slots=True)
class grading_TierReport:
    stations: tuple[grading_StationCalibration, ...]
    acceptance: tuple[grading_StationAcceptance, ...]
    line: grading_StationAcceptance
    trials: tuple[grading_TierTrial, ...]

    def summary(self):
        grading_states = {'auto': 0, 'manual': 0}
        for trial in self.trials:
            grading_states['auto' if trial.auto else 'manual'] += 1
        return {'strategy': [station.public() for station in self.stations],
                'acceptance': [station.public() for station in self.acceptance],
                'line': self.line.public(),
                'states': grading_states, 'total': len(self.trials),
                'manual': [trial.reference for trial in self.trials if not trial.auto]}

    def public(self):
        return {**self.summary(), 'trials': [trial.public() for trial in self.trials]}
