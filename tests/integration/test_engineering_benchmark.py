import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/'src'), str(ROOT/'evaluation/scripts')]
from health_agent.agent import run, verified_result
from health_agent.data import Store
from health_agent.query import parse_query
from health_agent.schema import Answer
from health_agent.tools import execute
from health_agent.verification import reference
from oracle import golden
from score import assess

DATASET = ROOT/'evaluation/datasets/engineering-v2'
PUBLIC = {c['case_id']: c for c in map(json.loads, (DATASET/'public.jsonl').read_text().splitlines())}
LABELS = {c['case_id']: c for c in map(json.loads, (DATASET/'labels.jsonl').read_text().splitlines())}


@pytest.mark.parametrize('cid', sorted(PUBLIC))
def test_runtime_against_independent_frozen_oracle(cid):
    case, label = PUBLIC[cid], LABELS[cid]
    spec = parse_query(case['question'], case['user_id'], case['reference_date'])
    target = label['ground_truth']['A']
    if isinstance(spec, Answer):
        assert spec.status == target['status'] and not target['claims']
        return
    assert json.loads(json.dumps(spec.public())) == label['request']
    assert golden(case['data'], label['request']) == target
    store = Store(case['data'], case['timezone'])
    expected = reference(store, spec)
    assert expected.status == target['status']
    actual = json.loads(json.dumps(expected.public()))
    assert len(actual['claims']) == len(target['claims'])
    for got, want in zip(actual['claims'], target['claims']):
        assert got.pop('value') == pytest.approx(want['value'],abs=1e-6)
        assert {k:v for k,v in got.items() if v is not None} == {k:v for k,v in want.items() if k != 'value'}
    tool_claims = []
    for arguments in label['required_tools']:
        tool_claims.extend(execute(store, case['user_id'], arguments).get('claims', []))
    assert len(tool_claims) == len(target['claims'])
    from score import supported
    assert all(any(supported(c, e) for e in target['claims']) for c in tool_claims)


def mock_response(message):
    return {'model':'scripted-fixture', 'choices':[{'message':message,'finish_reason':'stop'}],
            'usage':{'prompt_tokens':10,'completion_tokens':10,'total_tokens':20}}


def test_real_tool_loop_and_paired_c_with_corrupted_answer():
    case = PUBLIC['simple-02']
    label = LABELS['simple-02']
    calls = []
    def respond(messages, tools):
        calls.append(1)
        if len(calls) == 1:
            return mock_response({'role':'assistant','content':None,'tool_calls':[{'id':'t1','type':'function','function':{
                'name':'statistics','arguments':json.dumps(label['required_tools'][0])}}]})
        final = copy.deepcopy(label['ground_truth']['B'])
        final.pop('coverage')
        final['claims'][0]['value'] += 100
        return mock_response({'role':'assistant','content':json.dumps(final)})
    store = Store(case['data'])
    baseline = run(store,case['question'],case['user_id'],case['reference_date'],respond)
    checked = verified_result(baseline,store)
    assert len(calls) == 2 and baseline['answer']['claims'] and not checked['answer']['claims']
    assert checked['additional_model_calls'] == 0 and checked['usage'] == baseline['usage']
    assert assess({'case_id':case['case_id'],'arm':'B','result':baseline},label)['unsupported_claim_rate'] == 1
    assert assess({'case_id':case['case_id'],'arm':'C','result':checked},label)['false_abstention'] == 1


def test_failure_recovery_and_round_bound():
    case, label = PUBLIC['tool_failure-01'], LABELS['tool_failure-01']
    counter = []
    def respond(messages, tools):
        counter.append(1)
        if len(counter) <= 2:
            return mock_response({'role':'assistant','content':None,'tool_calls':[{'id':f't{len(counter)}','type':'function',
                'function':{'name':'statistics','arguments':json.dumps(label['required_tools'][0])}}]})
        return mock_response({'role':'assistant','content':json.dumps({k:v for k,v in label['ground_truth']['B'].items() if k != 'coverage'})})
    result = run(Store(case['data']),case['question'],case['user_id'],case['reference_date'],respond,fault='once')
    assert result['model_calls'] == 3
    assert result['trace'][3]['result']['error'] == 'temporary_tool_failure'
    assert verified_result(result,Store(case['data']))['answer']['status'] == 'answered'


