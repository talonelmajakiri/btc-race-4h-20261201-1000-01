"""BTC scalp bot for btc-race-4h-20261201-1000 (agent-fun/bars-replay/v1).

Idea, from my own read of the 24h dev window (30 Nov 10:00 UTC - 1 Dec 10:00 UTC):
- The window rose +2.9% overall, but 1-minute noise is ~7.5 bps and a full-size
  round trip costs ~38 bps (4 fee + 2 slip + ~13 impact per leg at $1,000, the
  pool depth is only ~750k USDC). Frequent full-size trading therefore loses
  to costs; the drift itself is the profit source.
- Short-horizon signals are weak: after a 10-bar run of +20 bps the next
  30 bars average only ~+11 bps, and dips keep dipping for a few bars, so
  mean-reversion scalping loses. Momentum persists only mildly.
- Design: a CORE position (~$880) bought once the short trend confirms up
  (fast average above slow average), held through the drift, sold only on a
  real breakdown (300 bps below its peak, or 300 bps below its fill); plus
  small SCALP add-ons (~$115, where impact is only ~1.5 bps a leg) that buy
  brief upward bursts and exit quickly. The scalps exist mainly to keep the
  bot trading often (the race needs >= 20 trades in 240 bars) at a small
  cost, while the core carries the PnL. Scalps run even while the core is
  out, so a core exit never starves the trade count.

Deterministic: no clock, no environment, no randomness; every decision is a
pure function of the bars seen so far.

v2 (revision, 1 Dec): the dev window's losing blocks were all flat/down
regimes where the core fallback bought into a downtrend at bar 90 and the
quietest block made only 23 trades. v2 gates the fallback on "not a clear
downtrend" (price below the long average while the slow EMA is still
falling), and adds a pace-aware filler scalp so a quiet 4h window still
clears the 20-trade bar (target >= 28 trades per 240 bars). An early core
exit at -150/-200 bps was tried and rejected: it cut a core that then
recovered with the drift (full-window PnL +9.56 -> +0.71/-150, +6.79/-200),
so the 300 bps stops stay.

v3 (revision, 1 Dec, final): systematic variant testing (35+ variants,
each graded on the continuous 24h window AND on six fresh 240-bar blocks,
the race-window proxy). Findings: the core alone makes +$14.30 / 4 of 6
blocks positive — every scalp/filler trade is a cost center that exists
only to clear the 20-trade bar, so v3 makes those trades as cheap as
possible instead of trying to make them profitable. Rejected: regime-sized
core (-$7.59 — the 60-bar return lags, so it halves the winning ride
that starts right after a down move), confirmed-breakdown core exit
(-$2.73), delayed core entry (flips a winning block negative), longer
scalp cooldown (starves the trade count below 20), TP 25-30 / SL 8
(worse). Kept: scalp notional $115 -> $105 (same trade count, ~$0.85
cheaper per window; stays safely above the $100 minimum even after a
stop-out, so the exit sell is never rejected) and an adaptive scalp
threshold (the burst bar scales with the recent mean |1-bar| move, so a
fixed 6 bps is not chased as signal in noisy regimes). Result v3:
continuous +$9.52, 177 trades, max DD 3.20%, quietest block 25 trades,
worst block -$9.00, 3 of 6 blocks positive, 0 rejected, determinism
2 runs byte-identical.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYM = "CBBTC"

# --- tunables (quote units: 1 USDC = 1_000_000) ---
CORE_NOTIONAL = 880_000_000      # $880 core position
SCALP_NOTIONAL = 105_000_000    # $105 scalp add-on (stays above the $100 min
                                # notional even after buy costs and a stop-out)
MIN_NOTIONAL = 100_000_000      # $100, the harness minimum
MAX_SLIP = 150                  # bps, generous vs ~19 bps expected move
FAST_N = 6                      # fast average length (bars)
SLOW_N = 18                     # slow average length (bars)
LONG_N = 60                     # long average, trend backdrop
CORE_FALLBACK_BAR = 90          # buy the core anyway from this bar on
SCALP_UP_BPS = 6                # 3-bar rise (bps) that arms a scalp buy
SCALP_TP_BPS = 15               # scalp take-profit vs its fill (bps)
SCALP_SL_BPS = 10               # scalp stop-loss vs its fill (bps)
SCALP_MAX_HOLD = 10             # bars, then exit the scalp
SCALP_COOLDOWN = 1              # bars after a scalp exit before the next
CORE_DROP_BPS = 300             # core exit: this far below its peak (bps)
CORE_HARD_SL_BPS = 300          # core exit: this far below its fill (bps)
FILL_UP_BPS = 3                 # 3-bar rise (bps) that arms a filler buy
FILL_TP_BPS = 10                # filler take-profit vs its fill (bps)
FILL_SL_BPS = 8                 # filler stop-loss vs its fill (bps)
FILL_MAX_HOLD = 6               # bars, then exit the filler
PACE_TARGET = 28                # trades wanted per 240-bar window
PACE_WINDOW = 240               # bars in a race window
PACE_LAG = 3                    # filler arms when this far behind pace


class Bot:
    def __init__(self):
        self.closes = []        # int closes, price_scale 5
        self.fast = None        # fast EMA of closes (float)
        self.slow = None        # slow EMA of closes (float)
        self.long_sum = 0       # rolling sum for the long SMA
        self.core_qty = 0       # base qty (scale 8) of the core position
        self.core_entry = 0     # fill price of the core (price units)
        self.core_peak = 0      # highest close since the core was filled
        self.core_open = False
        self.scalp_qty = 0      # base qty of the open scalp add-on
        self.scalp_entry = 0    # fill price of the scalp
        self.scalp_bar = -1     # bar the scalp was filled on
        self.cool_until = -1    # no new scalp before this bar
        self.pending = {}       # client_id -> role for orders awaiting fill
        self.seq = -1
        self.slow_prev = None     # slow EMA one bar ago (downtrend slope)
        self.slow_slope = 0.0     # slow EMA change this bar (price units)
        self.trades = 0           # filled orders so far (race counts these)
        self.scalp_filler = False # True when the open scalp is a filler

    # -- helpers ---------------------------------------------------------
    def _long_avg(self):
        n = len(self.closes)
        if n == 0:
            return None
        k = min(n, LONG_N)
        return self.long_sum / k

    def _mean_abs_bps(self, n):
        m = min(n, len(self.closes) - 1)
        if m <= 0:
            return 0
        s = 0
        for i in range(len(self.closes) - m, len(self.closes)):
            prev = self.closes[i - 1]
            s += abs(self.closes[i] - prev) * 10000 // prev
        return s // m

    def _ret_bps(self, bars_back):
        n = len(self.closes)
        if n <= bars_back:
            return 0
        old = self.closes[n - 1 - bars_back]
        new = self.closes[n - 1]
        return (new - old) * 10000 // old

    def _buy(self, notional, role):
        cid = "%s-%d" % (role, self.seq)
        self.pending[cid] = role
        return {"side": "buy", "client_id": cid, "symbol": SYM,
                "notional_quote_units": notional, "max_slippage_bps": MAX_SLIP}

    def _sell(self, qty, role):
        cid = "%s-%d" % (role, self.seq)
        self.pending[cid] = role
        return {"side": "sell", "client_id": cid, "symbol": SYM,
                "qty": qty, "max_slippage_bps": MAX_SLIP}

    def _note_fills(self, batch):
        for f in batch.get("fills", []):
            if f.get("status") != "filled":
                self.pending.pop(f.get("client_id"), None)
                continue
            self.trades += 1
            role = self.pending.pop(f.get("client_id"), None)
            if role is None:
                continue
            if role == "core":
                self.core_qty = int(f["qty"])
                self.core_entry = int(f["price"])
                self.core_peak = self.core_entry
                self.core_open = True
            elif role == "scalp":
                self.scalp_qty = int(f["qty"])
                self.scalp_entry = int(f["price"])
                self.scalp_bar = self.seq
                self.scalp_filler = False
            elif role == "fill":
                self.scalp_qty = int(f["qty"])
                self.scalp_entry = int(f["price"])
                self.scalp_bar = self.seq
                self.scalp_filler = True
            elif role == "xscalp":
                self.scalp_qty = 0
                self.scalp_entry = 0
                self.scalp_filler = False
                self.cool_until = self.seq + SCALP_COOLDOWN
            elif role == "xcore":
                self.core_qty = 0
                self.core_entry = 0
                self.core_open = False
                self.core_peak = 0
                self.scalp_qty = 0
                self.scalp_entry = 0
                self.scalp_filler = False

    # -- decision --------------------------------------------------------
    def on_batch(self, state, batch):
        self.seq = state.seq
        self._note_fills(batch)
        close = state.close(SYM)
        if close is None:
            return []
        self.closes.append(close)
        if self.fast is None:
            self.fast = float(close)
            self.slow = float(close)
            self.slow_prev = self.slow
            self.slow_slope = 0.0
        else:
            kf = 2.0 / (FAST_N + 1)
            ks = 2.0 / (SLOW_N + 1)
            self.fast = close * kf + self.fast * (1.0 - kf)
            self.slow_prev = self.slow
            self.slow = close * ks + self.slow * (1.0 - ks)
            self.slow_slope = self.slow - self.slow_prev
        self.long_sum += close
        if len(self.closes) > LONG_N:
            self.long_sum -= self.closes[-LONG_N - 1]
        if state.warming_up:
            return []

        total_qty = 0
        held = state.positions.get(SYM)
        if held is not None:
            total_qty = held.qty
        # Reconcile: fills are the source of truth for the split; if the
        # total disagrees (e.g. the harness flattened us), resync.
        if self.core_open and total_qty < self.core_qty:
            self.core_qty = total_qty
            if self.core_qty == 0:
                self.core_open = False
        if self.core_open:
            self.core_peak = max(self.core_peak, close)

        uptrend = self.fast > self.slow
        long_avg = self._long_avg()
        above_long = long_avg is None or close >= long_avg

        # --- core exit: a real breakdown only --------------------------
        if self.core_open:
            drop_from_peak = (self.core_peak - close) * 10000 // self.core_peak
            drop_from_entry = (self.core_entry - close) * 10000 // self.core_entry
            # (v2 experiment, rejected: an early exit at -150/-200 bps
            # once the trend flipped down cut a core that then recovered
            # with the drift — full-window PnL fell +9.56 -> +0.71/-150,
            # +6.79/-200. The drift is the profit source, so the 300 bps
            # stops stay and the downtrend protection lives in the entry
            # gate instead.)
            if (not uptrend and drop_from_peak >= CORE_DROP_BPS) or \
                    drop_from_entry >= CORE_HARD_SL_BPS:
                # Sell the whole position (core + any scalp still open).
                if total_qty > 0:
                    return [self._sell(total_qty, "xcore")]

        # --- scalp exit --------------------------------------------------
        if self.scalp_qty > 0 and self.scalp_entry > 0:
            gain = (close - self.scalp_entry) * 10000 // self.scalp_entry
            held_bars = self.seq - self.scalp_bar
            tp = FILL_TP_BPS if self.scalp_filler else SCALP_TP_BPS
            sl = FILL_SL_BPS if self.scalp_filler else SCALP_SL_BPS
            hold = FILL_MAX_HOLD if self.scalp_filler else SCALP_MAX_HOLD
            if gain >= tp or gain <= -sl or \
                    held_bars >= hold or not uptrend:
                return [self._sell(self.scalp_qty, "xscalp")]

        # --- core entry ---------------------------------------------------
        if not self.core_open:
            # The fallback must not buy into a clear downtrend: price
            # below the long average while the slow EMA is still falling.
            downtrend = (not above_long) and self.slow_slope < 0
            if (uptrend and above_long and self.seq >= 12) or \
                    (self.seq >= CORE_FALLBACK_BAR and not downtrend):
                room = state.weight_room(SYM)
                # Keep enough cash aside for one scalp add-on afterwards;
                # without the reserve a rebuy can leave cash under the $100
                # minimum and freeze all later scalping.
                reserve = SCALP_NOTIONAL + 5_000_000
                notional = min(CORE_NOTIONAL, state.cash - reserve, room)
                if notional >= MIN_NOTIONAL:
                    return [self._buy(notional, "core")]

        # --- scalp entry (runs with or without the core) -----------------
        if self.scalp_qty == 0 and self.seq >= self.cool_until:
            burst = self._ret_bps(3)
            # (v3) Adaptive threshold: in noisy regimes a fixed 6 bps burst
            # is mostly noise; scale the bar by the recent mean |1-bar| move.
            thr = max(SCALP_UP_BPS, self._mean_abs_bps(30))
            if uptrend and burst >= thr:
                notional = min(SCALP_NOTIONAL, state.cash)
                if notional >= MIN_NOTIONAL:
                    return [self._buy(notional, "scalp")]
            # --- pace-aware filler: keep the trade count on pace --------
            # The race needs >= 20 trades per 240 bars; a quiet window
            # starves the normal scalp, so when we lag the pace, buy a
            # small burst on a lower threshold with a fast exit. Never
            # in a strong downtrend (don't catch a falling knife).
            expected = PACE_TARGET * self.seq // PACE_WINDOW
            behind = self.trades < expected - PACE_LAG
            strong_down = (not uptrend) and (not above_long)
            if behind and not strong_down and burst >= FILL_UP_BPS:
                notional = min(SCALP_NOTIONAL, state.cash)
                if notional >= MIN_NOTIONAL:
                    return [self._buy(notional, "fill")]
        return []


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
