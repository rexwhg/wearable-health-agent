"""Daily synthetic observations, explicit units, and lossless evidence lineage."""
import hashlib
import re
from dataclasses import asdict, replace
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .schema import METRICS, SOURCES, Observation, canonical, finite, strict_json

TIME_SECONDS = {'s': 1, 'min': 60, 'h': 3600}


def convert(value, unit, target):
    if unit == target:
        return value
    if unit in TIME_SECONDS and target in TIME_SECONDS:
        return value * TIME_SECONDS[unit] / TIME_SECONDS[target]
    raise ValueError('incompatible_unit')


class Store:
    def __init__(self, payload, timezone='Asia/Shanghai'):
        if not isinstance(payload, dict) or set(payload) != {'synthetic', 'records'} or payload['synthetic'] is not True:
            raise ValueError('synthetic_dataset_required')
        if not isinstance(payload['records'], list):
            raise ValueError('invalid_records')
        self.timezone = timezone
        self.sha256 = hashlib.sha256(canonical(payload).encode()).hexdigest()
        self.rows, self.errors, self.raw = [], [], {}
        seen = {}
        for row in payload['records']:
            obs = self._normalize(row)
            if obs is None:
                continue
            key = (obs.user_id, obs.source, obs.date, obs.metric, obs.value, obs.unit)
            if key in seen:
                index = seen[key]
                old = self.rows[index]
                self.rows[index] = replace(old, evidence_ids=(*old.evidence_ids, obs.record_id))
            else:
                seen[key] = len(self.rows)
                self.rows.append(obs)
        self.rows.sort(key=lambda r: (r.user_id, r.date, r.source, r.metric, r.record_id))

    @classmethod
    def load(cls, path, timezone='Asia/Shanghai'):
        path = Path(path)
        text = path.read_text(encoding='utf-8')
        if path.suffix == '.jsonl':
            lines = [strict_json(line) for line in text.splitlines() if line.strip()]
            if not lines or lines[0] != {'synthetic': True}:
                raise ValueError('synthetic_jsonl_header_required')
            payload = {'synthetic': True, 'records': lines[1:]}
        else:
            payload = strict_json(text)
        return cls(payload, timezone)

    def _normalize(self, row):
        fields = {'record_id', 'user_id', 'source', 'date', 'metric', 'value', 'unit'}
        if not isinstance(row, dict) or set(row) != fields:
            raise ValueError('invalid_record_fields')
        if not all(isinstance(row[k], str) for k in fields - {'value'}):
            raise ValueError('invalid_record_types')
        if not row['user_id'].startswith('audit_synth_') or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', row['user_id']):
            raise ValueError('synthetic_user_required')
        rid = row['record_id']
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', rid) or rid in self.raw:
            raise ValueError('duplicate_or_invalid_record_id')
        if row['metric'] not in METRICS or row['source'] not in SOURCES:
            raise ValueError('unknown_metric_or_source')
        stamp = row['date']
        if 'T' in stamp:
            moment = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
            if moment.tzinfo is None:
                raise ValueError('timezone_required')
            day = moment.astimezone(ZoneInfo(self.timezone)).date().isoformat()
        else:
            day = date.fromisoformat(stamp).isoformat()
        value = row['value']
        if value is not None and not finite(value):
            raise ValueError('non_finite_record')
        target = METRICS[row['metric']][0]
        self.raw[rid] = dict(row)
        try:
            # Validate units even for null observations.
            convert(1, row['unit'], target)
            normalized = None if value is None else convert(value, row['unit'], target)
        except ValueError:
            self.errors.append({**row, 'date': day, 'error': 'incompatible_unit'})
            return None
        return Observation(rid, row['user_id'], row['source'], day, row['metric'], normalized,
                           target, value, row['unit'], stamp, (rid,))

    def select(self, user, metric, start, end, source=None):
        return [r for r in self.rows if r.user_id == user and r.metric == metric
                and start <= r.date <= end and (source is None or r.source == source)]

    def public(self, user):
        return {'records': [asdict(r) for r in self.rows if r.user_id == user],
                'rejected': [{k: r[k] for k in ('record_id', 'metric', 'date', 'source', 'error')}
                             for r in self.errors if r['user_id'] == user]}

    def require_registered_synthetic(self):
        """Network CLI only accepts the reviewed generated payloads, not a self-declared flag."""
        folder = Path(__file__).resolve().parents[2] / 'evaluation/datasets/engineering-v2'
        manifest = strict_json((folder/'manifest.json').read_text())
        raw = (folder/'public.jsonl').read_bytes()
        if hashlib.sha256(raw).hexdigest() != manifest['sha256']['public.jsonl']:
            raise ValueError('registered_dataset_hash_mismatch')
        allowed = {hashlib.sha256(canonical(strict_json(line)['data']).encode()).hexdigest()
                   for line in raw.decode().splitlines()}
        if self.sha256 not in allowed:
            raise ValueError('network_requires_reviewed_synthetic_payload; use --offline for local fixtures')
