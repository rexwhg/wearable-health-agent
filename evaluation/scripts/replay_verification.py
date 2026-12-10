"""Re-evaluate C on saved real B responses. Zero model/network requests."""
import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'src'))
from health_agent.agent import verified_result
from health_agent.data import Store
from health_agent.schema import canonical


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--dataset', default=str(ROOT/'evaluation/datasets/engineering-v2'))
    args = parser.parse_args()
    source, output, dataset = map(Path, (args.source, args.output, args.dataset))
    old_manifest = json.loads((source/'manifest.json').read_text())
    if sha(dataset/'manifest.json') != old_manifest['dataset_sha256']:
        raise ValueError('dataset_mismatch')
    manifest = json.loads((dataset/'manifest.json').read_text())
    for name, digest in manifest['sha256'].items():
        if sha(dataset/name) != digest:
            raise ValueError('dataset_file_mismatch')
    cases = {r['case_id']: r for r in map(json.loads, (dataset/'public.jsonl').read_text().splitlines())}
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    copied = {}
    for path in sorted(source.glob('*.result.json')):
        record = json.loads(path.read_text())
        if record['arm'] not in ('A', 'B'):
            continue
        (output/path.name).write_bytes(path.read_bytes())
        copied[path.name] = sha(path)
        if record['arm'] == 'B':
            case = cases[record['case_id']]
            checked = verified_result(record['result'], Store(case['data'], case['timezone']))
            checked['latency_note'] = 'Original B latency plus current measured verification time; no fresh model inference.'
            result = {'case_id': record['case_id'], 'arm': 'C', 'result': checked, 'source_B_sha256': sha(path)}
            (output/f'{record["case_id"]}.C.result.json').write_text(canonical(result)+'\n')
    metadata = dict(expected_results=old_manifest['expected_results'], split=old_manifest['split'],
                    dataset_sha256=old_manifest['dataset_sha256'], run_kind='offline_replay_of_saved_real_model_outputs',
                    new_model_calls=0, source_directory=str(source), source_manifest_sha256=sha(source/'manifest.json'),
                    copied_result_sha256=copied,
                    current_verification_source_sha256={str(p.relative_to(ROOT)):sha(p) for p in sorted((ROOT/'src/health_agent').glob('*.py'))})
    (output/'manifest.json').write_text(canonical(metadata)+'\n')
    print(canonical({'copied_real_results':len(copied),'new_model_calls':0}))


if __name__ == '__main__':
    main()
