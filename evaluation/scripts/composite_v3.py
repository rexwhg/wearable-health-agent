"""Five local synthetic composition fixtures; no API, no model-performance claim."""
import argparse
import copy
import json
from pathlib import Path
from health_agent.agent import run, verified_result, answer_from_result
from health_agent.data import Store
from health_agent.query import parse_query
from health_agent.render import render
from health_agent.schema import canonical


def fixtures():
    cases=[]
    def make(name, question, entries, expected, status, arithmetic):
        user='audit_synth_v3_'+name
        rows=[dict(record_id=f'{name}_{i}',user_id=user,source=s,date=d,metric=m,value=v,unit=u)
              for i,(s,d,m,v,u) in enumerate(entries)]
        cases.append(dict(case_id=name,user_id=user,question=question,reference_date='2026-03-07',
                          data={'synthetic':True,'records':rows},expected=expected,status=status,
                          independent_arithmetic=arithmetic))
    e=[]
    for metric,values,unit in [('sleep_duration',[6,8,8,10],'h'),('steps',[100,300,500,700],'count')]:
        e += [('watch',f'2026-03-0{i+1}',metric,v,unit) for i,v in enumerate(values)]
    make('windows','2026-03-01至2026-03-02与2026-03-03至2026-03-04比较平均睡眠和步数',e,
         [7,9,200,600],'answered','sleep (6+8)/2=7,(8+10)/2=9; steps (100+300)/2=200,(500+700)/2=600')
    make('units','2026-03-01至2026-03-02平均睡眠和活动时长',[
        ('watch','2026-02-28T16:00:00Z','sleep_duration',360,'min'),
        ('watch','2026-03-01','sleep_duration',6,'h'),('watch','2026-03-02','sleep_duration',8,'h'),
        ('watch','2026-03-01','activity_minutes',1800,'s'),('watch','2026-03-02','activity_minutes',1,'h')],
        [7,45],'answered','UTC16:00 -> Shanghai next day; duplicate 360min=6h counted once with both IDs; (6+8)/2=7h; (30+60)/2=45min')
    make('missing','近七天步数和睡眠的缺失率',[
        ('watch','2026-03-01','steps',0,'count'),('watch','2026-03-02','steps',None,'count'),
        ('watch','2026-03-03','steps',14,'count'),('watch','2026-03-01','sleep_duration',None,'h'),
        ('watch','2026-03-02','sleep_duration',7,'h')],[5/7,6/7],'answered',
        'zero is observed; steps 2 observed days/7 =>5/7 missing; sleep1/7 =>6/7 missing; null IDs remain in lineage')
    e=[]
    for source,vals in [('watch',[6,8,10,12]),('diary',[8,10,12,14])]:
        e += [(source,f'2026-03-0{i+1}','sleep_duration',v,'h') for i,v in enumerate(vals)]
    make('sources','2026-03-01至2026-03-02与2026-03-03至2026-03-04比较平均睡眠',e,
         [9,7,13,11],'conflict','each source independent: diary9/watch7 then diary13/watch11; no source averaging')
    make('zero','2026-01-01至2026-01-31与2026-02-01至2026-02-28活动时长总量变化率',[
        ('watch','2026-01-15','activity_minutes',0,'min'),('watch','2026-02-01','activity_minutes',1,'h'),
        ('watch','2026-02-28','activity_minutes',120,'min')],[0,180],'answered',
        'observed totals0 and60+120=180min; zero baseline -> percent change undefined; no missing-day interpolation')
    return cases


def plan(spec):
    return [dict(metric=m,operation=spec.operation,start=a,end=b,
                 **({'source':spec.source} if spec.source else {}),
                 **({'unit':spec.output_unit} if spec.output_unit else {}))
            for m in spec.metrics for a,b in spec.windows]


def exercise(case):
    store=Store(case['data']);spec=parse_query(case['question'],case['user_id'],case['reference_date'])
    requests=plan(spec); turn=0
    def respond(messages, tools):
        nonlocal turn
        if turn<len(requests):
            args=requests[turn];turn+=1
            message=dict(role='assistant',content=None,tool_calls=[dict(id=f'local_{turn}',type='function',
                         function=dict(name='statistics',arguments=canonical(args)))])
        else:
            claims=[c for msg in messages if msg['role']=='tool'
                    for c in json.loads(msg['content']).get('claims',[])]
            message=dict(role='assistant',content=canonical(dict(status='answered',claims=claims)))
        return dict(choices=[dict(message=message,finish_reason='local_fixture')],model='scripted_fixture',usage=None)
    before=run(store,case['question'],case['user_id'],case['reference_date'],respond)
    after=verified_result(before,store)
    return dict(execution='offline scripted provider + real tools/verifier',new_model_calls=0,
                expected=case['expected'],expected_status=case['status'],independent_arithmetic=case['independent_arithmetic'],
                query=spec.public(),before=before,after=after,rendered=render(answer_from_result(after),spec))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',required=True);args=parser.parse_args()
    out=Path(args.output);out.mkdir(parents=True,exist_ok=False)
    for case in fixtures():
        result=exercise(case)
        (out/(case['case_id']+'.fixture.json')).write_text(json.dumps(case,ensure_ascii=False,indent=2))
        (out/(case['case_id']+'.trace.json')).write_text(json.dumps(result,ensure_ascii=False,indent=2))
    print('5 offline traces; 0 network requests')
