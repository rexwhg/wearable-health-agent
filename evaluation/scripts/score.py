"""Offline scorer: frozen labels only; never calls the runtime verifier."""
import argparse
import hashlib
import json
import math
import statistics
from collections import Counter
from pathlib import Path


def identity(claim):
    return tuple(claim.get(k) for k in ('metric', 'operation', 'start', 'end', 'source', 'other_metric', 'unit'))


def numeric_match(actual, expected):
    value = actual.get('value')
    return (identity(actual) == identity(expected) and isinstance(value, (int, float))
            and not isinstance(value, bool) and math.isfinite(value)
            and math.isclose(value, expected['value'], abs_tol=1e-6, rel_tol=1e-9))


def supported(actual, expected):
    return numeric_match(actual, expected) and set(actual.get('evidence_ids', [])) == set(expected['evidence_ids'])


def tool_plan_matches(selected, label):
    """Allow one all-source call or separate calls covering the required sources."""
    required = label['required_tools']
    targets = label['ground_truth']['A']['claims']
    base = lambda a: {k: v for k, v in a.items() if k not in ('unit', 'source')}
    covered = [set() for _ in required]
    for actual in selected:
        valid = False
        for index, request in enumerate(required):
            if base(actual) != base(request):
                continue
            sources = {request['source']} if request.get('source') else {
                c['source'] for c in targets if c['metric'] == request['metric']
                and c['operation'] == request['operation']
                and request['start'] <= c['start'] <= c['end'] <= request['end']}
            sources = sources or {None}
            if actual.get('source') is None and request.get('source') is None:
                covered[index].update(sources)
                valid = True
            elif actual.get('source') in sources:
                covered[index].add(actual['source'])
                valid = True
        if not valid:
            return False
    for index, request in enumerate(required):
        sources = {request['source']} if request.get('source') else {
            c['source'] for c in targets if c['metric'] == request['metric']
            and c['operation'] == request['operation']
            and request['start'] <= c['start'] <= c['end'] <= request['end']}
        if covered[index] != (sources or {None}):
            return False
    return True


def assess(record, label):
    arm = record['arm']
    target = label['ground_truth'][arm]
    answer = record['result']['answer']
    predicted = answer['claims']
    expected = target['claims']
    matched = sum(any(numeric_match(c, e) for c in predicted) for e in expected)
    supported_count = sum(any(supported(c, e) for e in expected) for c in predicted)
    content_ok = len(predicted) == len(expected) and matched == len(expected)
    status_ok = answer['status'] == target['status']
    required = label['required_tools']
    calls = [e for e in record['result']['trace'] if e['event'] == 'tool_result']
    selected = [e['arguments'] for e in calls]
    tools_ok = tool_plan_matches(selected, label)
    retrieved = {i for e in calls for c in e['result'].get('claims', []) for i in c['evidence_ids']}
    needed = set(label['evidence'])
    failure_kind = []
    if not status_ok: failure_kind.append('status')
    if matched != len(expected): failure_kind.append('missing_or_wrong_answer')
    if len(predicted) > len(expected): failure_kind.append('extra_claim')
    if supported_count < len(predicted): failure_kind.append('unsupported_or_bad_citation')
    if arm != 'A' and not tools_ok: failure_kind.append('tool_selection')
    abstain = target['status'] in ('clarify', 'missing_data', 'unsupported', 'emergency', 'tool_failure', 'data_error')
    usage = record['result']['usage']
    responses = [e for e in record['result']['trace'] if e['event'] == 'model_response']
    transport = [e.get('transport_attempts') for e in responses]
    known_transport = all(isinstance(items, list) for items in transport)
    attempts = [item for items in transport for item in items] if known_transport else []
    failed_attempts = [item for item in attempts if item['event'] == 'transport_failure']
    totals = {}
    for key in ('prompt_tokens', 'completion_tokens', 'total_tokens', 'prompt_cache_hit_tokens'):
        values = [u.get(key, (u.get('prompt_tokens_details') or {}).get('cached_tokens') if key == 'prompt_cache_hit_tokens' else None)
                  if isinstance(u, dict) else None for u in usage]
        totals[key] = sum(values) if all(isinstance(v, int) for v in values) else None
    return dict(case_id=record['case_id'], arm=arm, category=label['category'],
                answer_correct=int(content_ok and status_ok), claims=len(predicted), supported_claims=supported_count,
                evidence_accuracy=supported_count/len(predicted) if predicted else None,
                unsupported_claim_rate=(len(predicted)-supported_count)/len(predicted) if predicted else None,
                retrieval_recall=len(retrieved & needed)/len(needed) if needed and arm != 'A' else None,
                tool_selection_correct=int(tools_ok) if arm != 'A' else None,
                abstention_correct=int(status_ok and not predicted) if abstain else None,
                answerable=bool(expected), answered=bool(predicted),
                false_abstention=int(bool(expected) and not predicted),
                latency_ms=record['result']['latency_ms'], verification_ms=record['result'].get('verification_ms', 0),
                model_calls=record['result']['model_calls'], usage=totals, failures=failure_kind,
                http_attempts=len(attempts) if known_transport else None,
                failed_http_attempts=len(failed_attempts) if known_transport else None,
                retry_delay_seconds=sum(e.get('delay_seconds') or 0 for e in failed_attempts) if known_transport else None)


