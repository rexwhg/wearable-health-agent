import copy
import json
import pytest
from evaluation.scripts.composite_v3 import fixtures, exercise
from health_agent.agent import run
from health_agent.data import Store
from health_agent.query import parse_query
from health_agent.schema import Answer
from health_agent.tools import ToolSession, execute
from health_agent.verification import verify


@pytest.mark.parametrize('case',fixtures(),ids=lambda c:c['case_id'])
def test_composite_exact_values_and_lineage(case):
    result=exercise(case);answer=result['after']['answer']
    assert answer['status']==case['status']
    assert [c['value'] for c in answer['claims']]==pytest.approx(case['expected'])
    # All source records contribute, including nulls and duplicate raw IDs.
    assert {i for c in answer['claims'] for i in c['evidence_ids']}=={r['record_id'] for r in case['data']['records']}
    assert len([e for e in result['before']['trace'] if e['event']=='tool_result']) in (2,4)
    if case['case_id']=='zero': assert '变化率未定义' in result['rendered']


def mixed():
    rows=[dict(record_id=f'{user}_record',user_id='audit_synth_'+user,source='watch',date='2026-03-01',
               metric='steps',value=value,unit='count') for user,value in [('owner',100),('other',999999)]]
    return Store({'synthetic':True,'records':rows})
ARGS=dict(metric='steps',operation='mean',start='2026-03-01',end='2026-03-01')


def test_bound_user_and_forged_argument():
    session=ToolSession(mixed(),'audit_synth_owner')
    assert session.call(ARGS)['claims'][0]['value']==100
    assert session.call({**ARGS,'user_id':'audit_synth_other'})=={'error':'invalid_arguments'}
    assert ToolSession(mixed(),'audit_synth_absent').call(ARGS)['claims']==[]


def test_foreign_citation_rejected_even_if_trace_forged():
    store=mixed();spec=parse_query('2026-03-01平均步数','audit_synth_owner','2026-03-01')
    foreign=execute(store,'audit_synth_other',ARGS)
    output=verify(Answer.parse(dict(status='answered',claims=foreign['claims'])),store,spec,
                  [dict(event='tool_result',arguments=ARGS,result=foreign)])
    assert not output.claims


@pytest.mark.parametrize('mode',['direct','agent'])
def test_no_free_text_or_other_user_in_provider_and_trace(mode):
    captured=[]
    def fake(messages,tools):
        captured.append(copy.deepcopy(messages))
        return {'choices':[{'message':{'content':'{"status":"missing_data","claims":[]}'}}]}
    result=run(mixed(),'备注CANARY_PRIVATE 2026-03-01平均步数','audit_synth_owner','2026-03-01',fake,mode=mode)
    dumped=json.dumps([captured,result['trace']])
    assert 'CANARY_PRIVATE' not in dumped and 'other_record' not in dumped and '999999' not in dumped


def test_sensitive_question_never_calls_provider():
    def forbidden(*a): raise AssertionError('provider called')
    result=run(mixed(),'2026-03-01平均步数，身份证123456789012','audit_synth_owner','2026-03-01',forbidden)
    assert result['route']=='local_policy' and not result['trace']


def test_self_declared_synthetic_not_network_authorized():
    with pytest.raises(ValueError,match='network_requires_reviewed_synthetic_payload'):
        mixed().require_registered_synthetic()
