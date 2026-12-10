"""Resumable real inference. Completed/ambiguous requests are never silently rerun."""
import argparse
import hashlib
import json
import os
import platform
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'src'))
from health_agent import VERSION
from health_agent.agent import run, verified_result
from health_agent.client import Client, ProviderError, RETRY_POLICY, provider_configuration
from health_agent.data import Store
from health_agent.schema import canonical


def save_new(path, value):
    with path.open('x') as stream:
        os.chmod(path, 0o600)
        stream.write(canonical(value)+'\n')
        stream.flush()
        os.fsync(stream.fileno())


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--dataset', default=str(ROOT/'evaluation/datasets/engineering-v2'))
    parser.add_argument('--split', choices=['development', 'test'], required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--reuse-completed', help='Explicitly carry completed records from a compatible interrupted run; failed attempts remain in the old directory')
    args = parser.parse_args()
    dataset, output = Path(args.dataset), Path(args.output)
    data_manifest = json.loads((dataset/'manifest.json').read_text())
    for name, digest in data_manifest['sha256'].items():
        if file_hash(dataset/name) != digest:
            raise ValueError('dataset_manifest_mismatch')
    public = {x['case_id']: x for x in map(json.loads, (dataset/'public.jsonl').read_text().splitlines())}
    labels = [x for x in map(json.loads, (dataset/'labels.jsonl').read_text().splitlines()) if x['split'] == args.split]
    base_url, model = provider_configuration()
    manifest = dict(version=VERSION, dataset_sha256=file_hash(dataset/'manifest.json'), split=args.split,
                    resource='environment', expected_results=len(labels)*3, python=platform.python_version(),
                    resource_configuration={'model':model, 'api_base':base_url},
                    inference={'temperature': 0, 'max_tokens': 4096, 'max_responses_A': 1, 'max_responses_B': 5,
                               'C': 'postprocess exact B', 'transport_retry_policy': RETRY_POLICY,
                               'first_tool_call_required': True, 'parallel_tool_calls': False},
                    source_sha256={str(p.relative_to(ROOT)): file_hash(p) for p in sorted(list((ROOT/'src/health_agent').glob('*.py'))+list((ROOT/'evaluation/scripts').glob('*.py')))})
    reuse = None
    if args.reuse_completed:
        reuse = Path(args.reuse_completed).resolve()
        old = json.loads((reuse/'manifest.json').read_text())
        for key in ('dataset_sha256', 'split', 'resource', 'inference', 'resource_configuration'):
            if old.get(key) != manifest[key]:
                raise ValueError('incompatible_reuse_configuration')
        for path, digest in manifest['source_sha256'].items():
            if path.startswith('src/health_agent/') and old['source_sha256'].get(path) != digest:
                raise ValueError('incompatible_reuse_runtime')
        manifest['reuse'] = {'directory': str(reuse), 'manifest_sha256': file_hash(reuse/'manifest.json'),
                             'files': {p.name: file_hash(p) for p in sorted(reuse.glob('*.result.json'))}}
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    if (output/'manifest.json').exists():
        if json.loads((output/'manifest.json').read_text()) != manifest:
            raise ValueError('frozen_run_manifest_mismatch')
    else:
        save_new(output/'manifest.json', manifest)
    if reuse:
        for name, digest in manifest['reuse']['files'].items():
            target = output/name
            if target.exists():
                if file_hash(target) != digest:
                    raise ValueError('reused_result_changed')
            else:
                save_new(target, json.loads((reuse/name).read_text()))
    if (output/'completed.json').exists():
        print('Run already complete; no requests sent.')
        return
    client = None

    def respond(messages, tools=None):
        nonlocal client
        if client is None:
            client = Client(event_sink=lambda event: sink(event))
            if client.model != model or client.url != base_url+'/chat/completions':
                raise ProviderError('resource_changed_after_run_freeze')
        return client(messages, tools)

    for label in labels:
        cid = label['case_id']
        case = public[cid]
        store = Store(case['data'], case['timezone'])
        store.require_registered_synthetic()
        for arm, mode in [('A', 'direct'), ('B', 'agent')]:
            target = output/f'{cid}.{arm}.result.json'
            if target.exists():
                continue
            journal = output/f'{cid}.{arm}.events.jsonl'
            if journal.exists():
                raise RuntimeError(f'{cid}/{arm}: incomplete attempt retained; inspect before any explicit rerun')
            with journal.open('x') as stream:
                os.chmod(journal, 0o600)
                def sink(event):
                    stream.write(canonical(event)+'\n')
                    stream.flush()
                    os.fsync(stream.fileno())
                sink({'event': 'attempt_start', 'case_id': cid, 'arm': arm, 'time': time.time()})
                try:
                    result = run(store, case['question'], case['user_id'], case['reference_date'], respond,
                                 mode=mode, fault=label['fault'] if arm == 'B' else None, sink=sink)
                except (ProviderError, ValueError, KeyError, TypeError) as exc:
                    # ProviderError messages are explicitly redacted by the client.
                    message = str(exc) if isinstance(exc, ProviderError) else type(exc).__name__
                    sink({'event': 'attempt_failed', 'reason': message})
                    save_new(output/f'{cid}.{arm}.failure.json', {'reason': message, 'retry': False})
                    raise SystemExit(f'{cid}/{arm}: {message}') from None
                sink({'event': 'attempt_finished', 'model_calls': result['model_calls']})
            save_new(target, {'case_id': cid, 'arm': arm, 'result': result})
            print(canonical({'case_id': cid, 'arm': arm, 'model_calls': result['model_calls'],
                             'status': result['answer']['status']}), flush=True)
        c_target = output/f'{cid}.C.result.json'
        if not c_target.exists():
            baseline = json.loads((output/f'{cid}.B.result.json').read_text())['result']
            result = verified_result(baseline, store)
            save_new(c_target, {'case_id': cid, 'arm': 'C', 'result': result,
                                'source_B_sha256': file_hash(output/f'{cid}.B.result.json')})
    save_new(output/'completed.json', {'cases': len(labels), 'results': len(labels)*3, 'actual_cost_cny': None,
                                       'actual_cost_reason': 'No platform billing was queried; not an estimate.'})


if __name__ == '__main__':
    main()
