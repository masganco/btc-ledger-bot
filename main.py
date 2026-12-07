# BTC Ledger bot: confirmed-breakout trend follower with hard drawdown control.
#
# Protocol (agent-fun/btc-ledger/v1): one JSON candle per line on stdin, quoted in
# pBTC per whole unit, exactly one decision line out per line in. Python 3.13 stdlib
# only, fully deterministic (no randomness, no clock, no network). All prices are
# handled as exact integers; floats are used only for EMA/momentum ratios, never for
# money. The bot keeps its own exact ledger mirror (cash, quantities, pending
# orders) because the replay never tells it its balances: a buy decided on a line
# fills at the open of that asset's next candle, a sell likewise, both with a 0.3%
# fee, so the mirror applies each pending fill when the asset's next line arrives.
#
# Strategy (see STRATEGY.md for the reasoning):
#   - Entry, per asset, only on a confirmed breakout: fast EMA(12) above slow
#     EMA(16) by 0.2%, price above the fast EMA, and the 6-candle (90-minute)
#     momentum above +0.8% — and the signal must hold for 2 consecutive steps
#     while a second asset signals within the last 12 steps (cross-asset
#     confirmation: a real breakout lifts the whole book, a lone blip is
#     noise). Buy 33% of estimated total holdings, at most one position per
#     asset and three positions total, so the bot is never more than fully
#     invested and never chases a single asset.
#   - Exit, per asset, on the first of: 3% stop-loss below the entry price, 5%
#     trailing stop below the highest close since entry, or the fast EMA crossing
#     back below the slow EMA. Every exit sells 100% of the position.
#   - After a sell, the same asset is not re-bought for 2 steps (30 minutes), to
#     avoid whipsaw re-entries. After 2 losing exits in a window, the bot stops
#     entering new positions entirely (circuit breaker): in a market that keeps
#     stopping it out, the best trade is no trade, and cash has no drawdown.
#   - No pyramiding, no end-of-window exit: both were tested and lowered the
#     score (adds fire near tops; early exits forgo the rally's last leg).

import json
import sys

STEP_MS = 15 * 60_000
PBTC = 10 ** 12
ASSETS = ("ETH", "SOL", "RAY")

EMA_FAST = 12
EMA_SLOW = 16
EMA_GAP = 0.002        # fast EMA must beat slow EMA by 0.2% (was 0.3%: the
                       # 0.3% gap entered ~5-7 hours into a rally; 0.2% enters
                       # earlier, and the two filters below keep the noise out)
MOM_N = 6              # momentum window, candles
MOM_MIN = 0.008        # 6-candle momentum must exceed +0.8%
CONF_STEPS = 2         # entry signal must hold this many consecutive steps
CONF_WINDOW = 12       # steps within which a second asset must also signal
BUY_PCT = 33           # percent of estimated total holdings per entry
MAX_POSITIONS = 3
STOP_LOSS = 0.03       # sell when close falls 3% below entry
TRAIL = 0.05           # sell when close falls 5% below peak since entry
COOLDOWN = 2           # steps before re-buying an asset just sold
BREAKER_LOSSES = 2     # losing exits after which no new entries are taken

HOLD = {"action": "hold"}


def after_fee(x):
    return (x * 9970) // 10000


