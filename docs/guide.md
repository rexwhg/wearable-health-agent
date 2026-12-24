# 本地运行与证据回放

[返回首页](../README.md) · [评测与微调](evaluation.md)

## 复算两组样例

首页 CLI 读取[合成记录](../evaluation/datasets/engineering-v2/demo.json)。四天手表步数按时间顺序是 6,674、2,025、7,853、8,982。合计 25,534，除以 4 得 6,383.5。封面从上方顺时针读取四段，长度按每日步数线性映射。橙色标出最低日。

第二组来自[验证器单测](../tests/unit/test_engineering_verification.py)，三天中间一天缺测。正常均值为 200，手工注入 201 会触发 `value_mismatch`。还会篡改来源、单位、证据、日期和操作。以下命令在项目根目录运行。

```bash
python3 -m pip install -r requirements-engineering.txt
PYTHONPATH=.:src python3 -B -m pytest -q tests/unit/test_engineering_verification.py -k 'each_forged_claim or correct_claim'
PYTHONPATH=.:src python3 -B -m pytest -q tests/unit tests/integration
```

对应基线分别通过 10、140 项。CLI 只需 Python 3.10+，测试依赖另行安装。

## 工程路径

- [数据层](../src/health_agent/data.py) 统一日级记录的时区、单位和用户范围，区分手表、手环、日记来源。保留冲突，缺测不补零。
- [问题解析](../src/health_agent/query.py) 绑定用户、指标和日期。[Agent 循环](../src/health_agent/agent.py) 最多四轮工具调用。临时工具故障要求原参重试一次，再失败则报告故障。
- [统计工具](../src/health_agent/tools.py) 返回原始证据 ID 和覆盖信息。[验证器](../src/health_agent/verification.py) 从原记录独立复算，核对数据摘要、已检索证据、时间窗、数值与状态。均值分母用观测天数，缺测率分母用日历天数。
- [生成合成集](../evaluation/scripts/build_dataset.py)、[运行基准](../evaluation/scripts/run_benchmark.py)、[重放验证](../evaluation/scripts/replay_verification.py)、[评分](../evaluation/scripts/score.py) 分开执行。回放需要已有轨迹，仓库不分发原始模型日志。

需要模型时参考 [.env.example](../.env.example)，通过环境变量设置 `HEALTH_AGENT_BASE_URL`、`HEALTH_AGENT_MODEL` 和 `HEALTH_AGENT_API_KEY`。在线推理可能产生费用。请勿提交密钥或个人数据。

[WearableQA](https://github.com/facebookresearch/WearableQA) 仅作外部数据集引用。此仓不分发受限数据、个人记录或训练权重，图中指标均来自合成任务。

## 首页示例的完整命令

[离线脚本](demo.sh) 在仓库根目录执行以下命令。

```bash
PYTHONPATH=src python3 -B -m health_agent \
  --dataset evaluation/datasets/engineering-v2/demo.json \
  --user audit_synth_simple_02 \
  --question '2026-02-27至2026-03-02的平均步数是多少？' \
  --reference-date 2026-03-02 \
  --offline
```
