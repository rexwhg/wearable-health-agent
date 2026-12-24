<picture>
  <source media="(max-width: 650px)" srcset="docs/visual/hero-small.png">
  <img src="docs/visual/hero.png" alt="HealthAgent · 可穿戴数据问答与独立复算" width="100%">
</picture>

**HealthAgent** 把自然语言问题转成统计工具调用，再从原始记录独立复算。遇到缺测或来源冲突时，答案会说明哪些数据能用、哪些结论需要撤回。

[离线运行](#离线运行) · [缺测案例](#少了一天数据怎么办) · [增强的代价](#日期增强有代价) · [源码](docs/guide.md)

## 工具成功，答案就对吗？

40 道冻结合成题中，直接作答正确 33 题，使用工具后正确 36 题。验证器复用同一批工具轨迹和答案，**不再调用模型，答案与状态均正确的有 40 题**。三组都含 8 道规则题。验证后，工具选择仍是 39/40。

<picture>
  <source media="(max-width: 650px)" srcset="docs/visual/verification-small.png">
  <img src="docs/visual/verification.png" alt="直接作答 33/40，工具组 36/40，复用工具输出验证后 40/40。三题修正状态，一题移除错误统计结论。" width="100%">
</picture>

一次回放中，同一来源同一天有 7.27 和 8.27 小时两条冲突记录。工具拒绝求均值，模型仍把两个原值分别写成均值。验证器移除了这两条结论，保留原始冲突。

## 少了一天数据怎么办？

<picture>
  <source media="(max-width: 650px)" srcset="docs/visual/case-small.png">
  <img src="docs/visual/case.png" alt="合成单测。三天分别为 100 步、缺测、300 步，观测覆盖 2/3 天，均值 200。篡改为 201 后验证器移除该结论。" width="100%">
</picture>

[运行对应测试](docs/guide.md) 可以分别篡改数值、单位、日期和证据 ID。即使数值正确，引用了工具没有取回的记录，验证也会失败。

## 两条路径核对同一个问题

<picture>
  <source media="(max-width: 650px)" srcset="docs/visual/architecture-small.png">
  <img src="docs/visual/architecture.png" alt="主路径解析用户与时间窗，工具分来源聚合。验证路径从原始记录重算，再比对候选答案、证据和覆盖率。" width="100%">
</picture>

[工具](src/health_agent/tools.py) 按用户和来源查询，[验证器](src/health_agent/verification.py) 重新检查口径和覆盖范围。工具调用最多四轮，保留失败轨迹。项目只演示合成数据统计，不用于诊疗。

## 日期增强有代价

两个种子下，增强组在 1,248 道留出题上分别多答对 27 和 47 题。只看历史日期正确的相对日期题，却分别少答对 **90 和 72 题**。固定句式因此优先走规则，回归时分开检查纠错与保留正确日期。

<picture>
  <source media="(max-width: 650px)" srcset="docs/visual/dates-small.png">
  <img src="docs/visual/dates.png" alt="增强减普通 LoRA。种子 42 和 43 下，错误历史组净增 101、99，正确历史组净减 90、72，各 192 题。" width="100%">
</picture>

[查看四组 LoRA 对照及另一套六类错误恢复实验](docs/evaluation.md)。以上为历史合成评测。公开仓提供运行时、样例、评测和回放代码，不含训练权重与历史推理日志。

## 离线运行

在仓库根目录用 POSIX shell 运行。Python 3.10+，只需标准库，无需 API Key 或 GPU。

```bash
sh docs/demo.sh
```

示例询问 2026 年 2 月 27 日至 3 月 2 日的平均步数。预期 **6,383.5 步**，观测 4/4 天，返回四个证据 ID。封面刻度盘的四段长度对应这四天的合成步数。

[完整回归与配置](docs/guide.md) · [合成样例](evaluation/datasets/engineering-v2/demo.json) · [评测协议](docs/evaluation.md)

[![CI](https://github.com/rexwhg/wearable-health-agent/actions/workflows/ci.yml/badge.svg?branch=main&event=push)](https://github.com/rexwhg/wearable-health-agent/actions/workflows/ci.yml)
