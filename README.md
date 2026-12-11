# Wearable Health Agent

[![CI](https://github.com/rexwhg/wearable-health-agent/actions/workflows/ci.yml/badge.svg?branch=main&event=push)](https://github.com/rexwhg/wearable-health-agent/actions/workflows/ci.yml)

A tool-using time-series QA agent for multi-source daily wearable health records, featuring user-scoped data normalization, bounded retry/fault tolerance, and zero-LLM-call deterministic answer verification.

## Architecture

```mermaid
flowchart LR
    A["Multi-Source Daily Records (watch / band / diary)"] --> B["Normalization (UTC / Units / User Isolation / Conflict Retention)"]
    B --> C["Query Spec & Tool-Calling Loop"]
    C --> D["Deterministic Statistics Tools"]
    D --> E["Independent Answer Verifier (Raw-Record Recomputation & SHA Binding)"]
    E --> F["Verified Answer + Evidence IDs + Coverage"]
```

## Core Engineering Highlights

- **Multi-Source Data Governance (`src/health_agent/data.py`, `src/health_agent/tools.py`)**: Standardizes 7 daily health metric categories across UTC timezone and unit conventions, enforces per-user isolation, and explicitly preserves same-day multi-source conflicts instead of silently averaging incompatible readings.
- **Zero-Call Deterministic Verification (`src/health_agent/verification.py`)**: Independently recomputes reported statistics directly from raw records, validates numeric accuracy, units, date windows, and evidence IDs, and filters unsupported claims with zero additional LLM calls.
- **Fault-Tolerant Execution & Synthetic Benchmark (`src/health_agent/agent.py`, `src/health_agent/client.py`, `evaluation/scripts/`)**: Includes local rule fast-paths, bounded retry policies, deterministic synthetic dataset generation (`build_dataset.py`), and offline verification replay (`replay_verification.py`).

## Quickstart & Offline Verification

Requires Python 3.10+. Run the deterministic offline CLI demo directly with standard library only:

```bash
PYTHONPATH=src python3 -B -m health_agent \
  --dataset evaluation/datasets/engineering-v2/demo.json \
  --user audit_synth_simple_02 \
  --question '2026-02-27至2026-03-02的平均步数是多少？' \
  --reference-date 2026-03-02 \
  --offline
```

Install test dependencies and run the full offline unit & integration suite (140 tests):

```bash
python3 -m pip install -r requirements-engineering.txt
PYTHONPATH=.:src python3 -B -m pytest -q tests/unit tests/integration
```

To run against an OpenAI-compatible HTTPS endpoint, copy `.env.example` and provide `HEALTH_AGENT_BASE_URL`, `HEALTH_AGENT_MODEL`, and `HEALTH_AGENT_API_KEY` via environment variables.

## Scope & Data Boundary

- **Included**: Core agent runtime, data normalization, deterministic answer verifier, synthetic benchmark generator/replayer, deterministically reproducible synthetic fixtures (`evaluation/datasets/engineering-v2/`), and 140 offline tests.
- **Excluded from Public Snapshot**: Restricted external/personal wearable datasets (e.g., [WearableQA](https://github.com/facebookresearch/WearableQA) is referenced only in documentation and not redistributed), private evaluation logs, and LoRA training checkpoints/GPU run artifacts.
