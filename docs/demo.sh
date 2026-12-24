#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
PYTHONPATH=src python3 -B -m health_agent \
  --dataset evaluation/datasets/engineering-v2/demo.json \
  --user audit_synth_simple_02 \
  --question '2026-02-27至2026-03-02的平均步数是多少？' \
  --reference-date 2026-03-02 \
  --offline
