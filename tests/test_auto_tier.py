from dataclasses import replace
from datetime import timedelta

from citralign.auto_tier.service import (grading_COVERAGE_FLOOR, grading_STATION_MIN_SUPPORT,
                                        grading_acceptances, grading_evaluate_tiers,
                                        grading_station_acceptance, grading_station_calibration,
                                        grading_station_mappings, grading_superseded_trials,
                                        grading_tier, grading_route)
from citralign.profile import grading_AREA_NAMES
from citralign.size_repick.contracts import grading_Candidate
from citralign.size_repick.rules import grading_demand_and_limits


def candidate(reference='CIT-TEST', area=grading_AREA_NAMES[0], raw=20., cutoff=15.,
              reasons=(), revision=1):
    request, deadline, threshold, priority, errors = grading_demand_and_limits(
        (8., 17., 25., 10.), raw, (raw, raw))
    return grading_Candidate(reference, area, raw, (raw, raw), max(1, int(request)), priority,
                             tuple(reasons) + errors, cutoff, (), deadline, revision, raw)


# —— 系统决定校准方式：样本量充足走工位，不足回落全线，留出实测不参与拟合 ——

def test_station_strategy_depends_only_on_calibration_support(session):
    grading_line, grading_maps = grading_station_mappings(session.calibration_pairs)
    for area in grading_AREA_NAMES:
        station = grading_maps[area]
        if station.support >= grading_STATION_MIN_SUPPORT:
            assert station.strategy == 'PER_STATION' and station.fallback_from is None
        else:
            assert station.strategy == 'POOLED_LINE'
            assert station.calibration == grading_line
            assert station.fallback_from == 'LOW_STATION_SAMPLE'


def test_holdout_cannot_move_calibration(session):
    # 校准参数只由校准窗得出：重取一次映射，各工位区间与首轮完全一致。
    grading_line, grading_maps = grading_station_mappings(session.calibration_pairs)
    for area in grading_AREA_NAMES:
        assert grading_maps[area].calibration == session.station_maps[area].calibration


def test_sparse_station_falls_back_to_line(session):
    # 只给 3 条校准样本，低于支持下限，系统应改用全线区间。
    grading_source = [pair for pair in session.calibration_pairs][:3]
    grading_line, grading_maps = grading_station_mappings(grading_source)
    for area in grading_AREA_NAMES:
        station = grading_maps[area]
        assert station.support < grading_STATION_MIN_SUPPORT
        assert station.strategy == 'POOLED_LINE'
        assert station.calibration == grading_line


# —— 留出实测只用于验收：未结案或迟到的实测不计入 ——

def test_unresolved_measurements_do_not_count(session):
    station = session.station_maps[grading_AREA_NAMES[0]]
    at = session.clock.scored
    grading_holdout = [pair for pair in session.audit_pairs if pair[1].area == station.area]
    grading_pending = [(forecast, replace(row, resolved=None, target=None))
                       for forecast, row in grading_holdout]
    grading_result = grading_station_acceptance(station.area, station.strategy,
                                                station.calibration, grading_pending, at)
    assert grading_result.valid == 0
    assert grading_result.reasons == ('NO_VALID_MEASUREMENT',)
    assert not grading_result.accepted


def test_late_measurements_do_not_count(session):
    station = session.station_maps[grading_AREA_NAMES[0]]
    at = session.clock.scored
    grading_holdout = [pair for pair in session.audit_pairs if pair[1].area == station.area]
    grading_delayed = [(forecast, replace(row, received=at + timedelta(hours=1)))
                       for forecast, row in grading_holdout]
    grading_late_result = grading_station_acceptance(station.area, station.strategy,
                                                     station.calibration, grading_delayed, at)
    assert grading_late_result.valid == 0 and not grading_late_result.accepted


def test_acceptance_needs_eighty_percent_coverage(session):
    station = session.station_maps[grading_AREA_NAMES[0]]
    grading_holdout = [pair for pair in session.audit_pairs if pair[1].area == station.area]
    grading_result = grading_station_acceptance(station.area, station.strategy,
                                                station.calibration, grading_holdout,
                                                session.clock.scored)
    assert grading_result.floor == grading_COVERAGE_FLOOR == .80
    assert grading_result.valid > 0
    assert grading_result.accepted == (grading_result.coverage >= .80)


# —— 工位覆盖不足八成或无有效实测，即使全线达标也转人工 ——

