from collections import defaultdict
from dataclasses import replace

from .contracts import (grading_StationAcceptance, grading_StationCalibration,
                        grading_TierReport, grading_TierTrial)
from ..grade_docket.wire import grading_fingerprint
from ..packline_score.calibration import grading_calibrate
from ..profile import grading_AREA_NAMES, grading_CLASSIFICATION

# 校准窗低于此样本量时，单工位残差半径会被少量点撑宽，改由全线区间兜底。
grading_STATION_MIN_SUPPORT = 8
# 留出窗逐工位与全线的最低区间覆盖率。
grading_COVERAGE_FLOOR = .80

grading_TIER_BELOW = 'BELOW_CUTOFF'
grading_TIER_ABOVE = 'ABOVE_CUTOFF'
grading_TIER_CROSSING = 'CROSSING_CUTOFF'


def grading_station_calibration(area, station_pairs, line_pairs):
    """由系统按校准窗样本量选定校准方式，留出实测不参与拟合。"""
    grading_usable = [(forecast, row) for forecast, row in station_pairs
                      if row.target is not None and not row.censored]
    if len(grading_usable) >= grading_STATION_MIN_SUPPORT:
        grading_selected = grading_calibrate(grading_usable, grading_CLASSIFICATION)
        grading_strategy, grading_fallback = 'PER_STATION', None
    else:
        grading_selected = grading_calibrate(line_pairs, grading_CLASSIFICATION)
        grading_strategy, grading_fallback = 'POOLED_LINE', 'LOW_STATION_SAMPLE'
    return grading_StationCalibration(area, grading_strategy, grading_selected,
                                      len(grading_usable), grading_fallback)


def grading_station_mappings(calibration_pairs):
    """为每个工位选定校准；样本量不足的工位回落到全线校准。"""
    grading_line = grading_calibrate(calibration_pairs, grading_CLASSIFICATION)
    grading_station_pairs = defaultdict(list)
    for forecast, row in calibration_pairs:
        grading_station_pairs[row.area].append((forecast, row))
    grading_stations = tuple(
        grading_station_calibration(area, grading_station_pairs[area], calibration_pairs)
        for area in grading_AREA_NAMES)
    return grading_line, {station.area: station for station in grading_stations}


def grading_station_acceptance(area, strategy, mapping, holdout_pairs, at):
    """仅用留出窗当时已入账且已结案的实测验收；不足八成或无有效实测即转人工。

    尚未结案或晚到的记录不计入当时的验收：`resolved` 或 `received` 晚于 `at` 的实测一律剔除。
    """
    grading_valid = [(forecast, row) for forecast, row in holdout_pairs
                     if row.target is not None and not row.censored
                     and row.resolved is not None and row.resolved <= at
                     and row.received is not None and row.received <= at]
    grading_covered = 0
    for forecast, row in grading_valid:
        low, high = mapping.band(forecast)
        grading_covered += int(low <= row.target <= high)
    grading_reasons = []
    if not grading_valid:
        grading_reasons.append('NO_VALID_MEASUREMENT')
    elif grading_covered / len(grading_valid) < grading_COVERAGE_FLOOR:
        grading_reasons.append('COVERAGE_BELOW_FLOOR')
    return grading_StationAcceptance(area, strategy, len(grading_valid), grading_covered,
                                     grading_COVERAGE_FLOOR, not grading_reasons,
                                     tuple(grading_reasons))


def grading_acceptances(calibration_pairs, holdout_pairs, at):
    """全线及逐工位验收；留出实测只用于验收。"""
    grading_line, grading_maps = grading_station_mappings(calibration_pairs)
    grading_holdout = defaultdict(list)
    for forecast, row in holdout_pairs:
        grading_holdout[row.area].append((forecast, row))
    grading_stations = tuple(
        grading_station_acceptance(station.area, station.strategy, station.calibration,
                                   grading_holdout[station.area], at)
        for station in grading_maps.values())
    grading_line_acceptance = grading_station_acceptance(
        '全线', 'POOLED_LINE', grading_line, holdout_pairs, at)
    return grading_line, grading_maps, grading_stations, grading_line_acceptance


def grading_tier(candidate, station, station_ok, line_ok):
    """单张单据判档。区间跨过返拣线，或工位/全线验收未过，或来源本有复核信号，都转人工。"""
    mapping = station.calibration
    grading_raw = candidate.raw if candidate.raw is not None else candidate.prediction
    grading_prediction = mapping.apply(grading_raw)
    low, high = mapping.band(grading_raw)
    grading_reasons = []
    if low <= candidate.cutoff <= high:
        grading_tier_name = grading_TIER_CROSSING
        grading_reasons.append('BAND_CROSSES_CUTOFF')
    else:
        grading_tier_name = grading_TIER_ABOVE if low > candidate.cutoff else grading_TIER_BELOW
    if candidate.reasons:
        grading_reasons.append('SOURCE_REVIEW_REQUIRED')
    if not station_ok:
        grading_reasons.append('STATION_NOT_ACCEPTED')
    if not line_ok:
        grading_reasons.append('LINE_NOT_ACCEPTED')
    grading_auto = not grading_reasons
    grading_key = grading_fingerprint({'reference': candidate.reference,
                                       'tier': grading_tier_name, 'auto': grading_auto})
    return grading_TierTrial(candidate.reference, candidate.area, station.strategy,
                             candidate.source_revision, grading_prediction, (low, high),
                             candidate.cutoff, grading_tier_name, grading_auto,
                             tuple(grading_reasons), grading_key)


def grading_route(candidate, trial):
    """把判档结论落到处置：不能自动判档且来源本无复核信号时，补上转人工理由。"""
    if trial.auto or candidate.reasons:
        return candidate
    grading_reasons = tuple(reason for reason in trial.reasons if reason != 'SOURCE_REVIEW_REQUIRED')
    return replace(candidate, reasons=grading_reasons)


def grading_evaluate_tiers(candidates, calibration_pairs, holdout_pairs, at):
    """选定校准、用留出窗验收、逐单试算。留出窗只用于验收，不回流参数。"""
    grading_line, grading_maps, grading_acceptance, grading_line_acceptance = grading_acceptances(
        calibration_pairs, holdout_pairs, at)
    grading_ok = {acceptance.area: acceptance.accepted for acceptance in grading_acceptance}
    grading_trials = tuple(
        grading_tier(candidate, grading_maps[candidate.area],
                     grading_ok[candidate.area], grading_line_acceptance.accepted)
        for candidate in candidates)
    return grading_TierReport(tuple(grading_maps.values()), grading_acceptance,
                              grading_line_acceptance, grading_trials)


def grading_superseded_trials(previous, current):
    """上游实测更新改变判档时，旧试算作废；只返回判档结论发生变化的单号。

    `previous` 为已签发文档（或 None），`current` 为当前文档。判档结论以 `decision_key`
    为凭据；上游更新导致重算后 key 变化的单号即为作废。无前版时返回空元组。
    """
    if not previous:
        return ()
    grading_before = previous.get('trial_decisions', {})
    grading_after = current.get('trial_decisions', {})
    return tuple(sorted(reference for reference, key in grading_after.items()
                        if reference in grading_before and grading_before[reference] != key))
