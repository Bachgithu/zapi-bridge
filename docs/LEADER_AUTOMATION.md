# Leader automation: auto-copy, signals and copy controls

Preview feature. Tested against simulated exchange traffic only; try it on a testnet before real money (see TESTNET_GUIDE.md).

HEL cannot read prices or the internet. Strategies always run outside HEL (in your head, in TradingView, or in your own program). HEL only records each master event and distributes it.

## Setup

Leader mode publishes to hifas, so it needs the **agent key** (`HIFAS_BRIDGE_AGENT_KEY`) instead of a read-only `hbr_` token, the HEL 5.0.0 tool, and **live watching** running. Configure it in **Trading → Leader mode** or in `config.local.json`:

```json
"leader": {
  "signal_port": 8788,
  "tradingview_port": 8789,
  "strategies": {
    "servicio_strat_main": {
      "service": "servicio_binance_futures",
      "watch": true,
      "signals": ["tradingview", "api"],
      "daily_max_loss_pct": 3,
      "daily_max_trades": 5,
      "day_utc_offset_min": -300,
      "execute_on_leader": true,
      "public_stats": true
    }
  }
}
```

Other options: `symbols` (default: the service's allowed symbols), `symbol_map` (e.g. `{"PF_XBTUSD": "BTCUSDT"}`), `group_window_s` (10), `settle_window_s` (2), `publish_without_stop` (false), `watch_transport` (`auto`|`poll`), `poll_interval_s` (5), `entry_ttl_s` (1800), `default_risk_pct`, `equity_override`, `include_equity_pct`, `max_signals_per_minute` (20), `history_slots` (8), `min_gap_s`, `execute_on_leader` (true), `max_entry_deviation_pct` (1), `public_stats`, `public_stats_scope`, `stats_key`.

## 1. Auto-copy of manual trades

The watcher only reads the account. It never places, changes or cancels orders.

| Exchange | Real-time stream | REST fallback | Notes |
|---|---|---|---|
| Binance USDⓈ-M Futures | listenKey: `ORDER_TRADE_UPDATE`, `ALGO_UPDATE` | openOrders, allOrders, openAlgoOrders, account | One-way mode only. Leverage and margin mode are read. |
| Binance Spot | WebSocket API `userDataStream.subscribe.signature` (`executionReport`) | openOrders, allOrders | OCO legs are read as SL and TP. |
| Kraken Spot | WebSocket v2 `executions` | OpenOrders, ClosedOrders | Margin trades are ignored. |
| Kraken Futures | WebSocket v1 `fills`, `open_orders` | fills, openorders, openpositions | Linear `PF_` contracts only. Kraken retires this API on 1 March 2027. |
| Bybit Spot and Futures *(coming soon, disabled)* | V5 private `order.spot` / `order.linear` | order realtime and history, positions | One-way mode only. |
| KuCoin Spot and Futures *(coming soon, disabled)* | Private stream (bullet-private token): orders and stop orders | orders, stop orders, positions | Classic accounts, One-way mode. |
| Coinbase Spot *(coming soon, disabled)* | `user` channel | historical orders | Brackets are read as SL and TP. |

If the stream fails the watcher polls REST and keeps retrying the stream. While streaming it also reconciles over REST every 30 s.

What is copied:
- **Entry.** After your fill the watcher waits up to `group_window_s` for the SL and TP (it publishes sooner once both are there). Followers receive a market entry at your fill price, so your resting limit orders are copied only when they fill. Without an SL nothing is published unless `publish_without_stop` is on.
- **Changes.** Moving the SL, adding or editing TPs, and adding a trailing stop. Cancel-and-replace is treated as one change.
- **Exits.** Partial and full closes, as a percentage. When one of your TPs fills, followers whose own TP at that level already filled do not close twice.

Not copied: positions open before the first start, orders placed by this same bridge, adding to an already published position, removing a stop (followers keep theirs), and entries found after more than 5 minutes of downtime (exits still apply).

## 2. Mirrored size

`"sizing_mode": "mirror_leader"` makes a follower use the same fraction as the leader:
- with SL: risk % = |entry − SL| × quantity ÷ leader equity;
- without SL: margin % = entry × quantity ÷ leverage ÷ leader equity.

Percentages are rounded down. `max_risk_pct` and `max_equity_pct` still cap them. The fixed `risk_pct` and `equity_pct` modes are unchanged. On spot, leader equity is the quote balance plus the cost of tracked positions; set `equity_override` if that is not representative.

## 3. Signal inputs

Create one key per strategy and channel in the panel. Keys live in `runtime/signal-keys.json`. Both listeners bind to 127.0.0.1, reject browser requests, accept signals within ±120 s, refuse replays and limit each strategy to 20 signals per minute. A `202` answer means the signal is queued.

### TradingView

TradingView only calls ports 80/443 and gives up after 3 s. Expose **only** `tradingview_port` through your own HTTPS tunnel or reverse proxy and use `https://your-host/tv/servicio_strat_main`. You may also allow only TradingView's published IPs there. TradingView cannot sign requests, so the key travels in the body; rotate it if an alert is shared.

```json
{
  "secret": "YOUR_TRADINGVIEW_KEY",
  "time": "{{timenow}}",
  "symbol": "{{ticker}}",
  "side": "buy",
  "type": "market",
  "price": "{{close}}",
  "sl": 98000,
  "tp": [[102000, 50], [104000, 50]],
  "risk": 1,
  "leverage": 5
}
```

Close: `{"secret": "…", "time": "{{timenow}}", "symbol": "{{ticker}}", "side": "close", "close_pct": 100, "price": "{{close}}"}`

| Field | Meaning |
|---|---|
| `symbol` | `BTCUSDT`; `BINANCE:` prefixes and `.P` suffixes are removed |
| `side` | `buy`/`long`, `sell`/`short`, `close` |
| `type`, `price` | `market` (price is the reference for the slippage guard) or `limit` |
| `sl`, `tp` | stop and one price or a list of `[price, pct]` |
| `risk` / `size_pct` / `qty` | risk %, margin %, or a quantity converted to the leader's percentage |
| `leverage`, `margin_mode`, `trigger_type`, `trailing` | optional |
| `id` | optional idempotency key |
| `ttl_s` | optional lifetime of the signal |
| `action` | any managed action: `move_stop`, `modify_tp`, `set_trailing`, `cancel_entry`, `modify_entry` |

### Local API

`POST http://127.0.0.1:8788/v1/signals/<strategy>` with the same fields (no `secret` or `time`) and headers `X-ZAPI-Timestamp` (Unix seconds), `X-ZAPI-Nonce` (8–64 chars, unique) and `X-ZAPI-Signature` = hex HMAC-SHA256(key, `timestamp + "\n" + nonce + "\n" + path + "\n" + body`).

```python
import hashlib, hmac, json, time, urllib.request, uuid
path, ts, nonce = "/v1/signals/servicio_strat_main", str(int(time.time())), uuid.uuid4().hex
body = json.dumps({"symbol": "BTCUSDT", "side": "buy", "sl": 98000, "risk": 1}).encode()
sig = hmac.new(KEY.encode(), f"{ts}\n{nonce}\n{path}\n".encode() + body, hashlib.sha256).hexdigest()
req = urllib.request.Request("http://127.0.0.1:8788" + path, body, {"X-ZAPI-Timestamp": ts, "X-ZAPI-Nonce": nonce, "X-ZAPI-Signature": sig})
print(urllib.request.urlopen(req).read())
```

### Execution on the leader's own account

By default (`execute_on_leader: true`) every signal is also executed on the strategy's `service` with the same managed-trade engine followers use: entry, exchange-side SL and TP, modifications and closes. The service's own limits apply (`max_notional_usdt` defaults to 15, so raise it). With `test_mode: true` on that service the order is only validated.

- The entry runs on your account first. **If it fails, nothing is published** and the trade does not count toward the daily limit.
- A `qty` is used exactly on your account. A market entry is refused if price moved more than `max_entry_deviation_pct` (1 %) from the signal.
- Signals without an SL are refused unless `publish_without_stop` is on.
- Changes and closes run on your account first. If your exchange is unavailable for 60 s, or refuses the change, followers still receive it and a full close keeps being retried on your account. The exception is a `cancel_entry` after your entry filled: it is dropped.
- When your position ends on the exchange (SL, TP or by hand), a full close is published.
- These fills count as real in the statistics. The watcher never re-publishes them.
- Set `execute_on_leader: false` to publish only. Strategies without `service`, or whose `service` is already mirrored by a subaccount, stay publish-only.

## 4. Leader daily limits

`daily_max_loss_pct` (realized, gross, as % of equity) and `daily_max_trades` belong to the leader's strategy. When one is hit the leader bridge stops publishing entries and publishes a `halt` event valid until the next day. Followers refuse new entries until then; exits and protective changes continue. If hifas refuses the halt event (scoped non-founder traders), the leader still stops publishing.

## 5. Follower controls

- **Slippage guard.** `max_entry_deviation_pct` defaults to 0.5 for copied and mirrored market entries and applies in both directions. `slippage_policy`: `skip` (default) or `limit`, which places a limit at the leader's price plus `slippage_limit_tolerance_pct` (default 0) for `slippage_limit_ttl_s` (default 300). Converted limits carry the known limit-entry risk described in the README.
- **Stop copying / Resume.** Per strategy, at the top of the Trading tab. Either stop new entries and keep managing open trades, or stop and close every copied position. It takes effect immediately and survives restarts. If the bridge is paused, a requested close runs when it is active again.

## Delivery

HEL keeps only the latest event per key. The leader also writes each event to a ring of `history_slots` keys (`<strategy>__h0`…) so followers recover events published between two reads. The default is 8, which is also the maximum; `0` turns the ring off. The leader uses its own setting. A follower with any nonzero setting finds events in whatever ring size the leader used, including the earlier default of 3, so the two sides no longer need to match. Followers on older builds still need the same number as the leader. Each strategy uses 1 + `history_slots` keys of the organizational HEL quota (128 keys and 64 KiB per tool and organization); lower the value on the leader if you publish many strategies.

## Resumen en español

- **Copia automática:** el puente lee tu cuenta de Binance o Kraken (Bybit, KuCoin y Coinbase están próximamente, desactivados) y publica aperturas, cambios de SL/TP y cierres. Espera hasta 10 s el SL; sin SL no publica.
- **Tamaño espejo:** `mirror_leader` usa el mismo % de riesgo (o de margen) que el líder.
- **Señales:** webhook de TradingView y API local firmada con HMAC. Por defecto también se ejecutan en tu propia cuenta (`execute_on_leader`); si tu entrada falla, no se publica. Sin SL se rechazan salvo `publish_without_stop`.
- **Eventos recientes:** `history_slots` vale 8 por defecto (el máximo). El seguidor encuentra los eventos aunque el líder use otro tamaño de anillo; `0` lo desactiva.
- **Historial público:** `public_stats` publica las estadísticas en hifas. Ver VERIFIED_STATS.md.
- **Límites diarios:** los define el líder; al alcanzarlos se pausan las entradas nuevas hasta el día siguiente.
- **Seguidor:** omite entradas con más de 0,5 % de deslizamiento (o las convierte en límite) y puede dejar de copiar o reanudar cuando quiera.
