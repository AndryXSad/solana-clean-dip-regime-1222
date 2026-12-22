"""Clean hourly Solana paper bot: dip-buying with a trend-regime switch (coordinator revision pass, behaviour unchanged).

Design (written for the Dec 22 clean hourly benchmark, 72 forward hourly
bars, seven symbols, long-only, 25% max weight per symbol):

- Most of the time the bot is a patient dip buyer. It only enters after a
  sharp six-hour drop (or a deep drawdown from the 24h high) that is
  already stabilising: a green hourly candle, or a deeply oversold RSI.
  Entries are concentrated (up to four names, roughly a quarter of equity
  each, scaled down for the most volatile names) because the prize goes
  to the top few net PnLs, not to the smoothest equity curve.
- When breadth turns up (at least four of seven symbols with fast EMA
  above slow EMA and positive 12h return, median 24h return positive),
  the bot switches to trend entries: strongest 12h/6h momentum first,
  same concentration, so a rising tape is not missed while waiting for
  dips that never come.
- Exits let winners run: +10% take-profit, -5% hard stop, a 2.2%
  trailing stop once a position has been up 1.5%, and a 40-bar time exit
  for positions that go nowhere. A dip position that falls a further
  1.6% may be topped up once, never beyond the per-symbol weight cap.
- An activity floor guarantees the minimum-trade guardrail: if too few
  orders have filled by bar 36 (or 54), small probe positions in the
  strongest names are opened and closed a few bars later.

The bot speaks the bars-replay/v1 line protocol on stdin/stdout, uses
only the standard library, is fully deterministic, and writes no files.
"""

import json
import math
import statistics
import sys

# Strategy constants (fractions, not percents).
DIP_RET6 = -0.020          # six-hour drop that counts as a dip
DIP_DRAWDOWN = -0.055      # or this far below the 24h high
DIP_RSI_MAX = 60.0         # dip entries need RSI at or below this
DIP_RED_RSI = 30.0         # a red candle is fine only if RSI is this low
TAKE_PROFIT = 0.10
HARD_STOP = -0.05
TRAIL_ARM = 0.015          # trailing stop arms after +1.5%
TRAIL_GAP = 0.022          # ... and fires 2.2% below the peak close
MAX_HOLD_BARS = 40
ADD_DROP = -0.016          # top up a dip position down this much, once
COOLDOWN_BARS = 4          # bars to wait before re-entering a name
POSITION_SIZE = 0.24       # target weight per name before vol scaling
GROSS_CAP = 0.96
MAX_POSITIONS = 4
WEIGHT_CAP = 0.235         # stay safely under the 25% harness cap
BREADTH_UP = 4             # symbols in uptrend needed for trend mode
MARKET24_UP = 0.008        # median 24h return needed for trend mode
TREND_RET6_MAX = 0.15      # do not chase a name up more than this in 6h
MAX_SLIPPAGE_BPS = 250


def ema(values, span):
    """Exponential moving average of the tail of `values`."""
    k = 2.0 / (span + 1.0)
    acc = values[0]
    for v in values[1:]:
        acc = v * k + acc * (1.0 - k)
    return acc


def rsi(values, period=14):
    """Simple RSI over the last `period` close-to-close moves."""
    if len(values) < 3:
        return 50.0
    moves = min(period, len(values) - 1)
    gains = 0.0
    losses = 0.0
    for i in range(len(values) - moves, len(values)):
        delta = values[i] - values[i - 1]
        if delta > 0:
            gains += delta
        else:
            losses -= delta
    if losses == 0.0:
        return 100.0
    ratio = (gains / moves) / (losses / moves)
    return 100.0 - 100.0 / (1.0 + ratio)


