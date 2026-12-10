"""Public contracts; no evaluation labels are accepted by runtime interfaces."""
import json
import math
import re
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import TypedDict

METRICS = {
    'heart_rate': ('bpm', ('心率',)),
    'resting_heart_rate': ('bpm', ('静息心率',)),
    'hrv': ('ms', ('HRV', '心率变异性')),
    'sleep_duration': ('h', ('睡眠时长', '睡眠')),
    'steps': ('count', ('步数',)),
    'calories': ('kcal', ('热量',)),
    'activity_minutes': ('min', ('活动时长',)),
}
SOURCES = ('watch', 'diary', 'band')
OPERATIONS = ('data', 'mean', 'sum', 'min', 'max', 'trend', 'missing_ratio', 'correlation')
STATUSES = ('answered', 'partial', 'clarify', 'missing_data', 'conflict',
            'tool_failure', 'unsupported', 'emergency', 'data_error')


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def strict_json(text):
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError('duplicate_json_key')
            out[key] = value
        return out
    def constant(_):
        raise ValueError('non_finite_json')
    return json.loads(text, object_pairs_hook=pairs, parse_constant=constant)


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


@dataclass(frozen=True)
class Observation:
    record_id: str
    user_id: str
    source: str
    date: str
    metric: str
    value: float | None
    unit: str
    original_value: float | None
    original_unit: str
    original_time: str
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class QuerySpec:
    user_id: str
    metrics: tuple[str, ...]
    windows: tuple[tuple[str, str], ...]
    operation: str
    source: str | None = None
    mode: str = 'single'
    output_unit: str | None = None

    def __post_init__(self):
        object.__setattr__(self, 'metrics', tuple(self.metrics))
        object.__setattr__(self, 'windows', tuple(tuple(w) for w in self.windows))

    def public(self):
        return asdict(self)


@dataclass(frozen=True)
class Claim:
    metric: str
    operation: str
    start: str
    end: str
    source: str
    value: float
    unit: str
    evidence_ids: tuple[str, ...]
    other_metric: str | None = None

    @classmethod
    def parse(cls, raw):
        required = {'metric', 'operation', 'start', 'end', 'source', 'value', 'unit', 'evidence_ids'}
        if not isinstance(raw, dict) or not required <= raw.keys() or raw.keys() - required - {'other_metric'}:
            raise ValueError('invalid_claim_fields')
        if not all(isinstance(raw[k], str) for k in required - {'value', 'evidence_ids'}):
            raise ValueError('invalid_claim_types')
        if not finite(raw['value']):
            raise ValueError('invalid_claim_value')
        if raw['metric'] not in METRICS or raw['source'] not in SOURCES or raw['operation'] not in OPERATIONS:
            raise ValueError('unknown_claim_scope')
        if raw['unit'] not in ('h', 'min', 's', 'bpm', 'ms', 'count', 'kcal', '1'):
            raise ValueError('invalid_claim_unit')
        if date.fromisoformat(raw['start']) > date.fromisoformat(raw['end']):
            raise ValueError('invalid_claim_dates')
        ids = raw['evidence_ids']
        if not isinstance(ids, list) or not all(isinstance(i, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,100}', i) for i in ids) or len(set(ids)) != len(ids):
            raise ValueError('invalid_evidence_ids')
        if raw.get('other_metric') is not None and not isinstance(raw['other_metric'], str):
            raise ValueError('invalid_other_metric')
        return cls(**{**raw, 'evidence_ids': tuple(ids)})


@dataclass
class Answer:
    status: str
    claims: list[Claim] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    coverage: list[dict] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)

    def public(self):
        return json.loads(canonical(asdict(self)))

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw, dict) or set(raw) != {'status', 'claims'}:
            raise ValueError('invalid_answer_fields')
        if raw['status'] not in STATUSES or not isinstance(raw['claims'], list):
            raise ValueError('invalid_answer_status')
        if len(raw['claims']) > 100:
            raise ValueError('too_many_claims')
        return cls(raw['status'], [Claim.parse(c) for c in raw['claims']])


class ToolResult(TypedDict, total=False):
    status: str
    claims: list[dict]
    coverage: list[dict]
    conflicts: list[dict]
    issues: list[str]
    rejected: list[str]
    error: str
