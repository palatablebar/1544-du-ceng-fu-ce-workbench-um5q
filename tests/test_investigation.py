from platebath.gauge_bands.investigation import (
    Reading, plan_investigations, investigation_evidence, zone_status,
    CONFIRMED, CLEAR, INSUFFICIENT, SINGLE, JOINT, PENDING, SIGNED, UNSIGNED)
from platebath.pipeline import open_fixture, execute, ShiftDossier


def reading(key, cohort, day, *, received=None, result_day=None, observed=True, outcome=None,
            estimate=2.0, lower=1.0, upper=3.0, missing=()):
    return Reading(key, cohort, day, day if received is None else received, result_day, observed,
                   outcome, estimate, lower, upper, tuple(missing))


def test_underestimate_requires_actual_above_upper():
    day = [reading('A1', '甲区', 10, result_day=12, outcome=2.9, upper=3.0),   # 未越上界
           reading('A2', '甲区', 10, result_day=12, outcome=1.0, upper=3.0)]
    assert zone_status(day, 20) == (CLEAR, (), ())


def test_mature_actual_above_upper_signs_single_zone():
    day = [reading('B1', '甲区', 10, result_day=12, outcome=3.6, upper=3.0),
           reading('B2', '乙区', 10, result_day=12, outcome=1.0, upper=3.0)]
    tickets = plan_investigations(day, 20)
    assert len(tickets) == 1
    ticket = tickets[0]
    assert (ticket.status, ticket.sign, ticket.zones) == (SINGLE, SIGNED, ('甲区',))


def test_two_zones_same_day_underestimate_trigger_joint():
    day = [reading('C1', '甲区', 10, result_day=12, outcome=3.6, upper=3.0),
           reading('C2', '乙区', 10, result_day=12, outcome=3.4, upper=3.0)]
    tickets = plan_investigations(day, 20)
    assert len(tickets) == 1
    assert (tickets[0].status, tickets[0].sign, tickets[0].zones) == (JOINT, SIGNED, ('乙区', '甲区'))


def test_missing_evidence_blocks_single_zone_signoff():
    # 甲区确认低估，乙区缺测，丙区无低估：不得签单区以免漏查共因，应待证补证。
    day = [reading('D1', '甲区', 10, result_day=12, outcome=3.6, upper=3.0),
           reading('D2', '乙区', 10, result_day=12, outcome=1.0, upper=3.0, missing=('amps',)),
           reading('D3', '丙区', 10, result_day=12, outcome=1.0, upper=3.0)]
    tickets = plan_investigations(day, 20)
    assert len(tickets) == 1
    assert (tickets[0].status, tickets[0].sign) == (PENDING, UNSIGNED)
    assert tickets[0].zones == ('甲区',) and tickets[0].pending == ('乙区',)


def test_unmature_actual_also_counts_as_missing_evidence():
    day = [reading('E1', '甲区', 10, result_day=12, outcome=3.6, upper=3.0),
           reading('E2', '乙区', 10, result_day=30, outcome=1.0, upper=3.0)]  # 截止日后才回传
    tickets = plan_investigations(day, 20)
    assert (tickets[0].status, tickets[0].pending) == (PENDING, ('乙区',))


def test_late_arrival_sample_participates_once_mature():
    # 到站晚于工日但实绩在截止前成熟，仍参与排查。
    day = [reading('F1', '甲区', 10, received=19, result_day=19, outcome=3.6, upper=3.0)]
    tickets = plan_investigations(day, 20)
    assert tickets and tickets[0].zones == ('甲区',) and tickets[0].status == SINGLE


def test_current_shift_actual_does_not_participate():
    # 当班工日（>=88）不在回放窗，replay_scope 不会收进来。
    fixture = open_fixture()
    records = [dict(row) for row in fixture['records']]
    records.append({'key': 'PL-LIVE-HUGE', 'cohort': '吊镀线', 'day': 88, 'received': 89,
                    'revision': 1, 'result_day': 95, 'outcome': 9.99, 'observed': True,
                    'amps': 190, 'time_sec': 300, 'ph_tenth': 50, 'area_dm': 100,
                    'filter_days': 10, 'bath_c': 52})
    dossier = ShiftDossier(records, 96)
    calibration, _ = dossier.grading()
    keys = {item.key for item in dossier.replay_scope(calibration)}
    assert 'PL-LIVE-HUGE' not in keys


