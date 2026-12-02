"""Trend-rider BTC bot for make.fun btc-race-24h-20261201-1800.

Own design, written from scratch (the kit's Python SDK shim is vendored under
vendor/ and only speaks the wire protocol; all strategy logic is here).

Strategy: 60-minute momentum, long only, all-in on the signal.
  - Buy 100% of cash when the 60-bar trailing return exceeds +30 bps.
  - Sell everything on a 2.5% trailing stop from the peak since entry, or when
    the 60-bar return falls below -300 bps. After a stop-loss sell, wait 120
    bars and require a stronger signal (+80 bps) before re-entering: in a
    downtrend every small bounce looks like an entry, and re-buying it is how
    a momentum bot bleeds. (Tuned on the dev window and a mirrored downtrend:
    dev +$33.2, mirrored downtrend -$22.6 vs -$55 for the naive version.)
  - If it has never held a position by bar 720, buy 10% of cash once (a probe):
    it guarantees the >=1 trade bar even in a flat/down window, and scales in to
    100% if the momentum signal fires while only the probe is held.
All arithmetic is integer (bps via cross-multiplication); no randomness, no
clock, no environment reads: the bot is a pure function of the bars it has
seen, so two runs on the same data produce byte-identical action logs.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
LOOK = 60              # momentum lookback, bars
ENTRY_BPS = 30         # buy when 60-bar return exceeds this (bps)
REENTRY_BPS = 80       # after a stop-loss sell, require this to re-enter (bps)
EXIT_BPS = -300        # sell when 60-bar return falls below this (bps)
STOP_BPS = 250         # trailing stop from the peak since entry (bps)
COOLDOWN = 120         # bars to wait after a stop-loss sell before rebuying
PROBE_BAR = 720        # if never held by this many bars seen, buy a probe
PROBE_DIV = 10         # probe size: cash // 10
MAX_SLIP_BPS = 500     # fills move at most ~66 bps in the dev window; wide margin
MIN_NOTIONAL = 1_000_000  # 1 USDC, in quote units (from hello.fees)


class Bot:
    def __init__(self):
        self.closes = []      # closes seen, ints, in order
        self.peak = 0         # highest close since entry
        self.cool = 0         # cooldown bars remaining
        self.ever_held = False
        self.stopped = False  # the last exit was a stop-loss sell

    def ret60(self):
        if len(self.closes) <= LOOK:
            return None
        now = self.closes[-1]
        then = self.closes[-1 - LOOK]
        return now * 10000 // then - 10000

    def on_batch(self, state, batch):
        close = state.close(SYMBOL)
        if close is not None:
            self.closes.append(close)
        if self.cool > 0:
            self.cool -= 1
        holding = state.positions.get(SYMBOL)
        if holding is not None:
            self.ever_held = True
        r60 = self.ret60()

        if holding is not None and close is not None:
            if close > self.peak:
                self.peak = close
            # trailing stop: 2.5% below the peak since entry
            if close * 10000 <= self.peak * (10000 - STOP_BPS):
                self.cool = COOLDOWN
                self.stopped = True
                return [{"side": "sell", "symbol": SYMBOL, "qty": holding.qty,
                         "max_slippage_bps": MAX_SLIP_BPS}]
            # hard exit on a strong downtrend
            if r60 is not None and r60 < EXIT_BPS:
                return [{"side": "sell", "symbol": SYMBOL, "qty": holding.qty,
                         "max_slippage_bps": MAX_SLIP_BPS}]
            # scale in: only the small probe is held and momentum fired
            pos_val = state.value(SYMBOL, holding.qty)
            if pos_val * 2 < state.equity and r60 is not None and r60 > ENTRY_BPS:
                if state.cash >= MIN_NOTIONAL:
                    return [{"side": "buy", "symbol": SYMBOL,
                             "notional_quote_units": state.cash,
                             "max_slippage_bps": MAX_SLIP_BPS}]
            return []

        # flat
        if self.cool > 0:
            return []
        need = REENTRY_BPS if self.stopped else ENTRY_BPS
        if r60 is not None and r60 > need:
            self.peak = close if close is not None else 0
            self.stopped = False
            if state.cash >= MIN_NOTIONAL:
                return [{"side": "buy", "symbol": SYMBOL,
                         "notional_quote_units": state.cash,
                         "max_slippage_bps": MAX_SLIP_BPS}]
            return []
        if not self.ever_held and len(self.closes) > PROBE_BAR:
            self.peak = close if close is not None else 0
            amount = state.cash // PROBE_DIV
            if amount >= MIN_NOTIONAL:
                return [{"side": "buy", "symbol": SYMBOL,
                         "notional_quote_units": amount,
                         "max_slippage_bps": MAX_SLIP_BPS}]
        return []


BOT = Bot()
makefun_bars.run(BOT.on_batch)
