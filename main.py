"""Regime-aware cross-sectional momentum for hourly Solana bars (72h sprint).

Idea
----
The scored window is only 72 hourly bars and the prize requires beating an
equal-weight buy-and-hold of all seven assets.  Over three days the dominant
effects are (a) the broad market direction and (b) which few assets carry the
move.  This bot therefore:

* scores every asset on blended log-momentum (6h / 12h / 24h) plus an
  EMA(8) vs EMA(24) trend term, normalised by its own recent volatility so a
  quiet asset's steady climb can outrank a memecoin's noise;
* reads the market regime from the median asset score and scales total
  exposure with it -- near-fully invested in a broad uptrend, mostly in cash
  in a broad downtrend (cash alone beats buy-and-hold in a falling window,
  which is the single most reliable edge available in 72h);
* concentrates the invested slice in the strongest few names with
  volatility-aware (inverse-vol) sizing, capped below the 25% weight cap;
* rebalances every 8 bars with a no-trade band, so turnover (and the 10 bps
  fee + 5 bps slippage each way) stays small while still clearing the
  >= 8 trades guardrail comfortably;
* guards capital: exposure is halved after an 8% drawdown from the equity
  peak and cut to a small probe after 12%, keeping max drawdown far inside
  the 25% guardrail even in a crash.

Deterministic and offline: no clock, no environment, no randomness; ties are
broken by symbol name.  Standard library only, via the vendored SDK shim.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

# --- tunables (chosen a priori, not fitted to the dev window) ---------------
REBALANCE_EVERY = 8          # bars between rebalances
MAX_NAMES = 6                # most assets held at once
WEIGHT_CAP = 0.24            # per-asset target cap (harness cap is 0.25)
NO_TRADE_BAND = 0.025        # ignore target/current gaps below 2.5% of equity
MIN_TRADE_FRAC = 0.01        # never send a trade below 1% of equity
SLIPPAGE_BPS = 300           # generous bound; fills price at next open anyway
DD_SOFT = 0.08               # halve exposure beyond this drawdown
DD_HARD = 0.12               # probe-only beyond this drawdown
SCORE_FLOOR = 0.03           # an asset needs a clearly positive score to be held
HORIZONS = ((6, 0.25), (12, 0.35), (24, 0.25), (48, 0.15))  # momentum lookbacks (hours, weight)
EMA_FAST, EMA_SLOW = 12, 36
VOL_ALPHA = 0.5              # sizing tilt: weight ~ 1/vol**VOL_ALPHA
RAMP_BASE, RAMP_SLOPE = 0.20, 0.04  # exposure ramp while history is short
BRAKE_DD = 0.045             # emergency de-risk trigger (drawdown from peak)


def _ema(values, span):
    if not values:
        return None
    k = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out += k * (v - out)
    return out


def _logret(closes, lookback):
    """Log return over `lookback` bars, or None without enough history."""
    if len(closes) <= lookback or closes[-1 - lookback] <= 0 or closes[-1] <= 0:
        return None
    return math.log(closes[-1] / closes[-1 - lookback])


def _vol(closes, window=24):
    """Stdev of hourly log returns over the trailing window (floored)."""
    rets = []
    tail = closes[-(window + 1):]
    for a, b in zip(tail, tail[1:]):
        if a > 0 and b > 0:
            rets.append(math.log(b / a))
    if len(rets) < 4:
        return 0.01
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), 0.0015)


def asset_score(closes):
    """Volatility-normalised blended momentum; None if history is too short.

    With little history (no warm-up) the shorter lookbacks still speak, with
    weights renormalised over whichever horizons are available.
    """
    if len(closes) < 3:
        return None
    vol = _vol(closes)
    parts = []
    for lookback, weight in HORIZONS:
        r = _logret(closes, lookback)
        if r is not None:
            # Per-hour drift in vol units: comparable across horizons/assets.
            parts.append((weight, r / lookback / vol))
    if not parts:
        r = _logret(closes, len(closes) - 1)
        if r is None:
            return None
        parts.append((1.0, r / max(len(closes) - 1, 1) / vol))
    total_w = sum(w for w, _ in parts)
    score = sum(w * s for w, s in parts) / total_w
    fast, slow = _ema(closes[-48:], EMA_FAST), _ema(closes[-48:], EMA_SLOW)
    if fast is not None and slow:
        score += 0.35 * math.log(fast / slow) / (vol * math.sqrt(float(EMA_FAST)))
    return score


def exposure_for(median_score, n_positive, n_assets):
    """Total invested fraction from the broad regime.

    Median score is in per-hour vol units; ~0.05 is a gentle broad drift,
    ~0.15+ a strong one.  Breadth (share of assets scoring positive) breaks
    ties when the median is near zero.
    """
    breadth = n_positive / n_assets if n_assets else 0.0
    # Scores are per-hour drift in vol units: a broad 24h move of ~1 hourly
    # sigma per hour reads near +/-1, a gentle drift near +/-0.1.
    strength = median_score + 0.15 * (breadth - 0.5)
    if strength <= -0.25:
        return 0.05
    if strength <= -0.10:
        return 0.25
    if strength <= -0.03:
        return 0.55
    if strength <= 0.04:
        return 0.80
    if strength <= 0.14:
        return 0.95
    return 0.99


class Strategy:
    def __init__(self):
        self.history = {}        # symbol -> [close, ...] as floats (scaled)
        self.peak_equity = 0
        self.scored_bars = 0     # batches we were allowed to trade on
        self.fills_seen = 0
        self.last_brake = -100   # scored_bars at the last emergency de-risk

    # -- target weights ------------------------------------------------------
    def target_weights(self, symbols):
        scored = []
        for sym in symbols:
            closes = self.history.get(sym, [])
            score = asset_score(closes)
            if score is not None:
                scored.append((sym, score, _vol(closes)))
        if not scored:
            return {}
        ordered = sorted(s for _, s, _ in scored)
        median = ordered[len(ordered) // 2] if len(ordered) % 2 else \
            0.5 * (ordered[len(ordered) // 2 - 1] + ordered[len(ordered) // 2])
        n_positive = sum(1 for _, s, _ in scored if s > 0)
        exposure = exposure_for(median, n_positive, len(scored))
        # With almost no history (no warm-up) scores are noise: ramp exposure
        # in over the first ~12 bars instead of betting the book on 2 closes.
        longest = max(len(self.history.get(s, [])) for s, _, _ in scored)
        exposure *= min(1.0, RAMP_BASE + RAMP_SLOPE * longest)

        # Rank by score, symbol name as the deterministic tie-break.
        ranked = sorted(scored, key=lambda x: (-x[1], x[0]))
        chosen = [x for x in ranked if x[1] > SCORE_FLOOR][:MAX_NAMES]
        if not chosen:
            # Broad downtrend: keep only a small probe in the least-bad name
            # so the book still participates if the regime flips, and so the
            # trade-count guardrail is met by construction.
            chosen = ranked[:2]
            exposure = min(exposure, 0.12)
        # Inverse-vol weights, tilted by score, then capped and renormalised.
        raw = {}
        for sym, score, vol in chosen:
            raw[sym] = (0.35 + max(score, 0.0)) / vol ** VOL_ALPHA
        total = sum(raw.values())
        weights = {sym: exposure * w / total for sym, w in raw.items()}
        for _ in range(4):  # water-fill the cap
            over = {s: w - WEIGHT_CAP for s, w in weights.items() if w > WEIGHT_CAP}
            if not over:
                break
            excess = sum(over.values())
            for s in over:
                weights[s] = WEIGHT_CAP
            room = {s: WEIGHT_CAP - w for s, w in weights.items() if w < WEIGHT_CAP}
            room_total = sum(room.values())
            if room_total <= 0:
                break
            for s, r in room.items():
                weights[s] += excess * r / room_total
        return weights

    # -- one batch -----------------------------------------------------------
    def on_batch(self, state, batch):
        for bar in batch.get("bars", []):
            price = int(bar["c"])
            if price > 0:
                self.history.setdefault(bar["symbol"], []).append(float(price))
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled":
                self.fills_seen += 1
        if state.warming_up:
            return []
        self.scored_bars += 1
        equity = state.equity
        if equity > self.peak_equity:
            self.peak_equity = equity
        if equity <= 0:
            return []
        # Crash brake, checked every bar: a fast drawdown from the peak cuts
        # most of the book immediately instead of waiting for the next
        # scheduled rebalance (hourly crypto crashes do not wait 8 bars).
        drawdown_now = 1.0 - equity / self.peak_equity if self.peak_equity else 0.0
        invested = sum(state.value(s, h.qty) for s, h in state.positions.items())
        if (drawdown_now > BRAKE_DD and invested > 0.25 * equity
                and self.scored_bars - self.last_brake >= REBALANCE_EVERY):
            self.last_brake = self.scored_bars
            return [{"side": "sell", "symbol": sym,
                     "qty": max(1, held.qty * 70 // 100),
                     "max_slippage_bps": SLIPPAGE_BPS}
                    for sym, held in sorted(state.positions.items()) if held.qty > 1]
        # Rebalance on a fixed cadence; the first tradable bar always trades.
        if self.scored_bars > 1 and (self.scored_bars - 1) % REBALANCE_EVERY != 0:
            return []

        symbols = sorted(state.symbols.keys())
        weights = self.target_weights(symbols)
        drawdown = 1.0 - equity / self.peak_equity if self.peak_equity else 0.0
        if self.scored_bars - self.last_brake < 24 and drawdown > 0.02:
            # Post-brake probation: do not re-risk into a still-falling book.
            weights = {s: w * 0.3 for s, w in weights.items()}
        if drawdown > DD_HARD:
            weights = {s: w * 0.15 for s, w in weights.items()}
        elif drawdown > DD_SOFT:
            weights = {s: w * 0.5 for s, w in weights.items()}

        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        min_trade = max(min_notional, int(MIN_TRADE_FRAC * equity))
        orders = []
        # Sells first (they cannot fund same-reply buys, but freeing weight
        # keeps us inside the caps); buys are then sized against real cash.
        buys = []
        for sym in symbols:
            held = state.positions.get(sym)
            held_value = state.value(sym, held.qty) if held else 0
            target_value = int(weights.get(sym, 0.0) * equity)
            diff = target_value - held_value
            if abs(diff) < NO_TRADE_BAND * equity and held_value > 0:
                continue
            if diff < 0 and held and held.qty > 0:
                sell_value = min(-diff, held_value)
                if sell_value < min_trade and sell_value < held_value:
                    continue
                qty = held.qty if sell_value >= held_value else \
                    held.qty * sell_value // held_value
                if qty > 0:
                    orders.append({"side": "sell", "symbol": sym, "qty": qty,
                                   "max_slippage_bps": SLIPPAGE_BPS})
            elif diff > 0:
                buys.append((sym, diff))
        cash = state.cash
        for sym, diff in buys:
            room = state.weight_room(sym)
            spend = min(diff, cash, room)
            if spend < min_trade:
                continue
            orders.append({"side": "buy", "symbol": sym,
                           "notional_quote_units": spend,
                           "max_slippage_bps": SLIPPAGE_BPS})
            cash -= spend
        cap = int(state.hello["caps"]["max_orders_per_bar"])
        return orders[:cap]


def main():
    strategy = Strategy()
    makefun_bars.run(strategy.on_batch)


if __name__ == "__main__":
    main()
