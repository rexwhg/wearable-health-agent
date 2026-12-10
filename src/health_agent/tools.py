"""Read-only scoped statistics. This module cannot read labels or expected plans."""
import math
import statistics
from dataclasses import asdict
from datetime import date

from .data import convert
from .schema import METRICS, OPERATIONS, SOURCES, ToolResult

PARAMETERS = {
    'type': 'object', 'additionalProperties': False,
    'properties': {
        'metric': {'type': 'string', 'enum': list(METRICS)},
        'operation': {'type': 'string', 'enum': list(OPERATIONS)},
        'start': {'type': 'string', 'description': 'Inclusive YYYY-MM-DD'},
        'end': {'type': 'string', 'description': 'Inclusive YYYY-MM-DD'},
        'source': {'type': 'string', 'enum': list(SOURCES)},
        'other_metric': {'type': 'string', 'enum': list(METRICS)},
        'unit': {'type': 'string', 'description': 'Optional compatible output unit'},
    }, 'required': ['metric', 'operation', 'start', 'end'],
}
TOOL = {'type': 'function', 'function': {
    'name': 'statistics', 'description': (
        'Query authorized synthetic daily records. No interpolation. One result per source. '
        'mean uses observed days; sum requires at least one observation; trend is last minus first. '
        'missing_ratio uses all calendar days; correlation uses paired days. '
        'Comparison: call each window, keep both claims; renderer computes second minus first. '
        'Retain conflict and missing-data status. Never combine different sources into one value.'),
    'parameters': PARAMETERS,
}}


def conflicts(rows):
    by_key = {}
    for row in rows:
        if row.value is not None:
            by_key.setdefault((row.date, row.metric), set()).add(row.value)
    return any(len(values) > 1 for values in by_key.values())


def number(rows, operation, start, end, other=()):
    values = [r.value for r in rows if r.value is not None]
    if operation == 'missing_ratio':
        count = len({r.date for r in rows if r.value is not None})
        return 1 - count / ((date.fromisoformat(end) - date.fromisoformat(start)).days + 1)
    if not values:
        return None
    if operation == 'mean':
        return statistics.mean(values)
    if operation == 'sum':
        return sum(values)
    if operation == 'min':
        return min(values)
    if operation == 'max':
        return max(values)
    if operation == 'trend':
        return values[-1] - values[0] if len(values) > 1 else None
    if operation == 'correlation':
        second = {r.date: r.value for r in other if r.value is not None}
        pairs = [(r.value, second[r.date]) for r in rows if r.value is not None and r.date in second]
        if len(pairs) < 2 or len({p[0] for p in pairs}) < 2 or len({p[1] for p in pairs}) < 2:
            return None
        return statistics.correlation(*zip(*pairs))
    raise ValueError('unsupported_statistic')


def execute(store, user, args) -> ToolResult:
    required = {'metric', 'operation', 'start', 'end'}
    if not isinstance(args, dict) or not required <= args.keys() or args.keys() - PARAMETERS['properties'].keys():
        return {'error': 'invalid_arguments'}
    if not all(isinstance(v, str) for v in args.values()):
        return {'error': 'invalid_argument_type'}
    metric, op = args['metric'], args['operation']
    if metric not in METRICS or op not in OPERATIONS or args.get('source', 'watch') not in SOURCES:
        return {'error': 'unsupported_parameter'}
    if (op == 'correlation') != ('other_metric' in args) or args.get('other_metric', metric) not in METRICS:
        return {'error': 'invalid_other_metric'}
    try:
        start, end = date.fromisoformat(args['start']), date.fromisoformat(args['end'])
        if not 0 <= (end - start).days <= 365:
            return {'error': 'invalid_date_range'}
        natural_unit = '1' if op in ('missing_ratio', 'correlation') else METRICS[metric][0]
        unit = args.get('unit', natural_unit)
        convert(1, natural_unit, unit)
    except ValueError:
        return {'error': 'invalid_dates_or_unit'}
    start, end = start.isoformat(), end.isoformat()
    rejected = [r['record_id'] for r in store.errors if r['user_id'] == user and r['metric'] in
                (metric, args.get('other_metric')) and start <= r['date'] <= end
                and (not args.get('source') or r['source'] == args['source'])]
    if rejected:
        return {'status': 'data_error', 'claims': [], 'issues': ['invalid_source_records'], 'rejected': rejected}
    rows = store.select(user, metric, start, end, args.get('source'))
    sources = [args['source']] if args.get('source') else sorted({r.source for r in rows})
    claims, coverage = [], []
    other_rows = store.select(user, args.get('other_metric'), start, end, args.get('source'))
    conflict = conflicts(rows + other_rows)
    for source in sources:
        selected = [r for r in rows if r.source == source]
        other = store.select(user, args.get('other_metric'), start, end, source)
        if conflicts(selected) or conflicts(other):
            conflict = True
            continue  # Same-source ambiguity must not be averaged away.
        observed = len({r.date for r in selected if r.value is not None})
        coverage.append({'metric': metric, 'source': source, 'start': start, 'end': end,
                         'observed_days': observed, 'expected_days': (date.fromisoformat(end)-date.fromisoformat(start)).days+1})
        if op == 'data':
            groups = [(r.date, r.date, r.value, [r]) for r in selected if r.value is not None]
        else:
            groups = [(start, end, number(selected, op, start, end, other), selected + other)]
        for lo, hi, value, evidence in groups:
            if value is None or not math.isfinite(value):
                continue
            claim = {'metric': metric, 'operation': op, 'start': lo, 'end': hi, 'source': source,
                     'value': convert(value, natural_unit, unit), 'unit': unit,
                     'evidence_ids': sorted(i for r in evidence for i in r.evidence_ids)}
            if op == 'correlation':
                claim['other_metric'] = args['other_metric']
            claims.append(claim)
    return {'status': 'conflict' if conflict else 'answered' if claims else 'missing_data',
            'claims': claims, 'coverage': coverage,
            'conflicts': [asdict(r) for r in rows + other_rows] if conflict else []}


class ToolSession:
    def __init__(self, store, user, fault=None):
        self.store, self.user, self.fault = store, user, fault
        self.calls = 0

    def call(self, args):
        self.calls += 1
        if self.fault == 'persistent' or self.fault == 'once' and self.calls == 1:
            return {'error': 'temporary_tool_failure'}
        if self.fault == 'malformed':
            return {'error': 'invalid_tool_response'}
        result = execute(self.store, self.user, args)
        return result