def test_station_failure_forces_manual_even_if_line_passes(session):
    assert session.tiers.line.accepted  # 全线达标
    grading_failed = [row.area for row in session.tiers.acceptance if not row.accepted]
    assert grading_failed == ['小果工位']
    grading_manual = [trial for trial in session.tiers.trials
                      if 'STATION_NOT_ACCEPTED' in trial.reasons]
    assert grading_manual and all(not trial.auto for trial in grading_manual)
    assert {trial.area for trial in grading_manual} == {'小果工位'}


# —— 区间跨过返拣线就转人工 ——

def test_band_crossing_cutoff_goes_manual(session):
    station = session.station_maps[grading_AREA_NAMES[1]]
    grading_candidate = candidate(raw=20., cutoff=20.)
    grading_trial = grading_tier(grading_candidate, station, True, True)
    assert grading_trial.tier == 'CROSSING_CUTOFF'
    assert grading_trial.reasons == ('BAND_CROSSES_CUTOFF',)
    assert not grading_trial.auto
    # 同样的读数只要整段区间落在线上方，就可以自动判档。
    grading_clear = grading_tier(replace(grading_candidate, cutoff=0.), station, True, True)
    assert grading_clear.auto and grading_clear.tier == 'ABOVE_CUTOFF'


# —— 上游实测更新改变判档时，旧试算作废 ——

def test_unchanged_input_keeps_old_trials(session):
    assert grading_superseded_trials(session.document(), session.document()) == ()


def test_changed_upstream_voids_old_trial(session):
    grading_before = session.document()
    grading_changed = {**session.document(), 'trial_decisions': {
        **session.document()['trial_decisions'], 'CIT-00289': 'changed-key'}}
    assert grading_superseded_trials(grading_before, grading_changed) == ('CIT-00289',)


def test_no_previous_document_voids_nothing(session):
    assert grading_superseded_trials(None, session.document()) == ()
    assert grading_superseded_trials({}, session.document()) == ()


# —— 全线无有效实测时整批不得自动判档 ——

def test_line_without_valid_holdout_blocks_every_trial(session):
    grading_line, grading_maps, _, grading_line_acceptance = grading_acceptances(
        session.calibration_pairs, [], session.clock.scored)
    assert not grading_line_acceptance.accepted
    grading_trial = grading_tier(session.candidates[0],
                                 grading_maps[session.candidates[0].area], True, False)
    assert 'LINE_NOT_ACCEPTED' in grading_trial.reasons and not grading_trial.auto


# —— 判档结论与处置衔接、可重演 ——

def test_route_adds_gate_reason_only_when_source_clean(session):
    grading_clean = candidate(reasons=())
    grading_trial = grading_tier(grading_clean, session.station_maps[grading_clean.area], False, True)
    assert grading_route(grading_clean, grading_trial).reasons == ('STATION_NOT_ACCEPTED',)
    grading_flagged = candidate(reasons=('VARIETY_ID_CONFLICT',))
    assert grading_route(grading_flagged, grading_trial).reasons == ('VARIETY_ID_CONFLICT',)


def test_route_keeps_auto_candidate_untouched(session):
    station = session.station_maps[grading_AREA_NAMES[1]]
    grading_candidate = candidate(raw=30., cutoff=5., reasons=())
    grading_trial = grading_tier(grading_candidate, station, True, True)
    assert grading_trial.auto and grading_route(grading_candidate, grading_trial) == grading_candidate


def test_candidate_preserves_raw_forecast(session):
    for grading_candidate in session.candidates:
        assert grading_candidate.raw is not None
        assert abs(session.model.predict(session.live_signals[grading_candidate.reference].number)
                   - grading_candidate.raw) < 1e-5


def test_queue_rows_carry_tier_trial(session):
    document = session.document()
    for row in document['queue']:
        assert row['tier']['reference'] == row['reference']
    grading_manual = {trial.reference for trial in session.tiers.trials if not trial.auto}
    grading_queue_manual = {row['reference'] for row in document['queue'] if row['state'] == 'manual'}
    assert grading_queue_manual <= grading_manual


def test_tier_report_is_stable_across_rebuild(session):
    grading_again = grading_evaluate_tiers(session.candidates, session.calibration_pairs,
                                           session.audit_pairs, session.clock.scored)
    assert grading_again.summary() == session.tiers.summary()
    assert grading_again.public()['trials'] == session.tiers.public()['trials']
