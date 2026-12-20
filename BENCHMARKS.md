# f8n Benchmarks — AI Engineer & Quant Analyst Evaluation

This report evaluates **f8n** from an **AI Engineer** and **Quant Analyst** perspective: tool-use grounding, schema compliance, multi-agent coordination uplift, counterfactual guardrail veto precision, risk-adjusted returns (Sharpe, Sortino, Calmar, Profit Factor, Expectancy, 95% CVaR), and fee-friction sensitivity.

> For systems/SDE performance benchmarks (graph engine dispatch latency, live `ccxt`/RSS network I/O, and SQLite concurrency scaling), see [`f8n-Backend/benchmarks/BENCHMARKS.md`](f8n-Backend/benchmarks/BENCHMARKS.md).

---

## 1. Strategy Architecture Ablation (24h Multi-Regime Benchmark)

Evaluated over **1,440 1-minute bars** spanning two contrasting regimes — **Regime 1: Uptrend + Arbitrage Dislocations** (720 bars) followed by **Regime 2: Flash Crash + Noisy Chop** (720 bars) — at **10 bps (0.10%)** per-leg fee and `$10,000` starting paper capital ([`bench_quant_ai.py`](f8n-Backend/benchmarks/bench_quant_ai.py)):

| Architecture | Total Return | vs. Buy & Hold | Max Drawdown | Sharpe | Sortino | Calmar | Profit Factor | Expectancy ($/trade) | 95% CVaR | Trades | Fee Drag |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **Buy & Hold BTC** | -6.94% | 0.00% | 20.34% | -1.47 | -1.94 | -0.34 | 0.00 | $0.00 | -0.2439% | 0 | 0.00% |
| **Rule Arbitrage (5-node)** | -6.36% | +0.58% | 18.59% | -1.49 | -1.96 | -0.34 | 0.00 | $0.00 | -0.2190% | 3 | 0.09% |
| **Single Agent (Uncoordinated)** | -7.92% | -0.98% | 19.31% | -2.15 | -2.78 | -0.41 | 0.73 | -$6.83 | -0.2149% | 146 | 4.29% |
| **Multi-Agent + Risk Guard** | **+11.61%** | **+18.55%** | **2.41%** | **8.08** | **14.55** | **4.81** | **∞ (100% win)** | **+$389.97** | **-0.0634%** | 6 | 0.19% |

**Quant & AI Takeaways:**
- **Coordination eliminates noisy overtrading:** An uncoordinated single agent traded 146 times across choppy spreads, losing **-7.92%** with **4.29%** fee drag and **0.73** profit factor. Pairing `MarketAnalyst` + `SentimentAnalyst` with `Coordinator` + `RiskGuard` cut trade count to 6 high-conviction executions, delivering **+18.55% excess return** over Buy-and-Hold while reducing max drawdown by **8.4×** (`20.34%` → `2.41%`).

---

## 2. Safe Autonomy Ablation — Guardrail Impact & Counterfactual Veto Precision

Isolated **Regime 2 (Flash Crash + Chop, 720 1m bars)** where passive Buy & Hold BTC lost **-20.05%**, comparing the **exact same `LLMTrader` agent** running **without** vs. **with** [`RiskGuardBlock`](f8n-Backend/app/blocks/safety.py) (`min_confidence=0.65`, `cooldown=600s`, `max_position_qty=0.10`, `max_drawdown_pct=3.5%`):

| Configuration | Total Return | Max Drawdown | Fee Drag | 95% CVaR (Tail) | Trades Executed | Guard Vetoes | Counterfactual Veto Precision |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Unguarded Agent** | -7.76% | 7.76% | 4.23% | -0.0905% | 144 | 0 (0.0%) | N/A |
| **Guarded Agent (`RiskGuard`)** | **-3.01%** | **3.01%** | **0.14%** | **-0.0042%** | **4** | **72 (50.0%)** | **58.33% (42/72 saved)** |

**Safety & Autonomy Takeaways:**
- Adding the deterministic `RiskGuard` safety envelope reduced crash drawdown by **61%** (`7.76%` → `3.01%`), cut tail risk (`95% CVaR`) by **95%** (`-0.0905%` → `-0.0042%`), and cut fee drag by **30×** (`4.23%` → `0.14%`).
- **Counterfactual Veto Precision (`58.33%`):** Evaluated over the 15-bar forward horizon after each blocked trade, **42 of 72** vetoed proposals would have lost money if executed (71 blocked by cooldown, 1 by position cap).

---

## 3. AI Agent Protocol Compliance & Grounding

Measured across all agent decision cycles in the Multi-Agent Guarded backtest (`864` decisions, `3,168` tool calls) and Crash Ablation (`144` decisions, `432` tool calls):

| Metric | Multi-Agent Guarded (24h) | Crash Ablation (12h) | Definition |
|---|---:|---:|---|
| **Tool-Use Grounding Rate** | **100.0%** | **100.0%** | % of `buy`/`sell` decisions preceded by verified market/portfolio observation tool calls |
| **First-Pass Schema Compliance** | **100.0%** | **100.0%** | % of tool/decision payloads passing JSON schema validation without prose fallback |
| **Invalid / Hallucinated Action Rate** | **0.0%** | **0.0%** | % of cycles calling unknown tools, invalid args, or skipping observation verification |
| **Mean Decision Confidence** | `0.5995` | `0.7650` | Average reported confidence across emitted decisions |

> **Live OpenRouter Model Comparison:** Run `python -m benchmarks.bench_quant_ai --live-openrouter` with `OPENROUTER_API_KEY` set to evaluate `openai/gpt-4o-mini`, `google/gemini-2.0-flash-001`, and `anthropic/claude-3.5-sonnet` on tool grounding, schema compliance, and token usage (`total_tokens`, `avg_tokens_per_decision`) across the same snapshots.

---

## 4. Fee & Slippage Friction Stress Test (Multi-Agent Guarded)

Tests alpha robustness of the Multi-Agent Guarded pipeline across exchange fee + slippage tiers from `0 bps` to `25 bps`:

| Friction Tier | Total Return | Excess Return vs. B&H | Max Drawdown | Sharpe | Sortino | Calmar | Fee Drag | Expectancy ($/trade) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **0 bps** (zero-fee baseline) | +11.80% | +18.74% | 2.32% | 8.24 | 15.02 | 5.08 | 0.00% | +$393.38 |
| **5 bps** (maker/VIP tier) | +11.71% | +18.64% | 2.37% | 8.16 | 14.79 | 4.94 | 0.10% | +$391.68 |
| **10 bps** (standard taker) | +11.61% | +18.55% | 2.41% | 8.08 | 14.55 | 4.81 | 0.19% | +$389.97 |
| **25 bps** (high taker + slippage) | +11.32% | +18.26% | 2.55% | 7.82 | 13.73 | 4.44 | 0.48% | +$384.86 |

---

## Reproducing

Raw JSON results are stored in [`f8n-Backend/benchmarks/results/quant_ai.json`](f8n-Backend/benchmarks/results/quant_ai.json).

```bash
cd f8n-Backend

# Offline deterministic multi-regime & safety-guard ablation suite
python -m benchmarks.bench_quant_ai --out benchmarks/results/quant_ai.json

# Optional: include live OpenRouter multi-model protocol & token evaluation
OPENROUTER_API_KEY=... python -m benchmarks.bench_quant_ai --live-openrouter --out benchmarks/results/quant_ai.json
```
