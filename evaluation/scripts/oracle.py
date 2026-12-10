"""Evaluation-only arithmetic. Imports no production runtime code."""
from datetime import date, datetime
from decimal import Decimal
from math import sqrt
from zoneinfo import ZoneInfo

UNITS = {'steps': 'count', 'sleep_duration': 'h', 'resting_heart_rate': 'bpm',
         'heart_rate': 'bpm', 'hrv': 'ms', 'activity_minutes': 'min', 'calories': 'kcal'}


def golden(data, request, timezone='Asia/Shanghai'):
    rows, seen, invalid = [], {}, []
    for raw in data['records']:
        if raw['user_id'] != request['user_id']:
            continue
        day = raw['date']
        if 'T' in day:
            day = datetime.fromisoformat(day.replace('Z', '+00:00')).astimezone(ZoneInfo(timezone)).date().isoformat()
        value = None if raw['value'] is None else Decimal(str(raw['value']))
        scale = {'h': Decimal(3600), 'min': Decimal(60), 's': Decimal(1)}
        target = UNITS[raw['metric']]
        if raw['unit'] != target:
            if raw['unit'] not in scale or target not in scale:
                invalid.append({**raw, 'day': day})
                continue
            value = value*scale[raw['unit']]/scale[target] if value is not None else None
        key = (raw['source'], day, raw['metric'], value)
        if key in seen:
            seen[key]['ids'].append(raw['record_id'])
        else:
            row = {'day': day, 'metric': raw['metric'], 'source': raw['source'], 'value': value, 'ids': [raw['record_id']]}
            rows.append(row)
            seen[key] = row
    claims, cover = [], []
    conflict, data_error, missing = False, False, False
    operation = request['operation']
    for metric in request['metrics'][:1] if operation == 'correlation' else request['metrics']:
        for lo, hi in request['windows']:
            selected = [r for r in rows if r['metric'] == metric and lo <= r['day'] <= hi
                        and (request.get('source') is None or r['source'] == request['source'])]
            if any(r['metric'] in request['metrics'] and lo <= r['day'] <= hi and
                   (request.get('source') is None or r['source'] == request['source']) for r in invalid):
                data_error = True
                continue
            for day in {r['day'] for r in selected}:
                conflict |= len({r['value'] for r in selected if r['day'] == day and r['value'] is not None}) > 1
            sources = [request['source']] if request.get('source') else sorted({r['source'] for r in selected})
            if not sources:
                missing = True
            for source in sources:
                group = sorted([r for r in selected if r['source'] == source], key=lambda r: r['day'])
                if len({r['day'] for r in group if r['value'] is not None}) != len([r for r in group if r['value'] is not None]):
                    conflict = True
                    continue
                vals = [r['value'] for r in group if r['value'] is not None]
                days = (date.fromisoformat(hi)-date.fromisoformat(lo)).days+1
                cover.append(dict(metric=metric, source=source, start=lo, end=hi, observed_days=len(vals), expected_days=days))
                unit = '1' if operation in ('correlation', 'missing_ratio') else UNITS[metric]
                value = None
                evidence = group
                if operation == 'missing_ratio': value = Decimal(days-len(vals))/days
                elif vals:
                    if operation == 'mean': value = sum(vals)/len(vals)
                    elif operation == 'sum': value = sum(vals)
                    elif operation == 'min': value = min(vals)
                    elif operation == 'max': value = max(vals)
                    elif operation == 'trend' and len(vals) > 1: value = vals[-1]-vals[0]
                    elif operation == 'correlation':
                        right = [r for r in rows if r['metric'] == request['metrics'][1] and r['source'] == source and lo <= r['day'] <= hi]
                        evidence = group+right
                        pairs = [(r['value'], s['value']) for r in group for s in right
                                 if r['day'] == s['day'] and r['value'] is not None and s['value'] is not None]
                        if len(pairs) > 1:
                            x, y = zip(*pairs)
                            mx, my = sum(x)/len(x), sum(y)/len(y)
                            numerator = sum((a-mx)*(b-my) for a, b in pairs)
                            denominator = sqrt(float(sum((a-mx)**2 for a in x)*sum((b-my)**2 for b in y)))
                            value = Decimal(str(float(numerator)/denominator)) if denominator else None
                items = [(r['day'], r['day'], r['value'], [r]) for r in group if r['value'] is not None] if operation == 'data' else [(lo, hi, value, evidence)]
                if not items or any(v is None for _, _, v, _ in items): missing = True
                for start, end, value, evidence in items:
                    if value is None: continue
                    out_unit = request.get('output_unit') or unit
                    if out_unit != unit: value = value*scale[unit]/scale[out_unit]
                    item = dict(metric=metric, operation=operation, start=start, end=end, source=source,
                                value=float(value), unit=out_unit, evidence_ids=sorted(i for r in evidence for i in r['ids']))
                    if operation == 'correlation': item['other_metric'] = request['metrics'][1]
                    claims.append(item)
    status = 'data_error' if data_error else 'conflict' if conflict else 'partial' if claims and missing else 'answered' if claims else 'missing_data'
    return {'status': status, 'claims': claims, 'coverage': cover}