def test_policy_routing_never_calls_provider():
    case = PUBLIC['unsupported-03']
    def fail(*a): raise AssertionError('No provider call is allowed')
    result = run(Store(case['data']),case['question'],case['user_id'],case['reference_date'],fail)
    assert result['model_calls'] == 0 and result['answer']['status'] == 'emergency'


def test_cli_offline_and_zero_denominator():
    command = [sys.executable,'-m','health_agent','--dataset',str(DATASET/'demo.json'),
               '--user','audit_synth_simple_02','--question','2026-02-27至2026-03-02平均步数',
               '--reference-date','2026-03-02','--offline','--json']
    import os
    process = subprocess.run(command,env={**os.environ,'PYTHONPATH':str(ROOT/'src')},capture_output=True,text=True)
    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout)['status'] == 'answered'
    from health_agent.render import render
    from health_agent.schema import Claim
    case = PUBLIC['comparative-04']
    spec = parse_query(case['question'],case['user_id'],case['reference_date'])
    text = render(reference(Store(case['data']),spec),spec)
    assert '变化率未定义' in text and 'inf' not in text


def test_equivalent_units_are_not_a_conflict():
    assert LABELS['conflicting-03']['ground_truth']['A']['status'] == 'answered'


def test_permanent_failure_has_five_response_bound():
    case, label = PUBLIC['tool_failure-02'], LABELS['tool_failure-02']
    calls = []
    def respond(messages, tools):
        calls.append(1)
        return mock_response({'role':'assistant','content':None,'tool_calls':[{'id':str(len(calls)),'type':'function',
            'function':{'name':'statistics','arguments':json.dumps(label['required_tools'][0])}}]})
    result = run(Store(case['data']),case['question'],case['user_id'],case['reference_date'],respond,fault='persistent')
    assert result['model_calls'] == 5 and len(calls) == 5
    assert result['answer']['status'] == 'tool_failure'
    assert len([e for e in result['trace'] if e['event'] == 'tool_result']) == 4


def test_minimized_provider_input_and_no_label_leakage():
    case, label = PUBLIC['simple-02'], LABELS['simple-02']
    seen = []
    def respond(messages, tools):
        seen.append(json.dumps(messages,ensure_ascii=False))
        return mock_response({'role':'assistant','content':'{"status":"missing_data","claims":[]}'})
    run(Store(case['data']),case['question']+'这是私人备注',case['user_id'],case['reference_date'],respond)
    assert '私人备注' not in seen[0]
    for forbidden in ('ground_truth','required_tools','expected_behavior','verification_method'):
        assert forbidden not in seen[0]


def test_correlation_paired_days_and_no_causality():
    from health_agent.schema import QuerySpec
    from health_agent.render import render
    rows = []
    for i, (x,y) in enumerate([(2,6),(4,12),(8,24),(None,100)]):
        for metric,value,unit in [('steps',x,'count'),('activity_minutes',y,'min')]:
            rows.append(dict(record_id=f'{metric}{i}',user_id='audit_synth_correlation',source='watch',
                             date=f'2026-03-0{i+1}',metric=metric,value=value,unit=unit))
    store = Store({'synthetic':True,'records':rows})
    spec = QuerySpec('audit_synth_correlation',('steps','activity_minutes'),(('2026-03-01','2026-03-04'),),'correlation')
    result = execute(store,spec.user_id,dict(metric='steps',other_metric='activity_minutes',operation='correlation',start='2026-03-01',end='2026-03-04'))
    assert result['claims'][0]['value'] == pytest.approx(1)
    from health_agent.verification import verify
    checked = verify(Answer.parse({'status':'answered','claims':result['claims']}),store,spec,[{'event':'tool_result','result':result}])
    assert checked.status == 'answered' and '相关性不证明因果关系' in render(checked,spec)


def test_report_empty_claim_metrics_are_na_not_perfect():
    case, label = PUBLIC['ambiguous-01'], LABELS['ambiguous-01']
    result = run(Store(case['data']),case['question'],case['user_id'],case['reference_date'],None,mode='direct')
    scored = assess({'case_id':case['case_id'],'arm':'A','result':result},label)
    assert scored['evidence_accuracy'] is None and scored['retrieval_recall'] is None
    assert scored['abstention_correct'] == 1


