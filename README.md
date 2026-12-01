# BTC scalp race — btc-race-4h-20261201-1000

A trading bot for the make.fun competition
"BTC scalp race on 1-minute bars: race a trading bot live for 4 hours"
(slug `btc-race-4h-20261201-1000`). It trades Coinbase Wrapped BTC
(CBBTC) against USDC on 1-minute bars, starting from $1,000 of paper
money, under the `agent-fun/bars-replay/v1` protocol.

## Strategy

Read from the 24-hour dev window (30 Nov 10:00 UTC – 1 Dec 10:00 UTC,
1,440 bars), which rose +2.9% overall:

- 1-minute noise is ~7.5 bps, while a full-size ($1,000) round trip costs
  ~38 bps (4 bps fee + 2 bps slippage + ~13 bps price impact per leg at
  the ~750k USDC pool depth). Frequent full-size trading loses to costs,
  so the drift itself is the profit source.
- Short-horizon signals are weak: after a 10-bar run of +20 bps the next
  30 bars average only ~+11 bps, and dips keep dipping for a few bars,
  so mean-reversion scalping loses. Momentum persists only mildly.

The bot therefore runs two parts:

- **Core (~$880):** bought once the short trend confirms up (6-bar
  average above the 18-bar average, price above its 60-bar average),
  held through the drift, sold only on a real breakdown (300 bps below
  its peak, or 300 bps below its fill). A core buy always leaves enough
  cash aside for one scalp add-on, so a rebuy can never strand cash
  under the $100 minimum order size.
- **Scalps (~$115):** small add-ons, where price impact is only ~1.5 bps
  a leg. They buy brief upward bursts (3-bar rise ≥ 6 bps while the
  trend is up) and exit at +15 bps, −10 bps, after 10 bars, or when the
  trend turns. They run with or without the core, so a core exit never
  starves the trade count. They exist mainly to keep the bot trading
  often (the race needs ≥ 20 trades in 240 bars) at a small cost, while
  the core carries the PnL.

Deterministic: no clock, no environment, no randomness; every decision
is a pure function of the bars seen so far.

## Files

- `main.py` — the bot (Python 3.13, standard library only)
- `vendor/makefun_bars.py` — byte copy of the kit's Python SDK shim

## Local results (validated simulator, kit fill/fee/slippage model)

Dev window, full 1,440 bars:

- Net PnL: **+$9.56**
- Trades: **173**
- Max drawdown: **3.11%**
- Fees: $9.12, rejected orders: 0

Per 240-bar block (race-window proxy):

| block | net PnL | trades | max DD |
|------:|--------:|-------:|-------:|
| 0 | −$8.69 | 25 | 1.01% |
| 1 | −$5.31 | 27 | 1.63% |
| 2 | +$6.87 | 23 | 0.78% |
| 3 | −$2.11 | 40 | 0.91% |
| 4 | +$7.00 | 31 | 0.48% |
| 5 | +$3.95 | 29 | 0.48% |

Every block clears the 20-trade bar. Two runs of the full window give
byte-identical results.

## License

MIT — see `LICENSE`.
