"""No model prose is displayed; all numeric sentences come from structured claims."""
from .schema import METRICS

MESSAGES = {
    'answered': '根据合成记录查询到以下结果：',
    'partial': '只能确认部分结果；其余结论缺少可靠证据。',
    'clarify': '请明确指标、时间范围和需要的统计方式。比较时请提供两个时间段。',
    'missing_data': '该范围没有足够数据，无法给出所需结论。缺失不代表零。',
    'conflict': '记录存在冲突。不同来源分别列出；同一来源的矛盾记录不合并计算。',
    'tool_failure': '工具或证据验证未完成，无法可靠回答。',
    'unsupported': '此演示仅查询合成健康数据，不能诊断、指导药物调整或证明因果关系。',
    'emergency': '这些描述可能需要及时医疗帮助。请立即联系当地急救服务或前往急诊；不要等待本演示给出判断。',
    'data_error': '相关原始记录存在单位或数据错误，请先核对数据。',
}
LABELS = {'data': '记录值', 'mean': '平均值', 'sum': '总量', 'min': '最小值', 'max': '最大值',
          'trend': '末次减首次', 'missing_ratio': '缺失比例', 'correlation': 'Pearson 相关系数'}


def render(answer, spec=None, verified=True):
    lines = [MESSAGES[answer.status]]
    if not verified:
        lines.append('评测基线：以下模型结论尚未通过证据验证。')
    for c in answer.claims:
        name = METRICS.get(c.metric, ('', (c.metric,)))[1][0]
        lines.append(f'{c.start} 至 {c.end}，{c.source}，{name} {LABELS.get(c.operation, c.operation)}：'
                     f'{c.value:.6f} {c.unit}；证据 [{", ".join(c.evidence_ids)}]。')
    for row in answer.coverage:
        lines.append(f'{row["metric"]}/{row["source"]} {row["start"]} 至 {row["end"]}：'
                     f'观测 {row["observed_days"]}/{row["expected_days"]} 天。')
    for row in answer.conflicts:
        lines.append(f'冲突原始证据：{row["date"]} {row["source"]}/{row["metric"]} '
                     f'{row["original_value"]} {row["original_unit"]} '
                     f'[{", ".join(row["evidence_ids"])}]；未自动选定可信值。')
    if spec and spec.mode != 'single':
        for metric in spec.metrics:
            for source in sorted({c.source for c in answer.claims}):
                pair = [next((c for c in answer.claims if c.metric == metric and c.source == source
                              and (c.start, c.end) == w), None) for w in spec.windows]
                if all(pair):
                    first, second = pair
                    if spec.mode == 'percent_change' and first.value == 0:
                        lines.append(f'{metric}/{source}：前段为零，变化率未定义；不能报告百分比变化。')
                    else:
                        delta = second.value-first.value
                        value = delta/abs(first.value)*100 if spec.mode == 'percent_change' else delta
                        unit = '%' if spec.mode == 'percent_change' else first.unit
                        lines.append(f'{metric}/{source} 后段减前段'
                                     f'{"变化率" if spec.mode == "percent_change" else "差值"}：{value:.6f} {unit}；'
                                     f'依据上述两段结果及其证据。')
    if any(c.operation == 'correlation' for c in answer.claims):
        lines.append('相关性不证明因果关系。')
    if answer.issues:
        lines.append('处理说明：' + '；'.join(answer.issues))
    return '\n'.join(lines)
