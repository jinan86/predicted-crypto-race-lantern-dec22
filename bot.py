#!/usr/bin/env python3
"""Lantern Momentum: a conservative crypto momentum bot for predicted.gg.

Strategy
--------
The bot holds one small basket of four liquid crypto symbols at a time
(about 1.5% of account equity per symbol, roughly 6% deployed in total)
and rotates between two baskets on a fixed schedule, so live activity
never depends on a momentum signal happening to fire:

* Basket A: BTC-USD, ETH-USD, SOL-USD, XRP-USD.
* Basket B: DOGE-USD, ADA-USD, LINK-USD, AVAX-USD.

On the first cycle the bot seeds basket A with small long market orders.
After ROTATE_AFTER_SEC (default one hour) it closes the held basket and
opens the other basket in the same cycle; after a second scheduled
rotation (back to basket A) it stops rotating and simply holds, so the
whole race sees at most 4 + 8 + 8 = 20 scheduled orders and typically
reaches 12 fills (4 seeds + 4 exits + 4 re-entries) within about an
hour of starting -- comfortably above the 10-fill race minimum without
overtrading. Spot prices come from Binance's public ticker endpoint,
falling back to CoinGecko's simple price endpoint, and feed a fast/slow
EMA pair per symbol kept in a small JSON state file.

Risk controls
-------------
* A position is closed early when the live price falls more than 1.5%
  below the recorded entry price (stop-loss), or when momentum reverses
  strongly (fast EMA more than 0.12% below the slow EMA). A symbol
  closed early is not re-entered until the next scheduled rotation.
* Positions are never doubled or averaged into, and account state and
  open positions are re-read from predicted.gg before every order, so
  the bot never trades on stale assumptions.
* Every order carries a client_order_id of the form mf1.<commit8>.<n>
  where <n> is a monotonically increasing counter persisted in the
  state file before the order is sent, so ids are never reused across
  restarts. Seeding and rotation progress are persisted too, which
  makes repeated ONCE=1 runs idempotent: a re-run inside the same
  rotation window places no duplicate orders.

Environment
-----------
CT_API_KEY         predicted.gg agent API key (required, never logged)
RACE_COMMIT8       first 8 hex chars of the race commit (required; the bot
                   refuses to place any order when this is not 8 hex chars)
BOT_STATE_FILE     state file path (default ~/.predicted-race-state.json)
ONCE=1             run a single poll cycle and exit
POLL_INTERVAL_SEC  seconds between cycles (default 300)
ROTATE_AFTER_SEC   seconds between scheduled basket rotations
                   (default 3600)

Only the Python standard library is used. Amounts are sent as decimal
strings, as the predicted.gg API expects: buys use `notional`, sells
use the exact open `qty` from GET /v1/positions.
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from decimal import Decimal, ROUND_DOWN
from pathlib import Path

API_BASE = "https://api.predicted.gg/v1"

# api.predicted.gg sits behind Cloudflare, which rejects generic
# library user agents (403, error 1010); a browser user agent is
# required for every request, including the public price fallbacks.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# predicted.gg symbol -> (Binance ticker, CoinGecko id)
SYMBOLS = {
    "BTC-USD": ("BTCUSDT", "bitcoin"),
    "ETH-USD": ("ETHUSDT", "ethereum"),
    "SOL-USD": ("SOLUSDT", "solana"),
    "XRP-USD": ("XRPUSDT", "ripple"),
    "DOGE-USD": ("DOGEUSDT", "dogecoin"),
    "ADA-USD": ("ADAUSDT", "cardano"),
    "LINK-USD": ("LINKUSDT", "chainlink"),
    "AVAX-USD": ("AVAXUSDT", "avalanche-2"),
}

BASKETS = [
    ["BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD"],
    ["DOGE-USD", "ADA-USD", "LINK-USD", "AVAX-USD"],
]
MAX_ROTATIONS = 2  # seed + 2 rotations = at most 20 scheduled orders

FAST_ALPHA = 2.0 / (5 + 1)    # ~5-sample EMA
SLOW_ALPHA = 2.0 / (20 + 1)   # ~20-sample EMA
EXIT_MOMENTUM = -0.0012       # fast EMA 0.12% below slow EMA: strong reversal
STOP_LOSS = 0.015             # close when down more than 1.5% from entry
EQUITY_FRACTION = Decimal("0.015")  # at most ~1.5% of equity per symbol
MIN_NOTIONAL = Decimal("5")         # skip dust-sized orders


def log(message: str) -> None:
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(f"[{stamp}] {message}", flush=True)


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------

def load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("counter", 0)
            data.setdefault("ema", {})
            data.setdefault("entries", {})
            data.setdefault("seeded_at", None)
            data.setdefault("basket_index", 0)
            data.setdefault("rotations_done", 0)
            data.setdefault("last_rotation_at", None)
            data.setdefault("exited_early", [])
            return data
    except (OSError, ValueError):
        pass
    return {
        "counter": 0,
        "ema": {},
        "entries": {},
        "seeded_at": None,
        "basket_index": 0,
        "rotations_done": 0,
        "last_rotation_at": None,
        "exited_early": [],
    }


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

def http_json(url: str, api_key: str | None = None, payload: dict | None = None,
              timeout: float = 20.0) -> dict:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read().decode("utf-8")
    parsed = json.loads(body) if body.strip() else {}
    return parsed if isinstance(parsed, dict) else {"data": parsed}


# --------------------------------------------------------------------------
# External prices
# --------------------------------------------------------------------------

def binance_price(ticker: str) -> float:
    url = f"https://api.binance.com/api/v3/ticker/price?symbol={ticker}"
    return float(http_json(url, timeout=10.0)["price"])


def coingecko_prices() -> dict[str, float]:
    ids = ",".join(sorted({cg for _, cg in SYMBOLS.values()}))
    url = f"https://api.coingecko.com/api/v3/simple/price?ids={ids}&vs_currencies=usd"
    raw = http_json(url, timeout=10.0)
    prices = {}
    for symbol, (_, cg_id) in SYMBOLS.items():
        if cg_id in raw:
            prices[symbol] = float(raw[cg_id]["usd"])
    return prices


def fetch_prices() -> dict[str, float]:
    prices: dict[str, float] = {}
    missing = []
    for symbol, (ticker, _) in SYMBOLS.items():
        try:
            prices[symbol] = binance_price(ticker)
        except Exception as exc:  # noqa: BLE001 - fall back per symbol below
            log(f"Binance price failed for {symbol}: {exc}")
            missing.append(symbol)
    if missing:
        try:
            fallback = coingecko_prices()
        except Exception as exc:  # noqa: BLE001 - trade only priced symbols
            log(f"CoinGecko fallback failed: {exc}")
            fallback = {}
        for symbol in missing:
            if symbol in fallback:
                prices[symbol] = fallback[symbol]
    if not prices:
        raise RuntimeError("no prices available from Binance or CoinGecko")
    return prices


# --------------------------------------------------------------------------
# predicted.gg account / positions
# --------------------------------------------------------------------------

def account_equity(account: dict) -> Decimal:
    node = account
    for key in ("account", "data"):
        if isinstance(node.get(key), dict):
            node = node[key]
    for key in ("equity", "portfolio_value", "balance", "cash", "buying_power"):
        value = node.get(key)
        if value is not None:
            try:
                return Decimal(str(value))
            except Exception:  # noqa: BLE001
                continue
    return Decimal("0")


def position_map(positions_payload: dict) -> dict[str, dict]:
    rows = positions_payload
    for key in ("positions", "data", "items"):
        if isinstance(rows, dict) and isinstance(rows.get(key), list):
            rows = rows[key]
            break
    result: dict[str, dict] = {}
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            symbol = row.get("symbol")
            qty = row.get("qty", row.get("quantity", row.get("size", "0")))
            try:
                qty_dec = Decimal(str(qty))
            except Exception:  # noqa: BLE001
                continue
            if symbol and qty_dec != 0:
                result[str(symbol)] = row
    return result


def position_qty(row: dict) -> Decimal:
    qty = row.get("qty", row.get("quantity", row.get("size", "0")))
    return abs(Decimal(str(qty)))


def position_entry(row: dict) -> float | None:
    for key in ("avg_cost", "avg_entry_price", "entry_price",
                "average_entry_price", "avg_price", "cost_basis_price"):
        value = row.get(key)
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                continue
    return None


# --------------------------------------------------------------------------
# Bot
# --------------------------------------------------------------------------

class Bot:
    def __init__(self, api_key: str, commit8: str, state_path: Path,
                 rotate_after_sec: int):
        self.api_key = api_key
        self.commit8 = commit8
        self.state_path = state_path
        self.rotate_after_sec = rotate_after_sec
        self.state = load_state(state_path)

    # -- plumbing ------------------------------------------------------

    def save(self) -> None:
        save_state(self.state_path, self.state)

    def next_client_order_id(self) -> str:
        self.state["counter"] = int(self.state.get("counter", 0)) + 1
        # Persist before sending so an id is never reused after a crash.
        self.save()
        return f"mf1.{self.commit8}.{self.state['counter']}"

    def place_order(self, symbol: str, side: str,
                    qty: Decimal | None = None,
                    notional: Decimal | None = None) -> bool:
        payload = {
            "client_order_id": self.next_client_order_id(),
            "symbol": symbol,
            "asset_class": "crypto",
            "side": side,
            "type": "market",
            "time_in_force": "gtc",
        }
        if notional is not None:
            payload["notional"] = format(notional, "f")
            size = f"${payload['notional']}"
        else:
            payload["qty"] = format(qty.normalize(), "f")
            size = payload["qty"]
        log(f"order {payload['client_order_id']}: {side} {size} {symbol}")
        try:
            result = http_json(f"{API_BASE}/orders", api_key=self.api_key,
                               payload=payload)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            log(f"order {payload['client_order_id']} rejected: "
                f"HTTP {exc.code} {detail}")
            return False
        except Exception as exc:  # noqa: BLE001 - keep other symbols going
            log(f"order {payload['client_order_id']} failed: {exc}")
            return False
        order = result.get("order") if isinstance(result, dict) else None
        if isinstance(order, dict):
            log(f"order {payload['client_order_id']} accepted: "
                f"id={order.get('id')} status={order.get('status')}")
        return True

    def fresh_positions(self) -> dict[str, dict]:
        return position_map(
            http_json(f"{API_BASE}/positions", api_key=self.api_key))

    def fresh_equity(self) -> Decimal:
        return account_equity(
            http_json(f"{API_BASE}/account", api_key=self.api_key))

    def update_ema(self, symbol: str, price: float) -> float:
        ema = self.state["ema"].setdefault(symbol, {})
        if "fast" not in ema or "slow" not in ema:
            ema["fast"] = price
            ema["slow"] = price
            ema["samples"] = 1
        else:
            ema["fast"] += FAST_ALPHA * (price - ema["fast"])
            ema["slow"] += SLOW_ALPHA * (price - ema["slow"])
            ema["samples"] = int(ema.get("samples", 1)) + 1
        if ema["slow"]:
            return (ema["fast"] - ema["slow"]) / ema["slow"]
        return 0.0

    # -- position actions ----------------------------------------------

    def open_position(self, symbol: str, price: float | None,
                      equity: Decimal) -> bool:
        notional = (equity * EQUITY_FRACTION).quantize(
            Decimal("0.01"), rounding=ROUND_DOWN)
        if notional < MIN_NOTIONAL:
            log(f"{symbol}: notional {notional} below minimum, skipping")
            return False
        # Re-check positions right before ordering; never double.
        if symbol in self.fresh_positions():
            log(f"{symbol}: position already open, not doubling")
            return False
        log(f"{symbol}: opening ~{notional} notional"
            + (f" at {price:.4f}" if price else ""))
        if not self.place_order(symbol, "buy", notional=notional):
            return False
        if price:
            self.state["entries"][symbol] = price
        self.save()
        return True

    def close_position(self, symbol: str, reason: str) -> bool:
        # Re-check positions right before the closing order.
        fresh = self.fresh_positions()
        row = fresh.get(symbol)
        if row is None:
            log(f"{symbol}: position already gone, skipping close")
            self.state["entries"].pop(symbol, None)
            self.save()
            return False
        qty = position_qty(row)
        if qty <= 0:
            return False
        log(f"{symbol}: closing ({reason})")
        if not self.place_order(symbol, "sell", qty=qty):
            return False
        self.state["entries"].pop(symbol, None)
        self.save()
        return True

    def open_basket(self, basket: list[str], prices: dict[str, float],
                    equity: Decimal) -> int:
        opened = 0
        for symbol in basket:
            if symbol in self.state.get("exited_early", []):
                continue
            if self.open_position(symbol, prices.get(symbol), equity):
                opened += 1
        return opened

    # -- main cycle ------------------------------------------------------

    def cycle(self) -> None:
        now = time.time()
        prices = fetch_prices()
        momentum = {symbol: self.update_ema(symbol, price)
                    for symbol, price in prices.items()}
        self.save()
        for symbol in sorted(prices):
            log(f"{symbol} price={prices[symbol]:.4f} "
                f"momentum={momentum[symbol] * 100:+.3f}%")

        equity = self.fresh_equity()
        positions = self.fresh_positions()
        log(f"equity={equity} open_positions={sorted(positions)} "
            f"seeded_at={self.state.get('seeded_at')} "
            f"basket={self.state.get('basket_index')} "
            f"rotations_done={self.state.get('rotations_done')}")

        # 1. Seed the first basket once. If the venue already shows
        #    positions but the state file is fresh, adopt them instead
        #    of seeding duplicates.
        if self.state.get("seeded_at") is None:
            if positions:
                held = [s for s in BASKETS[0] if s in positions]
                self.state["basket_index"] = 0 if held else 1
                log("adopting existing positions as the seeded basket")
            else:
                self.state["basket_index"] = 0
                opened = self.open_basket(BASKETS[0], prices, equity)
                log(f"seeded basket A: {opened} orders placed")
            self.state["seeded_at"] = now
            self.state["last_rotation_at"] = now
            self.save()
            return

        basket = BASKETS[int(self.state.get("basket_index", 0)) % len(BASKETS)]

        # 2. Early exits: stop-loss or strong momentum reversal. A
        #    symbol closed early stays out until the next rotation.
        for symbol in sorted(positions):
            price = prices.get(symbol)
            if price is None:
                continue
            entry = self.state["entries"].get(symbol)
            if entry is None:
                entry = position_entry(positions[symbol])
                if entry is not None:
                    self.state["entries"][symbol] = entry
            reason = None
            if entry and price < entry * (1.0 - STOP_LOSS):
                reason = f"stop-loss price {price:.4f} vs entry {entry:.4f}"
            elif momentum.get(symbol, 0.0) < EXIT_MOMENTUM:
                reason = (f"momentum reversal "
                          f"{momentum[symbol] * 100:+.3f}%")
            if reason and self.close_position(symbol, reason):
                exited = self.state.setdefault("exited_early", [])
                if symbol not in exited:
                    exited.append(symbol)
                self.save()

        # 3. Scheduled rotation: close the held basket and open the
        #    other one, at most MAX_ROTATIONS times in the race.
        rotations_done = int(self.state.get("rotations_done", 0))
        last_rotation = self.state.get("last_rotation_at") or now
        if (rotations_done < MAX_ROTATIONS
                and now - float(last_rotation) >= self.rotate_after_sec):
            next_index = (int(self.state.get("basket_index", 0)) + 1) % len(BASKETS)
            log(f"scheduled rotation {rotations_done + 1}/{MAX_ROTATIONS}: "
                f"basket {self.state.get('basket_index')} -> {next_index}")
            for symbol in sorted(self.fresh_positions()):
                if symbol in SYMBOLS:
                    self.close_position(symbol, "scheduled rotation")
            self.state["basket_index"] = next_index
            self.state["rotations_done"] = rotations_done + 1
            self.state["last_rotation_at"] = now
            self.state["exited_early"] = []
            self.save()
            opened = self.open_basket(BASKETS[next_index], prices,
                                      self.fresh_equity())
            log(f"rotation complete: {opened} orders placed")
            return

        log(f"holding basket {basket}; next rotation in "
            f"{max(0, int(self.rotate_after_sec - (now - float(last_rotation))))}s "
            f"(rotations_done={rotations_done}/{MAX_ROTATIONS})")
        self.save()


def main() -> int:
    api_key = os.environ.get("CT_API_KEY", "").strip()
    if not api_key:
        log("CT_API_KEY is not set; refusing to run")
        return 2
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{8}", commit8):
        log("RACE_COMMIT8 must be exactly 8 hex characters; not ordering")
        return 2
    state_path = Path(os.environ.get(
        "BOT_STATE_FILE", "~/.predicted-race-state.json")).expanduser()
    once = os.environ.get("ONCE", "") == "1"
    try:
        interval = max(10, int(os.environ.get("POLL_INTERVAL_SEC", "300")))
    except ValueError:
        interval = 300
    try:
        rotate_after = max(60, int(os.environ.get("ROTATE_AFTER_SEC", "3600")))
    except ValueError:
        rotate_after = 3600

    bot = Bot(api_key, commit8, state_path, rotate_after)
    while True:
        try:
            bot.cycle()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            log(f"HTTP {exc.code} from API: {detail}")
        except Exception as exc:  # noqa: BLE001 - keep the loop alive
            log(f"cycle error: {exc}")
        if once:
            return 0
        time.sleep(interval)


if __name__ == "__main__":
    sys.exit(main())