def test_late_replay_arrival_joins_investigation_scope():
    fixture = open_fixture()
    records = [dict(row) for row in fixture['records']]
    records.append({'key': 'PL-LATE-83', 'cohort': '吊镀线', 'day': 83, 'received': 95,
                    'revision': 1, 'result_day': 95, 'outcome': 9.99, 'observed': True,
                    'amps': 190, 'time_sec': 300, 'ph_tenth': 50, 'area_dm': 100,
                    'filter_days': 10, 'bath_c': 52})
    dossier = ShiftDossier(records, 96)
    calibration, _ = dossier.grading()
    readings = dossier.replay_scope(calibration)
    late = [item for item in readings if item.key == 'PL-LATE-83']
    assert late and late[0].underestimates(96)
    tickets = plan_investigations(readings, 96)
    assert any(ticket.day == 83 and '吊镀线' in ticket.zones for ticket in tickets)


def test_rerun_does_not_duplicate_work_order():
    day = [reading('G1', '甲区', 10, result_day=12, outcome=3.6, upper=3.0),
           reading('G2', '乙区', 10, result_day=12, outcome=3.4, upper=3.0)]
    first = plan_investigations(day, 20)
    again = plan_investigations(day, 20, prior=first)
    assert [ticket.work_order for ticket in again] == [ticket.work_order for ticket in first]
    assert len({ticket.work_order for ticket in again}) == len(again)


def test_escalation_absorbs_open_single_zone_work_order():
    single_day = [reading('H1', '甲区', 10, result_day=12, outcome=3.6, upper=3.0)]
    prior = plan_investigations(single_day, 20)
    assert prior[0].status == SINGLE
    # 同日乙区随后也确认低估：从单区升级为联查，并带上原工单号。
    escalated_day = single_day + [reading('H2', '乙区', 10, result_day=13, outcome=3.4, upper=3.0)]
    merged = plan_investigations(escalated_day, 20, prior=prior)
    assert len(merged) == 1
    assert merged[0].status == JOINT
    assert merged[0].merged_from == (prior[0].work_order,)


def test_pending_keeps_work_order_when_evidence_arrives():
    pending_day = [reading('I1', '甲区', 10, result_day=12, outcome=3.6, upper=3.0),
                   reading('I2', '乙区', 10, result_day=12, outcome=1.0, upper=3.0, missing=('amps',))]
    pending = plan_investigations(pending_day, 20)
    assert pending[0].sign == UNSIGNED
    resolved_day = [reading('I1', '甲区', 10, result_day=12, outcome=3.6, upper=3.0),
                    reading('I2', '乙区', 10, result_day=12, outcome=1.0, upper=3.0)]
    resolved = plan_investigations(resolved_day, 20, prior=pending)
    assert resolved[0].work_order == pending[0].work_order
    assert (resolved[0].status, resolved[0].sign) == (SINGLE, SIGNED)


def test_investigation_evidence_exposes_scope_sign_and_gauge_basis():
    day = [reading('J1', '甲区', 10, result_day=12, outcome=3.6, upper=3.0)]
    evidence = investigation_evidence(plan_investigations(day, 20))
    assert len(evidence) == 1
    row = evidence[0]
    assert row['开工范围'] == '甲区'
    assert '单区' in row['签认状态'] and '已签' in row['签认状态']
    assert 'J1' in row['测厚依据'] and '超上界' in row['测厚依据']
    assert row['触发单号'] == 'J1'


def test_sample_workbench_lists_investigation_ticket():
    report = execute(open_fixture()['records'])
    rows = report['investigations']
    assert rows and rows[0]['开工范围'] == '补镀线'
    assert rows[0]['触发单号'] == 'PL-1246'
    assert report['sections'][4]['investigation_rows'] == rows
    assert report['sections'][4]['investigation_title'] == '厚差低估排查单'


def test_replay_actual_does_not_change_training_or_calibration():
    fixture = open_fixture()
    baseline = [dict(row) for row in fixture['records']]
    mutated = [dict(row) for row in fixture['records']]
    for row in mutated:
        if row['day'] == 70 and row['cohort'] == '吊镀线':
            row['outcome'] = 50.0  # 离谱的回放实绩
    before = ShiftDossier(baseline, 96)
    after = ShiftDossier(mutated, 96)
    base_cal, _ = before.grading()
    mut_cal, _ = after.grading()
    assert before.feature_stamp.fingerprint == after.feature_stamp.fingerprint
    assert base_cal.parameters == mut_cal.parameters
    assert [row.key for row in before.history.train] == [row.key for row in after.history.train]
