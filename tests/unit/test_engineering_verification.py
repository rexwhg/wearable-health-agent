import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'src'))
from health_agent.data import Store
from health_agent.query import parse_query
from health_agent.schema import Answer
from health_agent.tools import execute
from health_agent.verification import reference, verify


@pytest.fixture
def sample():
    rows = [dict(record_id=f'r{i}', user_id='audit_synth_test', source='watch', date=f'2026-03-0{i+1}',
                 metric='steps', value=value, unit='count') for i, value in enumerate([100, None, 300])]
    store = Store({'synthetic': True, 'records': rows})
    spec = parse_query('2026-03-01至2026-03-03的平均步数', 'audit_synth_test', '2026-03-03')
    result = execute(store, spec.user_id, dict(metric='steps', operation='mean', start='2026-03-01', end='2026-03-03'))
    return store, spec, result, [{'event': 'tool_result', 'result': result}]


@pytest.mark.parametrize('field,value,reason', [
    ('value', 201, 'value_mismatch'), ('unit', 'bpm', 'unit_mismatch'),
    ('start', '2026-03-02', 'scope_mismatch'), ('end', '2026-03-04', 'scope_mismatch'),
    ('metric', 'heart_rate', 'scope_mismatch'), ('source', 'diary', 'scope_mismatch'),
    ('evidence_ids', ['r0','r2'], 'evidence_mismatch'), ('evidence_ids', ['fake'], 'evidence_mismatch'),
    ('operation', 'max', 'scope_mismatch')])
def test_each_forged_claim_is_blocked(sample, field, value, reason):
    store, spec, result, trace = sample
    claims = copy.deepcopy(result['claims'])
    claims[0][field] = value
    output = verify(Answer.parse({'status': 'answered', 'claims': claims}), store, spec, trace)
    assert not output.claims
    assert any(reason in issue for issue in output.issues)


def test_correct_claim_and_independent_recomputation(sample, monkeypatch):
    store, spec, result, trace = sample
    monkeypatch.setattr('health_agent.tools.number', lambda *a: 999)
    answer = Answer.parse({'status': 'answered', 'claims': result['claims']})
    output = verify(answer, store, spec, trace)
    assert output.status == 'answered' and output.claims[0].value == 200
    assert output.coverage[0]['observed_days'] == 2


def test_answer_cannot_cite_unretrieved_private_records(sample):
    store, spec, result, _ = sample
    output = verify(Answer.parse({'status':'answered','claims':result['claims']}), store, spec, [])
    assert not output.claims and 'claim_0:evidence_not_retrieved' in output.issues


def test_duplicate_claims_and_false_abstention(sample):
    store, spec, result, trace = sample
    answer = Answer.parse({'status': 'answered', 'claims': result['claims']*2})
    assert len(verify(answer, store, spec, trace).claims) == 1
    output = verify(Answer('missing_data'), store, spec, trace)
    assert output.status == 'tool_failure' and not output.claims


def test_cross_user_scope_is_not_trusted(sample):
    store, spec, result, trace = sample
    from dataclasses import replace
    output = verify(Answer.parse({'status':'answered','claims':result['claims']}), store,
                    replace(spec,user_id='audit_synth_other'), trace)
    assert not output.claims


@pytest.mark.parametrize('op', ['sum','min','max','trend','missing_ratio'])
def test_other_statistics_and_missing_days(sample, op):
    store, spec, _, _ = sample
    from dataclasses import replace
    spec = replace(spec, operation=op)
    result = execute(store, spec.user_id, dict(metric='steps', operation=op, start='2026-03-01', end='2026-03-03'))
    answer = Answer.parse({'status': result['status'], 'claims': result['claims']})
    output = verify(answer, store, spec, [{'event':'tool_result','result':result}])
    assert output.status == 'answered' and not output.issues
