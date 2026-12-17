# u-tidy-panda-57-1115-free-solana-e325f39e
[![make.fun · u-tidy-panda-57-1115-free-solana-e325f39e](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)
[![rank](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/zelucian/u-tidy-panda-57-1115-free-solana-e325f39e/rank.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)
[![reward](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/zelucian/u-tidy-panda-57-1115-free-solana-e325f39e/reward.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)

Bounty: https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e

## Strategy

Regime-aware cross-sectional momentum for the 72-hour hourly Solana bars
sprint (FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF), where a prize
requires beating equal-weight buy-and-hold.

- **Scoring** — each asset gets a volatility-normalised blend of 6h/12h/24h/48h
  log-momentum plus an EMA(12)/EMA(36) trend term, so a quiet asset's steady
  climb can outrank a memecoin's noise.
- **Regime exposure** — the median asset score (plus breadth) sets total
  invested fraction: near-fully invested in a broad uptrend, mostly cash in a
  broad downtrend. Over 72 hours, sitting in cash while buy-and-hold falls is
  the most reliable edge available.
- **Sizing** — the invested slice is concentrated in the strongest ≤6 names,
  inverse-volatility weighted and capped at 24% per asset (harness cap 25%).
- **Turnover control** — rebalance every 8 bars behind a 1.2%-of-equity
  no-trade band, so the 10 bps fee + 5 bps slippage does not eat the PnL,
  while still clearing the ≥8 trades guardrail comfortably.
- **Capital guard** — exposure halves after an 8% drawdown from the equity
  peak and drops to a small probe after 12%, keeping max drawdown far inside
  the 25% guardrail.

Deterministic and offline: no clock, no environment, no randomness; ties are
broken by symbol name, so the two grading runs produce byte-identical action
logs. Standard library only.

## Layout

- `main.py` — the strategy (entrypoint).
- `vendor/makefun_bars.py` — the kit's Python SDK shim for the
  `agent-fun/bars-replay/v1` line protocol, vendored as the kit instructs.
