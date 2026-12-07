# STRATEGY.md — BTC Ledger bot

## Idea in one line

Buy only a confirmed breakout, in small size, across at most three assets; exit
fast on any sign the trend failed; and stop trading entirely after two losing
exits, because in this competition cash has no drawdown and the score is
final BTC × (1 − worst drawdown).

## Why this shape

The score punishes drawdown as hard as it rewards gains: a bot that finishes
with 1.05 BTC after a 5% drawdown scores 0.9975 — worse than doing nothing.
The house momentum baseline shows the failure mode clearly: it trades on every
one-candle move, makes 440 trades on the practice window, pays 0.232 BTC in
fees, ends at 0.788 BTC with a 21.2% drawdown, and scores 0.621. Fees and
whipsaw, not trend-picking, are what kill entries here. So this bot trades
rarely (3 trades on the practice window) and only when the move is already
confirmed.

## Entries

Per asset, independently, on each 15-minute candle close:

- Fast EMA(12) above slow EMA(16) by at least 0.3%, price above the fast EMA,
  and the 6-candle (90-minute) momentum above +0.8%. All three must agree: the
  EMA gap filters out flat markets, the momentum filter filters out slow
  drifts, and requiring price above the fast EMA filters out dead-cat bounces
  inside a downtrend.
- Buy 33% of estimated total holdings, at most one position per asset and
  three positions in total. The bot is never more than fully invested and no
  single asset can sink it.
- After selling an asset, it is not re-bought for 2 steps (30 minutes), to
  avoid whipsaw re-entries on the same noise that stopped it out.

The bot tracks its own ledger (cash, quantities, pending orders) because the
replay never reports balances. A buy fills at the next candle's open, so the
mirror applies each pending fill when that asset's next line arrives, and
sizes buys from estimated total holdings (cash less buys waiting to fill, plus
positions at their latest closes).

## Exits

Every exit sells 100% of the position, on the first trigger:

- **Stop-loss:** close 3% below the entry price.
- **Trailing stop:** close 5% below the highest close since entry.
- **Trend reversal:** fast EMA crossing back below slow EMA.

## Circuit breaker

After 2 losing exits in the window, the bot takes no new entries at all. In a
market that keeps stopping it out, the best trade is no trade: sitting in BTC
keeps the score at 1.0 instead of grinding down through fees and stop-outs.

## What was tested and rejected

- Pyramiding (adding to a winning position): the cash is already fully
  deployed by three 33% entries, so adds never fire in a real rally, and they
  did fire — and lose — in sideways noise.
- Exiting all positions a few steps before the end of the window: it forgoes
  the rally's last leg and scores worse; the replay's closing sale already
  exits positions at the last close.
- Faster EMAs / larger sizes (e.g. 50% entries): higher practice score
  (1.054 vs 1.029) but far worse in a mirrored downtrend (0.909 vs 1.000) and
  in shuffled noise — the extra gains come from overfitting one rally.

## Practice results (kit's grade-local, 2026-12-01 → 2026-12-04, 288 steps)

- **This bot: score 1,028,898,599,308 pBTC (1.0289 BTC), final 1.0495 BTC,
  worst drawdown 1.96%, 3 filled trades.**
- House momentum-python baseline on the same window: score 0.6209 BTC,
  final 0.7880 BTC, worst drawdown 21.20%, 440 trades.
- Buy-and-hold ETH alone: score 1.0689 BTC (but with no protection at all
  if the final window falls instead of rising).

Robustness checks on synthetic windows built from the same data (not used for
tuning): mirrored downtrend 1.0000 (no trades taken), first-half-up /
second-half-down 1.0000, shuffled returns 0.9915. The bot's worst case across
all four windows is 0.9915, against 0.9087 for the aggressive variant.