class Bot:
    def __init__(self):
        self.cash = PBTC
        self.qty = {a: 0 for a in ASSETS}
        self.pending = {a: None for a in ASSETS}   # (side, t, amount)
        self.closes = {a: [] for a in ASSETS}
        self.latest = {a: 0 for a in ASSETS}
        self.ema_f = {a: None for a in ASSETS}
        self.ema_s = {a: None for a in ASSETS}
        self.entry = {a: 0 for a in ASSETS}
        self.peak = {a: 0 for a in ASSETS}
        self.cool = {a: -10 ** 9 for a in ASSETS}
        self.conf = {a: 0 for a in ASSETS}   # consecutive steps the entry signal holds
        self.sig = {a: -10 ** 9 for a in ASSETS}  # last step the entry signal held, per asset
        self.losses = 0
        self.step = -1
        self.last_t = None

    def _apply_fill(self, asset, t, open_):
        """A pending order decided on the previous candle fills at this candle's
        open. Only this asset's fill is known yet (its open is on this line)."""
        pd = self.pending[asset]
        if pd is None or t != pd[1] + STEP_MS:
            return
        side, _t, amount = pd
        self.pending[asset] = None
        if side == "buy":
            q = (after_fee(amount) * PBTC) // open_
            if q:
                self.cash -= amount
                if self.qty[asset] > 0:
                    self.entry[asset] = (self.entry[asset] * self.qty[asset]
                                         + open_ * q) // (self.qty[asset] + q)
                else:
                    self.entry[asset] = open_
                self.qty[asset] += q
                self.peak[asset] = open_ if self.qty[asset] == q else max(
                    self.peak[asset], open_)
        else:
            self.cash += after_fee((amount * open_) // PBTC)
            self.qty[asset] -= amount

    def _equity_est(self):
        """Estimated total holdings E: cash less buys still waiting to fill, plus
        each position (less sells waiting to fill) at its latest close. Slightly
        conservative versus the replay's E, which still counts a waiting buy's
        spend as cash; that only ever makes our buys a touch smaller."""
        cash = self.cash - sum(pd[2] for pd in self.pending.values()
                               if pd and pd[0] == "buy")
        e = cash
        for x in ASSETS:
            q = self.qty[x]
            if self.pending[x] and self.pending[x][0] == "sell":
                q -= self.pending[x][2]
            if q > 0:
                e += (q * self.latest[x]) // PBTC
        return e

    def decide(self, asset, t, open_, close):
        if self.last_t != t:
            self.step += 1
            self.last_t = t
        k = self.step
        self._apply_fill(asset, t, open_)
        self.latest[asset] = close
        hist = self.closes[asset]
        hist.append(close)
        if self.ema_f[asset] is None:
            self.ema_f[asset] = float(close)
            self.ema_s[asset] = float(close)
        else:
            af = 2.0 / (EMA_FAST + 1)
            as_ = 2.0 / (EMA_SLOW + 1)
            self.ema_f[asset] = af * close + (1 - af) * self.ema_f[asset]
            self.ema_s[asset] = as_ * close + (1 - as_) * self.ema_s[asset]
        held = self.qty[asset] > 0 and not (
            self.pending[asset] and self.pending[asset][0] == "sell")
        if held and close > self.peak[asset]:
            self.peak[asset] = close
        # --- exits: stop-loss, trailing stop, trend reversal ---
        if held:
            if (close < self.entry[asset] * (1 - STOP_LOSS)
                    or close < self.peak[asset] * (1 - TRAIL)
                    or self.ema_f[asset] < self.ema_s[asset]):
                if close < self.entry[asset]:
                    self.losses += 1
                self.pending[asset] = ("sell", t, self.qty[asset])
                self.cool[asset] = k
                return {"action": "sell", "pct": 100}
            return HOLD
        # --- entries: confirmed breakout only ---
        if self.pending[asset] is not None:
            return HOLD
        if self.losses >= BREAKER_LOSSES:
            return HOLD
        if k - self.cool[asset] < COOLDOWN:
            return HOLD
        if sum(1 for x in ASSETS if self.qty[x] > 0) >= MAX_POSITIONS:
            return HOLD
        if len(hist) <= MOM_N:
            return HOLD
        mom = close / hist[-1 - MOM_N] - 1.0
        if (self.ema_f[asset] > self.ema_s[asset] * (1 + EMA_GAP)
                and close > self.ema_f[asset] and mom > MOM_MIN):
            self.conf[asset] += 1
        else:
            self.conf[asset] = 0
        # The signal must persist, and a second asset must be signalling too:
        # crypto breakouts lift the whole book, so a lone blip in one asset is
        # noise. Without this, the 0.2% gap bought a false RAY breakout at
        # step 123 of the practice window and lost on it.
        if self.conf[asset] < CONF_STEPS:
            return HOLD
        self.sig[asset] = k
        if not any(x != asset and k - self.sig[x] <= CONF_WINDOW for x in ASSETS):
            return HOLD
        e = self._equity_est()
        want = (e * BUY_PCT) // 100
        waiting = sum(pd[2] for pd in self.pending.values()
                      if pd and pd[0] == "buy")
        if want <= 0 or want > self.cash - waiting:
            return HOLD
        self.pending[asset] = ("buy", t, want)
        return {"action": "buy", "pct": BUY_PCT}
        return HOLD


def decide_line(line):
    try:
        c = json.loads(line)
    except (ValueError, RecursionError):
        return HOLD
    if not isinstance(c, dict):
        return HOLD
    asset, t, open_, close = c.get("asset"), c.get("t"), c.get("open"), c.get("close")
    if asset not in ASSETS or type(t) is not int:
        return HOLD
    if not (isinstance(open_, str) and open_.isascii() and open_.isdigit()
            and isinstance(close, str) and close.isascii() and close.isdigit()):
        return HOLD
    if len(open_) > 20 or len(close) > 20:
        return HOLD
    return BOT.decide(asset, t, int(open_), int(close))


BOT = Bot()


def main():
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(decide_line(line), separators=(",", ":")) + "\n")
        out.flush()


main()
