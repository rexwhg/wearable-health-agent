import argparse
from datetime import datetime
from zoneinfo import ZoneInfo

from .agent import answer_from_result, run, verified_result
from .client import Client, ProviderError
from .data import Store
from .query import parse_query
from .render import render
from .schema import Answer, QuerySpec, canonical


def main():
    parser = argparse.ArgumentParser(description='合成日级健康数据问答；不接入真实健康记录。')
    parser.add_argument('--dataset', required=True)
    parser.add_argument('--user', required=True)
    parser.add_argument('--question', required=True)
    parser.add_argument('--reference-date')
    parser.add_argument('--timezone', default='Asia/Shanghai')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--offline', action='store_true', help='仅本地工具链演示，不构成模型结果')
    args = parser.parse_args()
    reference_date = args.reference_date or datetime.now(ZoneInfo(args.timezone)).date().isoformat()
    spec = parse_query(args.question, args.user, reference_date)
    if isinstance(spec, Answer):
        answer = spec
    else:
        store = Store.load(args.dataset, args.timezone)
        if args.offline:
            from .tools import execute
            from .verification import verify
            claims, trace = [], []
            for metric in spec.metrics[:1] if spec.operation == 'correlation' else spec.metrics:
                for start, end in spec.windows:
                    arguments = dict(metric=metric, operation=spec.operation, start=start, end=end)
                    if spec.source:
                        arguments['source'] = spec.source
                    if spec.output_unit:
                        arguments['unit'] = spec.output_unit
                    if spec.operation == 'correlation':
                        arguments['other_metric'] = spec.metrics[1]
                    result = execute(store, args.user, arguments)
                    claims.extend(result.get('claims', []))
                    trace.append({'event': 'tool_result', 'arguments': arguments, 'result': result})
            answer = verify(Answer.parse({'status': 'answered', 'claims': claims}), store, spec, trace)
        else:
            store.require_registered_synthetic()
            try:
                result = run(store, args.question, args.user, reference_date, Client())
                answer = answer_from_result(verified_result(result, store))
            except ProviderError as exc:
                answer = Answer('tool_failure', issues=[str(exc)])
    if args.json:
        print(canonical({**answer.public(), 'execution': 'offline_tools' if args.offline else 'api_or_local_policy'}))
    else:
        print('离线确定性工具演示（无模型调用）。' if args.offline else '合成数据问答演示。')
        print(render(answer, spec if isinstance(spec, QuerySpec) else None))


if __name__ == '__main__':
    main()