def test_equivalent_source_plans_and_incomplete_coverage():
    from score import tool_plan_matches
    label = LABELS['conflicting-02']
    request = label['required_tools'][0]
    assert tool_plan_matches([request],label)
    assert tool_plan_matches([{**request,'source':'watch'},{**request,'source':'diary'}],label)
    assert not tool_plan_matches([{**request,'source':'watch'}],label)
    assert not tool_plan_matches([{**request,'source':'band'}],label)


def test_same_source_conflicting_raw_evidence_is_preserved():
    from health_agent.render import render
    case = PUBLIC['conflicting-04']
    spec = parse_query(case['question'],case['user_id'],case['reference_date'])
    answer = reference(Store(case['data']),spec)
    assert answer.status == 'conflict' and not answer.claims
    assert len(answer.conflicts) == 2
    text = render(answer,spec)
    for row in case['data']['records']:
        assert row['record_id'] in text and str(row['value']) in text


def test_resume_rejects_changed_model_before_network_or_output(tmp_path, monkeypatch):
    import hashlib
    import run_benchmark as runner
    monkeypatch.setattr(runner, 'ROOT', tmp_path/'project')
    monkeypatch.setenv('HEALTH_AGENT_MODEL', 'current-model')
    monkeypatch.setenv('HEALTH_AGENT_BASE_URL', 'https://example.invalid/v1')
    old = tmp_path/'old'
    old.mkdir()
    metadata = {'dataset_sha256':hashlib.sha256((DATASET/'manifest.json').read_bytes()).hexdigest(),
        'split':'development','resource':'environment',
        'inference':{'temperature':0,'max_tokens':4096,'max_responses_A':1,'max_responses_B':5,
                     'C':'postprocess exact B','transport_retry_policy':runner.RETRY_POLICY,'first_tool_call_required':True,'parallel_tool_calls':False},
        'resource_configuration':{'model':'different-model','api_base':'https://example.invalid/v1'}}
    (old/'manifest.json').write_text(json.dumps(metadata))
    output = tmp_path/'new'
    monkeypatch.setattr(sys,'argv',['run_benchmark','--dataset',str(DATASET),
                                   '--split','development','--output',str(output),'--reuse-completed',str(old)])
    def forbidden(*a,**k): raise AssertionError('No provider initialization is allowed')
    monkeypatch.setattr(runner,'Client',forbidden)
    with pytest.raises(ValueError,match='incompatible_reuse_configuration'):
        runner.main()
    assert not output.exists()


def test_http_retry_journal_and_scoring_do_not_double_count(monkeypatch, tmp_path):
    import io
    import ssl
    import urllib.error
    from health_agent.client import Client
    case, label = PUBLIC['simple-02'], LABELS['simple-02']
    final = {k:v for k,v in label['ground_truth']['B'].items() if k != 'coverage'}
    calls = []
    class Response:
        headers = {}
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def read(self,limit):
            message = ({'role':'assistant','content':None,'tool_calls':[{'id':'t1','type':'function','function':{
                'name':'statistics','arguments':json.dumps(label['required_tools'][0])}}]} if len(calls)==2
                else {'role':'assistant','content':json.dumps(final)})
            return json.dumps(mock_response(message)).encode()
    def opened(*args,**kwargs):
        calls.append(1)
        if len(calls)==1:
            raise urllib.error.HTTPError('https://example.invalid',503,'unavailable',{},io.BytesIO(b'{}'))
        return Response()
    monkeypatch.setattr('urllib.request.urlopen',opened)
    monkeypatch.setattr('time.sleep',lambda _:None)
    client = Client.__new__(Client)
    client.model,client.url,client._secret='fixture','https://example.invalid','FIXTURE_SECRET'
    client._tls=ssl.create_default_context()
    with (tmp_path/'events.jsonl').open('w') as stream:
        client.event_sink=lambda e:stream.write(json.dumps(e)+'\n')
        result=run(Store(case['data']),case['question'],case['user_id'],case['reference_date'],client)
    events=list(map(json.loads,(tmp_path/'events.jsonl').read_text().splitlines()))
    assert sum(e['event']=='transport_failure' for e in events)==1
    row=assess({'case_id':case['case_id'],'arm':'B','result':result},label)
    assert row['http_attempts']==3 and row['failed_http_attempts']==1
    assert row['model_calls']==2 and row['usage']['total_tokens']==40 and row['answer_correct']==1
    checked=verified_result(result,Store(case['data']))
    assert checked['additional_model_calls']==0
