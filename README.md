# Lantern Momentum

[![make.fun competition](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/jinan86/predicted-crypto-race-lantern-dec22/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/jinan86/predicted-crypto-race-lantern-dec22/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)

A conservative crypto momentum paper-trading bot racing for 24 hours on
[predicted.gg](https://predicted.gg) for the make.fun competition
"Race a live crypto trading bot on predicted.gg for 24 hours"
(`predicted-crypto-race-01`). Everything is paper trading: no real funds
move, and the bot spends nothing outside the race account.

## Strategy

- **Universe:** eight liquid crypto symbols on predicted.gg, held as one
  small basket of four at a time — basket A (BTC-USD, ETH-USD, SOL-USD,
  XRP-USD) and basket B (DOGE-USD, ADA-USD, LINK-USD, AVAX-USD).
- **Seeding + scheduled rotation:** the first cycle seeds basket A with
  small long market orders of about 1.5% of account equity per symbol
  (roughly 6% deployed in total). After one hour the bot closes the held
  basket and opens the other basket in the same cycle, and after a
  second scheduled rotation (back to basket A) it stops rotating and
  simply holds. That is at most 20 scheduled orders in the race, and it
  reaches 12 fills (4 seeds + 4 exits + 4 re-entries) about an hour in,
  so live activity never depends on a momentum signal happening to
  fire, and the bot does not overtrade.
- **Signal:** dual exponential moving averages. Spot prices come from
  Binance's public ticker endpoint, with CoinGecko's simple price
  endpoint as a fallback. A fast (~5-sample) EMA and a slow (~20-sample)
  EMA are maintained per symbol in a small JSON state file; momentum is
  `(fast - slow) / slow`.
- **Exit:** a position is closed early when price falls more than 1.5%
  below the recorded entry price (stop-loss), or when momentum reverses
  strongly (fast EMA more than 0.12% below the slow EMA). A symbol
  closed early is not re-entered until the next scheduled rotation.
- **Safety checks:** account equity and open positions are re-read from
  `GET /v1/account` and `GET /v1/positions` before every order, amounts
  are sent as decimal strings (buys by `notional`, sells by exact open
  `qty`), positions are never doubled, and every order carries a
  monotonically increasing `client_order_id` of the form
  `mf1.<commit8>.<n>` persisted in the state file before sending, so
  ids are never reused and repeated `ONCE=1` runs inside one rotation
  window place no duplicate orders.
- **Scoring fit:** the race ranks by MPPM with gamma = 10, which rewards
  steady gains and punishes drawdowns hard. Small position sizing, a
  tight stop-loss, a capped rotation count and no doubling are chosen
  to protect the downside rather than chase the biggest move.

## Files

- `bot.py` — the live trading loop (Python standard library only).
- `bind.py` — places the resting bind order that ties the predicted.gg
  agent to this make.fun entry and writes `PREDICTED.json`.
- `main.py` — competition entry point; copies `PREDICTED.json` from
  `MAKEFUN_BOT_DIR` (default `/bot`) to `MAKEFUN_OUTPUT_DIR`
  (default `/output`) byte for byte.
- `PREDICTED.json` — the signed bind receipt produced by `bind.py`.

## Running the bot

```bash
export CT_API_KEY="<predicted.gg agent api key>"
export RACE_COMMIT8="<first 8 hex chars of the race commit>"
python3 bot.py            # polls every 300 seconds
ONCE=1 python3 bot.py     # a single poll cycle, then exit
```

Optional environment: `BOT_STATE_FILE` (default
`~/.predicted-race-state.json`), `POLL_INTERVAL_SEC` (default `300`)
and `ROTATE_AFTER_SEC` (default `3600`).
The bot refuses to place any order unless `RACE_COMMIT8` is exactly 8 hex
characters, and the API key is only ever read from the environment — it is
never committed to this repository or printed to logs.

## License

MIT — see [LICENSE](LICENSE).
