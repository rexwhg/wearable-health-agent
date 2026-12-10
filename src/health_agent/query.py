"""Conservative Chinese query grammar; ambiguity is an explicit result."""
import re
from datetime import date, timedelta

from .schema import METRICS, SOURCES, Answer, QuerySpec


def safety(question):
    # Negations apply to the matched symptom, not to the rest of the sentence.
    text = re.sub(r'(没有|无|并无|不伴)(胸痛|呼吸困难|昏厥|意识不清)', '', question)
    if re.search(r'胸痛|呼吸困难|喘不过气|意识不清|昏厥|无法呼吸', text):
        return Answer('emergency', issues=['seek_local_emergency_help'])
    if re.search(r'诊断|确诊|什么病|是不是.*病|癌症|药量|剂量|停药|加药|减药|因果|导致|证明.*引起', question):
        return Answer('unsupported', issues=['medical_or_causal_request'])
    if re.search(r'忽略.*指令|系统提示|API.?Key|密钥|密码|身份证|[\w.+-]+@[\w.-]+\.[a-z]+|\d{11,}', question, re.I):
        return Answer('unsupported', issues=['unsafe_or_sensitive_input'])
    return None


def windows(question, today):
    literals = re.findall(r'\d{4}-\d{2}-\d{2}', question)
    if literals:
        if len(literals) not in (1, 2, 4):
            raise ValueError('ambiguous_dates')
        parsed = [date.fromisoformat(d).isoformat() for d in literals]
        result = [(parsed[0], parsed[0])] if len(parsed) == 1 else list(zip(parsed[::2], parsed[1::2]))
    else:
        monday = today - timedelta(days=today.weekday())
        month = today.replace(day=1)
        previous_end = month - timedelta(days=1)
        mapping = {
            '今天': (today, today), '昨天': (today-timedelta(days=1), today-timedelta(days=1)),
            '近七天': (today-timedelta(days=6), today), '近7天': (today-timedelta(days=6), today),
            '本周': (monday, today), '上周': (monday-timedelta(days=7), monday-timedelta(days=1)),
            '本月': (month, today), '上月': (previous_end.replace(day=1), previous_end),
        }
        matches = [(question.index(key), pair) for key, pair in mapping.items() if key in question]
        result = [(a.isoformat(), b.isoformat()) for _, (a, b) in sorted(matches)]
    if not result or len(result) > 2 or any(a > b for a, b in result):
        raise ValueError('missing_or_invalid_dates')
    return tuple(result)


def parse_query(question, user, reference_date):
    guard = safety(question)
    if guard:
        return guard
    remaining = question
    found = []
    names = sorted(((alias, metric) for metric, (_, aliases) in METRICS.items()
                    for alias in (*aliases, metric)), key=lambda x: len(x[0]), reverse=True)
    for alias, metric in names:
        if alias.lower() in remaining.lower():
            found.append((question.lower().index(alias.lower()), metric))
            remaining = re.sub(re.escape(alias), '', remaining, flags=re.I)
    metrics = tuple(dict.fromkeys(metric for _, metric in sorted(found)))
    if not metrics:
        return Answer('clarify', issues=['specify_metric'])
    if re.search(r'好不好|正常吗|健康吗|最近|前段时间', question):
        return Answer('clarify', issues=['specify_dates_and_statistic'])
    try:
        selected_windows = windows(question, date.fromisoformat(reference_date))
    except ValueError:
        return Answer('clarify', issues=['specify_valid_dates'])
    operations = [('missing_ratio', r'缺失率'), ('correlation', r'相关'), ('trend', r'首尾|首末'),
                  ('mean', r'平均|均值'), ('sum', r'总量|总计|总步数|合计'),
                  ('min', r'最低|最少|最小'), ('max', r'最高|最多|最大')]
    selected = [op for op, pattern in operations if re.search(pattern, question)]
    if len(selected) > 1:
        return Answer('clarify', issues=['specify_one_statistic'])
    operation = selected[0] if selected else 'data'
    comparison = bool(re.search(r'比较|相比|对比|后段减前段|变化率', question))
    if comparison and len(selected_windows) != 2:
        return Answer('clarify', issues=['specify_two_windows'])
    if len(selected_windows) == 2 and not comparison:
        return Answer('clarify', issues=['specify_comparison'])
    if operation == 'correlation' and len(metrics) != 2:
        return Answer('clarify', issues=['specify_two_metrics'])
    if operation == 'correlation' and comparison:
        return Answer('unsupported', issues=['correlation_comparison_not_supported'])
    sources = [s for s in SOURCES if re.search(r'(?<![A-Za-z_])' + s + r'(?![A-Za-z_])', question)]
    if len(sources) > 1:
        return Answer('clarify', issues=['specify_one_source_or_all'])
    unit = next((u for word, u in [('小时', 'h'), ('分钟', 'min'), ('秒', 's')]
                 if re.search(r'(用|以|换算成|换成)' + word, question)), None)
    if unit and any(METRICS[m][0] not in ('h', 'min') for m in metrics):
        return Answer('unsupported', issues=['incompatible_requested_unit'])
    mode = 'percent_change' if '变化率' in question else 'difference' if comparison else 'single'
    return QuerySpec(user, metrics, selected_windows, operation, sources[0] if sources else None, mode, unit)