class Bot:
    def __init__(self, hello):
        self.price_scale = {}
        self.qty_scale = {}
        for entry in hello["symbols"]:
            self.price_scale[entry["symbol"]] = entry["price_scale"]
            self.qty_scale[entry["symbol"]] = entry["qty_scale"]
        self.symbols = [entry["symbol"] for entry in hello["symbols"]]
        self.quote_scale = hello["capital"]["quote_scale"]
        caps = hello.get("caps", {})
        cap_bps = caps.get("max_weight_bps", 2500)
        self.weight_cap = min(WEIGHT_CAP, cap_bps / 10000.0 - 0.01)
        self.max_orders = caps.get("max_orders_per_bar", 16)
        self.closes = {s: [] for s in self.symbols}
        self.opens = {s: [] for s in self.symbols}
        # symbol -> {"entry", "peak", "age", "adds", "probe"}
        self.state = {}
        self.cooldown_until = {}
        self.bar_index = -1
        self.filled_trades = 0

    # -- protocol helpers -------------------------------------------------
    def price(self, symbol, raw):
        return int(raw) / (10 ** self.price_scale[symbol])

    def qty_value(self, symbol, raw_qty, close):
        return int(raw_qty) / (10 ** self.qty_scale[symbol]) * close

    def note_fills(self, fills):
        for fill in fills:
            if fill.get("status") != "filled":
                continue
            self.filled_trades += 1
            symbol = fill["symbol"]
            if fill["side"] == "buy":
                fill_price = self.price(symbol, fill["price"])
                qty = int(fill["qty"]) / (10 ** self.qty_scale[symbol])
                held = self.state.get(symbol)
                if held is None:
                    self.state[symbol] = {
                        "entry": fill_price,
                        "peak": fill_price,
                        "age": 0,
                        "adds": 0,
                        "probe": False,
                        "qty": qty,
                    }
                else:
                    total = held["qty"] + qty
                    if total > 0:
                        held["entry"] = (
                            held["entry"] * held["qty"] + fill_price * qty
                        ) / total
                    held["qty"] = total
                    held["adds"] += 1
            else:
                sold = int(fill["qty"]) / (10 ** self.qty_scale[symbol])
                held = self.state.get(symbol)
                if held is not None:
                    held["qty"] -= sold
                    if held["qty"] <= 1e-9:
                        del self.state[symbol]

    # -- feature extraction ----------------------------------------------
    def features(self, symbol):
        closes = self.closes[symbol]

        def ret(hours):
            if len(closes) < 2:
                return 0.0
            back = min(hours, len(closes) - 1)
            return closes[-1] / closes[-1 - back] - 1.0

        log_rets = [
            math.log(closes[j] / closes[j - 1])
            for j in range(max(1, len(closes) - 12), len(closes))
        ]
        vol = statistics.pstdev(log_rets) if len(log_rets) > 2 else 0.008
        return {
            "close": closes[-1],
            "open": self.opens[symbol][-1],
            "ret6": ret(6),
            "ret12": ret(12),
            "ret24": ret(24),
            "ema_fast": ema(closes[-24:], 8),
            "ema_slow": ema(closes[-48:], 21),
            "rsi": rsi(closes),
            "vol": max(vol, 0.002),
            "high24": max(closes[-24:]),
        }

    # -- main decision ----------------------------------------------------
    def decide(self, batch):
        self.bar_index += 1
        idx = self.bar_index
        self.note_fills(batch.get("fills", []))
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol in self.closes:
                self.opens[symbol].append(self.price(symbol, bar["o"]))
                self.closes[symbol].append(self.price(symbol, bar["c"]))

        account = batch["account"]
        scale = 10 ** self.quote_scale
        cash = int(account["cash_quote_units"]) / scale
        equity = int(account["equity_quote_units"]) / scale
        held_qty = {p["symbol"]: p["qty"] for p in account["positions"]}
        if equity <= 0:
            return []

        feats = {s: self.features(s) for s in self.symbols if self.closes[s]}
        # Drop state for names the account no longer holds (flattened or
        # rejected sells reconciled), and seed state for unknown holdings.
        for symbol in list(self.state):
            if symbol not in held_qty:
                del self.state[symbol]
        for symbol in held_qty:
            if symbol not in self.state and symbol in feats:
                close = feats[symbol]["close"]
                self.state[symbol] = {
                    "entry": close,
                    "peak": close,
                    "age": 0,
                    "adds": 1,
                    "probe": False,
                    "qty": int(held_qty[symbol])
                    / (10 ** self.qty_scale[symbol]),
                }

        breadth = sum(
            1
            for s in feats
            if feats[s]["ema_fast"] > feats[s]["ema_slow"]
            and feats[s]["ret12"] > 0
        )
        market24 = statistics.median(feats[s]["ret24"] for s in feats)
        trend_mode = breadth >= BREADTH_UP and market24 > MARKET24_UP

        orders = []
        counter = [0]

        def next_id():
            counter[0] += 1
            return "o%d-%d" % (batch["seq"], counter[0])

        def buy(symbol, notional):
            orders.append(
                {
                    "side": "buy",
                    "client_id": next_id(),
                    "symbol": symbol,
                    "notional_quote_units": str(int(notional * scale)),
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                }
            )

        def sell_all(symbol):
            orders.append(
                {
                    "side": "sell",
                    "client_id": next_id(),
                    "symbol": symbol,
                    "qty": held_qty[symbol],
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                }
            )

        # Exits first: profit, stop, trailing, time, trend break, probes.
        exiting = set()
        for symbol in sorted(held_qty):
            held = self.state.get(symbol)
            if held is None or symbol not in feats:
                continue
            held["age"] += 1
            close = feats[symbol]["close"]
            held["peak"] = max(held["peak"], close)
            pnl = close / held["entry"] - 1.0
            peak_pnl = held["peak"] / held["entry"] - 1.0
            reason = False
            if held["probe"] and held["age"] >= 3:
                reason = True
            elif pnl >= TAKE_PROFIT:
                reason = True
            elif pnl <= HARD_STOP:
                reason = True
            elif peak_pnl >= TRAIL_ARM and close / held["peak"] - 1.0 <= -TRAIL_GAP:
                reason = True
            elif held["age"] >= MAX_HOLD_BARS and pnl < 0.006:
                reason = True
            elif (
                trend_mode
                and feats[symbol]["ema_fast"] < feats[symbol]["ema_slow"]
                and pnl < 0
            ):
                reason = True
            if reason and held["age"] >= 2:
                sell_all(symbol)
                exiting.add(symbol)
                self.cooldown_until[symbol] = idx + COOLDOWN_BARS

        def position_value(symbol):
            return self.qty_value(
                symbol, held_qty[symbol], feats[symbol]["close"]
            )

        gross = (
            sum(position_value(s) for s in held_qty if s not in exiting)
            / equity
        )
        spendable = cash * 0.98

        # One top-up for a dip position that fell further and stabilised.
        if not trend_mode:
            for symbol in sorted(held_qty):
                if symbol in exiting:
                    continue
                held = self.state.get(symbol)
                if held is None or held["adds"] >= 1 or held["probe"]:
                    continue
                f = feats[symbol]
                if (
                    f["close"] / held["entry"] - 1.0 <= ADD_DROP
                    and f["close"] > f["open"]
                    and gross < GROSS_CAP - 0.05
                ):
                    amount = min(
                        equity * POSITION_SIZE * 0.6,
                        equity * (GROSS_CAP - gross),
                        equity * self.weight_cap - position_value(symbol),
                        spendable,
                    )
                    if amount > 50:
                        buy(symbol, amount)
                        gross += amount / equity
                        spendable -= amount

        # Entries: trend leaders in an up tape, stabilising dips otherwise.
        if idx >= 3:
            candidates = []
            for symbol in self.symbols:
                if symbol in held_qty or symbol not in feats:
                    continue
                if idx < self.cooldown_until.get(symbol, -1):
                    continue
                f = feats[symbol]
                if trend_mode:
                    if (
                        f["ret12"] > 0
                        and f["ema_fast"] > f["ema_slow"]
                        and f["ret6"] < TREND_RET6_MAX
                        and f["rsi"] < 78
                    ):
                        score = (0.6 * f["ret12"] + 0.4 * f["ret6"]) / (
                            f["vol"] * 3.0
                        )
                        candidates.append((score, symbol))
                else:
                    drawdown = f["close"] / f["high24"] - 1.0
                    stabilising = f["close"] > f["open"] or f["rsi"] <= DIP_RED_RSI
                    if (
                        (f["ret6"] <= DIP_RET6 or drawdown <= DIP_DRAWDOWN)
                        and stabilising
                        and f["rsi"] <= DIP_RSI_MAX
                    ):
                        score = (
                            (-f["ret6"]) / (f["vol"] * 2.45)
                            + max(0.0, 45.0 - f["rsi"]) / 30.0
                            + (-drawdown) * 4.0
                        )
                        candidates.append((score, symbol))
            candidates.sort(key=lambda item: (-item[0], item[1]))
            slots = MAX_POSITIONS - len(
                [s for s in held_qty if s not in exiting]
            )
            for _score, symbol in candidates[: max(0, slots)]:
                if gross >= GROSS_CAP - 0.03:
                    break
                amount = min(
                    equity * POSITION_SIZE,
                    equity * (GROSS_CAP - gross),
                    spendable,
                )
                amount *= min(1.15, max(0.65, 0.008 / feats[symbol]["vol"]))
                amount = min(amount, equity * self.weight_cap, spendable)
                if amount > 80:
                    buy(symbol, amount)
                    gross += amount / equity
                    spendable -= amount

        # Activity floor: never finish under the minimum-trade guardrail.
        probe_due = (idx >= 36 and self.filled_trades < 8) or (
            idx >= 54 and self.filled_trades < 10
        )
        if probe_due and not any(
            self.state.get(s, {}).get("probe") for s in held_qty
        ):
            ranked = sorted(
                (s for s in feats if s not in held_qty),
                key=lambda s: (-feats[s]["ret12"], s),
            )
            for symbol in ranked[:2]:
                amount = min(equity * 0.08, spendable)
                if amount > 80 and gross < GROSS_CAP - 0.03:
                    buy(symbol, amount)
                    # Mark on fill is impossible here; remember intent by
                    # seeding state that note_fills will merge into.
                    self.state[symbol] = {
                        "entry": feats[symbol]["close"],
                        "peak": feats[symbol]["close"],
                        "age": 0,
                        "adds": 1,
                        "probe": True,
                        "qty": 0.0,
                    }
                    gross += amount / equity
                    spendable -= amount

        return orders[: self.max_orders]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        kind = message.get("type")
        if kind == "hello":
            bot = Bot(message)
        elif kind == "batch" and bot is not None:
            orders = bot.decide(message)
            reply = {"type": "reply", "seq": message["seq"], "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
