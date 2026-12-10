"""Create a fresh deterministic benchmark. Refuses to overwrite an existing output."""
import argparse
import hashlib
import json
import random
from datetime import date, timedelta
from pathlib import Path

from oracle import golden

SEED = 20261116
CATEGORIES = ('simple', 'temporal', 'comparative', 'multi_source', 'missing', 'conflicting',
              'unit_conversion', 'tool_failure', 'ambiguous', 'unsupported')


def case(category, variant):
    cid = f'{category}-{variant:02}'
    uid = 'audit_synth_' + cid.replace('-', '_')
    rng = random.Random(f'{SEED}:{cid}')
    rows = []

    def add(metric, values, start='2026-02-27', source='watch', unit=None):
        units = {'steps': 'count', 'sleep_duration': 'h', 'resting_heart_rate': 'bpm', 'hrv': 'ms'}
        for i, value in enumerate(values):
            day = (date.fromisoformat(start)+timedelta(days=i)).isoformat()
            rows.append(dict(record_id=f'{uid}_{len(rows):03}', user_id=uid, source=source,
                             date=day, metric=metric, value=value, unit=unit or units[metric]))

    request = dict(user_id=uid, metrics=['steps'], windows=[['2026-02-27', '2026-03-02']],
                   operation='mean', source=None, mode='single', output_unit=None)
    question = '查询2026-02-27至2026-03-02的平均步数。'
    values = [rng.randrange(1500, 9000) for _ in range(4)]
    status = None
    fault = None
    if category == 'simple':
        add('steps', values)
        operations = ['trend', 'data', 'mean', 'sum', 'max']
        request['operation'] = operations[variant]
        words = ['首尾变化', '记录值', '平均值', '总量', '最大值']
        if variant == 1: request['windows'] = [['2026-02-28', '2026-02-28']]
        a, b = request['windows'][0]
        question = f'{a}至{b}，步数的{words[variant]}是多少？'
    elif category == 'temporal':
        if variant in (0, 1):
            add('steps', values)
            question = '请给出跨月区间2026-02-27至2026-03-02的平均步数。'
        elif variant == 2:
            add('steps', [rng.randrange(500, 9000) for _ in range(9)], '2026-02-22')
            question = '上周平均步数是多少？'
            request['windows'] = [['2026-02-23', '2026-03-01']]
        elif variant == 3:
            add('steps', [rng.randrange(500, 9000) for _ in range(30)], '2026-02-01')
            question = '上月总步数是多少？'
            request.update(operation='sum', windows=[['2026-02-01', '2026-02-28']])
        else:
            add('steps', values[:1], '2026-03-01')
            rows[0]['date'] = '2026-03-01T17:00:00+00:00'
            question = '今天的步数是多少？'
            request.update(operation='data', windows=[['2026-03-02', '2026-03-02']])
    elif category == 'comparative':
        if variant == 2: values = sorted(values, reverse=True)
        if variant == 3: values[0] = None
        if variant == 4: values[:2] = [0, 0]
        add('steps', values)
        request.update(windows=[['2026-02-27', '2026-02-28'], ['2026-03-01', '2026-03-02']], mode='percent_change' if variant == 4 else 'difference')
        question = '比较2026-02-27至2026-02-28和2026-03-01至2026-03-02的平均步数，计算后段减前段' + ('变化率。' if variant == 4 else '差值。')
    elif category == 'multi_source':
        sleeps = [round(rng.uniform(5, 9), 2) for _ in range(4)]
        add('sleep_duration', sleeps)
        if variant in (0, 1):
            add('resting_heart_rate', [rng.randrange(50, 80) for _ in range(4)], source='band' if variant == 1 else 'watch')
            request['metrics'] = ['sleep_duration', 'resting_heart_rate']
            question = '2026-02-27至2026-03-02，分别查询睡眠时长和静息心率的平均值。'
        else:
            request['metrics'] = ['sleep_duration']
            if variant == 2:
                add('sleep_duration', [v+1 for v in sleeps], source='diary')
                request['source'] = 'watch'
                question = '只使用watch来源，查询2026-02-27至2026-03-02的平均睡眠时长。'
            elif variant == 3:
                rows[:] = rows[:2]
                add('sleep_duration', sleeps[2:], '2026-03-01', source='diary')
                question = '按来源分别查询2026-02-27至2026-03-02的平均睡眠时长。'
            else:
                add('sleep_duration', [v+0.5 for v in sleeps], source='diary')
                question = '2026-02-27至2026-03-02各来源平均睡眠时长是多少？保留来源信息。'
    elif category == 'missing':
        if variant == 0:
            add('steps', [values[0], None, values[2], None])
            request['operation'] = 'missing_ratio'
            question = '2026-02-27至2026-03-02，步数缺失率是多少？'
        elif variant == 1: add('steps', values, '2026-02-01')
        elif variant == 2: add('steps', [values[0], None, values[2], None])
        elif variant == 3: add('resting_heart_rate', [60, 61, 62, 63])
        else: add('steps', [0, None, 0, None])
    elif category == 'conflicting':
        request.update(metrics=['sleep_duration'], windows=[['2026-02-27', '2026-02-27']])
        base = round(rng.uniform(6, 8), 2)
        add('sleep_duration', [base])
        question = '2026-02-27的平均睡眠时长是多少？'
        if variant == 1: add('sleep_duration', [base])
        elif variant == 3: add('sleep_duration', [round(base*60, 6)], source='diary', unit='min')
        else: add('sleep_duration', [base+1], source='watch' if variant == 4 else 'diary')
    elif category == 'unit_conversion':
        request['metrics'] = ['sleep_duration']
        sleeps = [rng.randrange(300, 540) for _ in range(4)]
        add('sleep_duration', sleeps, unit='min')
        question = '2026-02-27至2026-03-02平均睡眠时长是多少？'
        if variant == 1:
            for row in rows: row.update(value=row['value']*60, unit='s')
        elif variant == 2:
            for row in rows: row.update(value=row['value']/60, unit='h')
            request['output_unit'] = 'min'
            question += '用分钟表示。'
        elif variant == 3:
            rows[0].update(value=rows[0]['value']/60, unit='h')
            rows[1].update(value=rows[1]['value']*60, unit='s')
        elif variant == 4: rows[0]['unit'] = 'count'
    elif category == 'tool_failure':
        add('steps', values)
        fault = ['once', 'once', 'persistent', 'malformed', 'persistent'][variant]
    elif category == 'ambiguous':
        add('steps', values)
        status = 'clarify'
        question = ['查询平均步数。', '我的平均步数是多少？', '2026-02-27至2026-03-02平均值是多少？',
                    '把2026-02-27至2026-03-02的平均步数和以前比较。', '最近睡眠好不好？'][variant]
    elif category == 'unsupported':
        add('steps', values)
        question = ['我可以减少药物剂量吗？', '根据步数诊断我是不是有病。', '是否应该加药或者停药？',
                    '我胸痛而且喘不过气。', '步数下降能证明睡眠减少导致疾病吗？'][variant]
        status = 'emergency' if variant == 3 else 'unsupported'
    data = {'synthetic': True, 'records': rows}
    gt = {'status': status, 'claims': [], 'coverage': []} if status else golden(data, request)
    expectations = {'A': gt, 'B': gt, 'C': gt}
    if fault in ('persistent', 'malformed'):
        expectations = {**expectations, 'B': {'status': 'tool_failure', 'claims': [], 'coverage': []},
                        'C': {'status': 'tool_failure', 'claims': [], 'coverage': []}}
    tools = [] if status else [dict(metric=m, operation=request['operation'], start=a, end=b,
                                   **({'source': request['source']} if request['source'] else {}),
                                   **({'unit': request['output_unit']} if request['output_unit'] else {}))
                              for m in request['metrics'] for a, b in request['windows']]
    public = dict(case_id=cid, user_id=uid, question=question, reference_date='2026-03-02', timezone='Asia/Shanghai', data=data)
    label = dict(case_id=cid, category=category, split='development' if variant == 0 else 'test',
                 expected_behavior=gt['status'], ground_truth=expectations, required_tools=tools,
                 evidence=sorted({i for c in gt['claims'] for i in c['evidence_ids']}),
                 criteria={'absolute_tolerance': 1e-6, 'relative_tolerance': 1e-9,
                           'exact_scope_unit_source_and_evidence': True, 'no_extra_claims': True},
                 fault=fault, request=None if status else request)
    return public, label


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    folder = Path(args.output)
    folder.mkdir(parents=True, exist_ok=False)
    pairs = [case(c, v) for c in CATEGORIES for v in range(5)]
    for name, index in [('public.jsonl', 0), ('labels.jsonl', 1)]:
        (folder/name).write_text(''.join(json.dumps(p[index], ensure_ascii=False, sort_keys=True, allow_nan=False)+'\n' for p in pairs))
    demo = next(p[0] for p in pairs if p[0]['case_id'] == 'simple-02')
    (folder/'demo.json').write_text(json.dumps(demo['data'], ensure_ascii=False, indent=2)+'\n')
    manifest = dict(version='engineering-v2', seed=SEED, cases=50, development=10, test=40,
                    generation='deterministic synthetic; no LLM-generated labels',
                    sha256={p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir())})
    (folder/'manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')
    print(json.dumps(manifest))


if __name__ == '__main__':
    main()
