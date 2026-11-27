"""厚差低估排查单。

沿用拟合窗冻结的厚差树与独立校准区间：回放实绩越过上界才算低估。
按工日与作业区归档证据，领班拿到首笔低估即开工，签认范围按下述规则确定：

* 两区以上同日确认低估：联查；已开工任务带原工单号并入，重跑不重复派工。
* 仅一个区确认低估：
  - 同日其他区均有单区测齐且无低估：签单区；
  - 同日其他区缺证：已确认区先查，暂待证等待补证，不签单区以免漏查共因。
* 截止前晚到但已成熟的回放样本同样参与排查。

本模块只读取回放实绩与冻结产物，不回写训练、校准或当班实绩，避免标签泄漏。
"""

from collections import defaultdict
from dataclasses import dataclass
from hashlib import blake2s

CONFIRMED = '确认低估'
CLEAR = '无低估'
INSUFFICIENT = '缺证'

SINGLE = '单区'
JOINT = '联查'
PENDING = '待证'

SIGNED = '已签'
UNSIGNED = '待签'


@dataclass(frozen=True, slots=True)
class Reading:
    """回放窗内单张单据的核验证据。"""

    key: str
    cohort: str
    day: int
    received: int
    result_day: int | None
    observed: bool
    outcome: float | None
    estimate: float
    lower: float | None
    upper: float | None
    missing: tuple[str, ...]

    def mature(self, as_of):
        # 实绩须在截止前回传，才算可判读的回放证据。
        return (self.observed and self.outcome is not None and self.upper is not None
                and self.result_day is not None and self.day <= self.result_day <= as_of)

    def underestimates(self, as_of):
        return self.mature(as_of) and self.outcome > self.upper

    def settled(self, as_of):
        # 单区测齐：量测齐全且实绩已成熟，才能判定该区无低估。
        return not self.missing and self.mature(as_of)


@dataclass(frozen=True, slots=True)
class Ticket:
    work_order: str
    day: int
    status: str
    sign: str
    zones: tuple[str, ...]
    evidence: tuple[tuple[str, str, float, float | None, float | None, float], ...]
    pending: tuple[str, ...] = ()
    merged_from: tuple[str, ...] = ()


def build_readings(records, assessments):
    """用冻结模型的核验结果装配回放证据。"""
    readings = []
    for record, assessment in zip(records, assessments, strict=True):
        readings.append(Reading(assessment.raw.key, record.cohort, record.day, record.received,
                                record.result_day, record.observed, assessment.raw.outcome,
                                assessment.estimate, assessment.lower, assessment.upper,
                                tuple(assessment.raw.missing)))
    return tuple(readings)


def zone_status(rows, as_of):
    triggers = tuple(sorted(row.key for row in rows if row.underestimates(as_of)))
    if triggers:
        return CONFIRMED, triggers, ()
    lacking = tuple(sorted(row.key for row in rows if not row.settled(as_of)))
    if lacking:
        return INSUFFICIENT, (), lacking
    return CLEAR, (), ()


def _work_order(day, zones):
    # 单号只由工日和作业区决定：补证后签认状态推进，重跑仍落到同一工单。
    raw = f'{day}|{",".join(zones)}'
    return 'WO-' + blake2s(raw.encode(), digest_size=4).hexdigest().upper()


def _trigger_evidence(zone_rows, evaluated):
    rows = []
    for cohort in sorted(evaluated):
        status, triggers, _ = evaluated[cohort]
        if status != CONFIRMED:
            continue
        by_key = {row.key: row for row in zone_rows[cohort]}
        for key in triggers:
            row = by_key[key]
            rows.append((cohort, key, row.estimate, row.lower, row.upper, row.outcome))
    return tuple(rows)


def _mint(day, status, zones, evidence, pending, prior):
    # 同工日同作业区的任务沿用原工单（重跑不重复派工），签认状态随证据推进；
    # 扩大为联查时并入已开工的单区工单，并带上它们的原工单号。
    zone_set = set(zones)
    same = next((item for item in prior
                 if item.day == day and set(item.zones) == zone_set), None)
    absorbed = {item.work_order for item in prior
                if item.day == day and set(item.zones) < zone_set}
    work_order = _work_order(day, zones)
    if same is not None:
        work_order = same.work_order
        absorbed.update(same.merged_from)
    return Ticket(work_order, day, status, UNSIGNED if status == PENDING else SIGNED,
                  zones, evidence, pending, tuple(sorted(absorbed)))


def _day_tickets(day, zone_rows, as_of, prior):
    evaluated = {cohort: zone_status(rows, as_of) for cohort, rows in zone_rows.items()}
    confirmed = tuple(sorted(cohort for cohort, (status, _, _) in evaluated.items()
                             if status == CONFIRMED))
    lacking = tuple(sorted(cohort for cohort, (status, _, _) in evaluated.items()
                           if status == INSUFFICIENT))
    if not confirmed:
        return ()
    evidence = _trigger_evidence(zone_rows, evaluated)
    if len(confirmed) >= 2:
        # 同日两区确认低估就联查；缺证区保留为补证提示。
        return (_mint(day, JOINT, confirmed, evidence, lacking, prior),)
    if lacking:
        # 缺证时已确认区先查，暂不签单区，以免漏查共因。
        return (_mint(day, PENDING, confirmed, evidence, lacking, prior),)
    return (_mint(day, SINGLE, confirmed, evidence, (), prior),)


def plan_investigations(readings, as_of, prior=()):
    """按工日归档回放证据并签发排查单。

    prior 为已开工排查单，用于把单区工单并入同日联查并避免重复派工；
    同一工日同一作业区集合的案件工单号恒定，因此重跑不会产生重复任务。
    """
    days = defaultdict(lambda: defaultdict(list))
    for reading in readings:
        days[reading.day][reading.cohort].append(reading)
    prior_list = tuple(prior)
    tickets = []
    for day in sorted(days):
        zone_rows = {cohort: tuple(sorted(rows, key=lambda item: item.key))
                     for cohort, rows in days[day].items()}
        tickets.extend(_day_tickets(day, zone_rows, as_of, prior_list))
    tickets.sort(key=lambda item: (item.day, item.zones, item.status))
    return tuple(tickets)


def _basis(ticket):
    parts = []
    for cohort, key, estimate, lower, upper, outcome in ticket.evidence:
        low = '—' if lower is None else f'{lower:.2f}'
        high = '—' if upper is None else f'{upper:.2f}'
        parts.append(f'{cohort} {key} 估计 {estimate:.2f} · 区间 [{low}, {high}] · '
                     f'实绩 {outcome:.2f}（超上界 {outcome - upper:+.2f}）')
    return '；'.join(parts)


def investigation_evidence(tickets):
    """工作台可查的开工范围、签认状态与测厚依据。"""
    rows = []
    for ticket in tickets:
        rows.append({'日': ticket.day, '工单号': ticket.work_order,
                     '开工范围': '、'.join(ticket.zones),
                     '签认状态': f'{ticket.status}·{ticket.sign}',
                     '测厚依据': _basis(ticket) or '—',
                     '触发单号': '、'.join(key for _, key, *_ in ticket.evidence),
                     '待补证区': '、'.join(ticket.pending) or '—',
                     '并入工单': '、'.join(ticket.merged_from) or '—'})
    return rows
