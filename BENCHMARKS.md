# f8n Benchmarks — Agentic Orchestration, Behavioral Replay & Verification

This document measures the **v1.0.0** agentic orchestration, safety-envelope, graph validation, and behavioral backtest replay subsystems.

> For lower-level engine dispatch, live `ccxt`/RSS network latency, and SQLite concurrent-session bottlenecks, see [`f8n-Backend/benchmarks/BENCHMARKS.md`](f8n-Backend/benchmarks/BENCHMARKS.md).

---

## 1. Multi-Agent Orchestration & Safety Guard Overhead

Compares a standard 5-node deterministic rule graph against a 6-node multi-agent pipeline (`MarketAnalyst` + `SentimentAnalyst` → `Coordinator` → `RiskGuard` → `PaperBuy` / `PaperSell`) running on [`GraphEngine`](f8n-Backend/app/graph/engine.py) with [`AgentToolbox`](f8n-Backend/app/agents/tools.py) and [`HistoricalContext`](f8n-Backend/app/graph/execution_context.py) (500 iterations after a 20-tick warmup, `deterministic` agent mode so tool-call execution and trace capture are isolated from remote LLM network latency):

| Scenario | Nodes | Iterations | Ticks/sec | Mean (ms) | p95 (ms) | Traces Recorded |
|---|---:|---:|---:|---:|---:|---:|
| `rule_5_node` (Price + Spread + Threshold + Buy) | 5 | 500 | **4,601.5** | 0.2154 | 0.3859 | 0 |
| `multi_agent_unguarded_every_tick` (0s cadence) | 6 | 500 | **921.5** | 1.0828 | 1.6701 | 1,500 |
| `multi_agent_cadence_300s_guarded` (300s cadence) | 6 | 500 | **3,993.0** | 0.2488 | 1.0970 | 288 |

**Key takeaway:** Tool-backed multi-agent orchestration + `RiskGuard` safety checks run in **~1.08 ms/tick** when re-evaluating every single tick, and **0.25 ms/tick** (**4.3×** faster) when decision cadence gating (`300s`) skips redundant LLM/agent invocations between intervals.

---

## 2. End-to-End Behavioral Backtest Replay Throughput

Measures full simulation throughput (advancing `HistoricalContext`, executing the 6-node multi-agent + `RiskGuard` graph at 300s decision cadence, updating `Portfolio` fills/equity, and computing `compute_summary()` + `compute_behavior_metrics()` + `compute_buy_and_hold_return_pct()`):

| Window | 1m Bars | Wall Time (ms) | Throughput (bars/sec) | Decisions Evaluated | Trades Executed |
|---|---:|---:|---:|---:|---:|
| `1_day_1m_bars` | 1,440 | **652.40** | **2,207.2** | 864 | 166 |
| `7_days_1m_bars` | 10,080 | **4,312.12** | **2,337.6** | 6,048 | 166 |

**Key takeaway:** A full 7-day 1-minute-resolution multi-agent behavioral backtest (10,080 bars, 6,048 recorded agent decision traces) completes in **~4.31 seconds** in-process.

---

## 3. Graph DAG & Port-Type Validation Latency

Measures [`validate_graph()`](f8n-Backend/app/graph/engine.py) (cycle detection + block lookup + input/output port `data_type` checking executed on `POST`/`PUT /api/strategies`) across 500 iterations:

| Graph Size | Nodes | Edges | Mean (ms) | Validations/sec |
|---|---:|---:|---:|---:|
| 1 multi-agent pipeline | 6 | 5 | **0.0292** | **34,285.6** |
| 10 pipelines | 60 | 50 | **0.2618** | **3,819.9** |
| 50 pipelines | 300 | 250 | **1.3335** | **749.9** |

---

## 4. Verification & Mutation Testing Quality

Measured via `pytest --cov=app --cov-branch` and [`f8n-Backend/scripts/mutation_check.py`](f8n-Backend/scripts/mutation_check.py) (single-site AST operator/boundary mutations, `--max-per-file 8`):

| Suite / Module | Metric | Result |
|---|---|---|
| Backend unit & API suite (`pytest`) | Test cases / Branch+Stmt coverage | **71 passed**, **83.11%** |
| `app/execution/portfolio.py` | Mutants killed | **8 / 8 (100%)** |
| `app/agents/tools.py` | Mutants killed | **8 / 8 (100%)** |
| `app/blocks/indicators.py` | Mutants killed | **7 / 7 (100%)** |
| `app/blocks/logic.py` | Mutants killed | **6 / 6 (100%)** |
| `app/blocks/safety.py` | Mutants killed | **7 / 8 (87.5%)** |
| `app/backtest/metrics.py` | Mutants killed | **6 / 8 (75.0%)** |
| **Overall AST Mutation Score** | **Total killed** | **42 / 45 (93.3%)** |

---

## Reproducing

Raw JSON output is saved at [`f8n-Backend/benchmarks/results/agents_eval.json`](f8n-Backend/benchmarks/results/agents_eval.json).

```bash
cd f8n-Backend
python -m benchmarks.bench_agents_and_eval --out benchmarks/results/agents_eval.json
pytest --cov=app --cov-branch --cov-fail-under=80
python scripts/mutation_check.py --min-kill-pct 75 --max-per-file 8
```