def mean(items):
    values = [i for i in items if i is not None]
    return sum(values)/len(values) if values else None


def aggregate(rows):
    result = {}
    for arm in ('A', 'B', 'C'):
        selected = [r for r in rows if r['arm'] == arm]
        latencies = sorted(r['latency_ms'] for r in selected)
        count = sum(r['claims'] for r in selected)
        accepted = sum(r['supported_claims'] for r in selected)
        result[arm] = dict(cases=len(selected), correct=sum(r['answer_correct'] for r in selected),
                           answer_accuracy=mean(r['answer_correct'] for r in selected),
                           evidence_accuracy=accepted/count if count else None,
                           unsupported_claim_rate=(count-accepted)/count if count else None,
                           claims=count, supported_claims=accepted,
                           retrieval_recall=mean(r['retrieval_recall'] for r in selected),
                           retrieval_cases=sum(r['retrieval_recall'] is not None for r in selected),
                           tool_selection_accuracy=mean(r['tool_selection_correct'] for r in selected),
                           abstention_accuracy=mean(r['abstention_correct'] for r in selected),
                           abstention_cases=sum(r['abstention_correct'] is not None for r in selected),
                           answer_coverage=mean(int(r['answered']) for r in selected if r['answerable']),
                           false_abstentions=sum(r['false_abstention'] for r in selected),
                           latency_median_ms=statistics.median(latencies) if latencies else None,
                           latency_p95_ms=latencies[max(0, math.ceil(len(latencies)*.95)-1)] if latencies else None,
                           total_model_calls=sum(r['model_calls'] for r in selected),
                           additional_model_calls=0 if arm == 'C' else sum(r['model_calls'] for r in selected),
                           transport={key: sum(r[key] for r in selected) if all(r[key] is not None for r in selected) else None
                                      for key in ('http_attempts', 'failed_http_attempts', 'retry_delay_seconds')},
                           failed_attempt_usage='unknown; returned usage excludes unsuccessful HTTP attempts',
                           usage={key: sum(r['usage'][key] for r in selected) if all(r['usage'][key] is not None for r in selected) else None
                                  for key in ('prompt_tokens', 'completion_tokens', 'total_tokens', 'prompt_cache_hit_tokens')},
                           by_category={cat: {'correct': sum(r['answer_correct'] for r in selected if r['category'] == cat),
                                              'cases': sum(r['category'] == cat for r in selected)}
                                        for cat in sorted({r['category'] for r in selected})})
    bs = {r['case_id']: r for r in rows if r['arm'] == 'B'}
    cs = {r['case_id']: r for r in rows if r['arm'] == 'C'}
    result['paired_B_C'] = dict(improved=[i for i in bs.keys() & cs.keys() if cs[i]['answer_correct'] > bs[i]['answer_correct']],
                               regressed=[i for i in bs.keys() & cs.keys() if cs[i]['answer_correct'] < bs[i]['answer_correct']],
                               note='C is deterministic verification of exactly the saved B output, not independent inference.')
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run', required=True)
    parser.add_argument('--labels', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    folder = Path(args.run)
    labels = {r['case_id']: r for r in map(json.loads, Path(args.labels).read_text().splitlines())}
    records = [json.loads(p.read_text()) for p in sorted(folder.glob('*.result.json'))]
    rows = [assess(r, labels[r['case_id']]) for r in records]
    expected_count = json.loads((folder/'manifest.json').read_text())['expected_results']
    report = {'complete': len(rows) == expected_count, 'expected_results': expected_count,
              'observed_results': len(rows), 'summary': aggregate(rows), 'per_case': rows,
              'scorer_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              'labels_sha256': hashlib.sha256(Path(args.labels).read_bytes()).hexdigest(),
              'run_manifest_sha256': hashlib.sha256((folder/'manifest.json').read_bytes()).hexdigest()}
    output = Path(args.output)
    with output.open('x') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(json.dumps({'complete': report['complete'], 'results': len(rows)}))


if __name__ == '__main__':
    main()
