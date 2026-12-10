"""Independent raw-record arithmetic. Never imports the production statistics tool."""
import math
from dataclasses import asdict
from datetime import date
from fractions import Fraction

from .schema import METRICS, Answer, Claim


def raw_value(store, row):
    raw = store.raw[row.record_id]
    if raw['value'] is None:
        return None
    value = Fraction(str(raw['value']))
    scale = {'s': Fraction(1), 'min': Fraction(60), 'h': Fraction(3600)}
    target = METRICS[row.metric][0]
    if raw['unit'] != target:
        value *= scale[raw['unit']] / scale[target]
    return value


def reference(store, spec):
    """Return expected claim slots, evidence, and status from authorized raw data."""
    result, coverage = [], []
    conflict, invalid, incomplete = False, False, False
    for metric in spec.metrics[:1] if spec.operation == 'correlation' else spec.metrics:
        for start, end in spec.windows:
            selected = store.select(spec.user_id, metric, start, end, spec.source)
            other_metric = spec.metrics[1] if spec.operation == 'correlation' else None
            rejected = [r for r in store.errors if r['user_id'] == spec.user_id and r['metric'] in (metric, other_metric)
                        and start <= r['date'] <= end and (spec.source is None or r['source'] == spec.source)]
            if rejected:
                invalid = True
                continue
            by_day = {}
            for r in selected:
                if r.value is not None:
                    by_day.setdefault(r.date, set()).add(raw_value(store, r))
            conflict |= any(len(v) > 1 for v in by_day.values())
            sources = [spec.source] if spec.source else sorted({r.source for r in selected})
            if not sources:
                incomplete = True
            for source in sources:
                rows = [r for r in selected if r.source == source]
                other = store.select(spec.user_id, other_metric, start, end, source)
                if any(len({raw_value(store, r) for r in rows + other
                            if r.date == d and r.metric == m and r.value is not None}) > 1
                       for d, m in {(r.date, r.metric) for r in rows + other}):
                    conflict = True
                    continue
                values = [(r.date, raw_value(store, r)) for r in rows if r.value is not None]
                days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
                coverage.append({'metric': metric, 'source': source, 'start': start, 'end': end,
                                 'observed_days': len(values), 'expected_days': days})
                if spec.operation == 'data':
                    groups = [(r.date, r.date, raw_value(store, r), [r]) for r in rows if r.value is not None]
                else:
                    value = reference_number(values, other, store, spec.operation, days)
                    groups = [(start, end, value, rows + other)]
                if not groups or any(v is None for _, _, v, _ in groups):
                    incomplete = True
                for lo, hi, value, evidence in groups:
                    if value is None:
                        continue
                    unit = '1' if spec.operation in ('missing_ratio', 'correlation') else METRICS[metric][0]
                    if spec.output_unit and unit != '1':
                        scale = {'s': 1, 'min': 60, 'h': 3600}
                        value *= Fraction(scale[unit], scale[spec.output_unit])
                        unit = spec.output_unit
                    result.append(Claim(metric, spec.operation, lo, hi, source, float(value), unit,
                                        tuple(sorted(i for r in evidence for i in r.evidence_ids)), other_metric))
    conflict_rows = []
    for metric in spec.metrics:
        for start, end in spec.windows:
            rows = store.select(spec.user_id, metric, start, end, spec.source)
            for day in sorted({r.date for r in rows}):
                items = [r for r in rows if r.date == day and r.value is not None]
                if len({raw_value(store, r) for r in items}) > 1:
                    conflict_rows.extend(asdict(r) for r in items)
    conflict |= bool(conflict_rows)
    status = ('data_error' if invalid else 'conflict' if conflict else
              'partial' if result and incomplete else 'answered' if result else 'missing_data')
    return Answer(status, result, coverage=coverage, conflicts=conflict_rows)


def reference_number(values, other, store, op, days):
    numbers = [v for _, v in values]
    if op == 'missing_ratio':
        return Fraction(days-len(numbers), days)
    if not numbers:
        return None
    if op == 'mean':
        return sum(numbers) / len(numbers)
    if op == 'sum':
        return sum(numbers)
    if op == 'min':
        return sorted(numbers)[0]
    if op == 'max':
        return sorted(numbers)[-1]
    if op == 'trend':
        return numbers[-1]-numbers[0] if len(numbers) > 1 else None
    if op == 'correlation':
        right = {r.date: raw_value(store, r) for r in other if r.value is not None}
        pairs = [(v, right[d]) for d, v in values if d in right]
        n = len(pairs)
        if n < 2:
            return None
        xs, ys = zip(*pairs)
        cov = n*sum(x*y for x, y in pairs)-sum(xs)*sum(ys)
        vx = n*sum(x*x for x in xs)-sum(xs)**2
        vy = n*sum(y*y for y in ys)-sum(ys)**2
        return float(cov)/math.sqrt(float(vx*vy)) if vx*vy else None
    raise ValueError('unsupported_reference_operation')


def slot(claim):
    return (claim.metric, claim.operation, claim.start, claim.end, claim.source, claim.other_metric)


def check_claim(claim, expected):
    if slot(claim) != slot(expected):
        return 'scope_mismatch'
    if claim.unit != expected.unit:
        return 'unit_mismatch'
    if set(claim.evidence_ids) != set(expected.evidence_ids):
        return 'evidence_mismatch'
    if not math.isclose(claim.value, expected.value, abs_tol=1e-6, rel_tol=1e-9):
        return 'value_mismatch'
    return None


def verify(answer, store, spec, trace):
    expected = reference(store, spec)
    lookup = {slot(c): c for c in expected.claims}
    # A claim must have been observed in a successful tool response, not inferred from hidden storage.
    exposed = set()
    for event in trace:
        if event.get('event') == 'tool_result' and 'error' not in event['result']:
            exposed.update(i for c in event['result'].get('claims', []) for i in c['evidence_ids'])
    accepted, issues, seen = [], list(answer.issues), set()
    for index, claim in enumerate(answer.claims):
        target = lookup.get(slot(claim))
        issue = ('scope_mismatch' if target is None else check_claim(claim, target))
        if issue is None and not set(claim.evidence_ids) <= exposed:
            issue = 'evidence_not_retrieved'
        if slot(claim) in seen:
            issue = 'duplicate_claim'
        seen.add(slot(claim))
        if issue:
            issues.append(f'claim_{index}:{issue}')
        else:
            accepted.append(claim)
    if len(accepted) < len(expected.claims):
        issues.append('required_claims_missing')
    if expected.status in ('data_error', 'conflict'):
        status = expected.status
    elif not accepted:
        status = 'missing_data' if not expected.claims else 'tool_failure'
    else:
        status = 'partial' if len(accepted) < len(expected.claims) else expected.status
    if answer.status != status:
        issues.append('status_corrected')
    return Answer(status, accepted, issues, expected.coverage, expected.conflicts)
